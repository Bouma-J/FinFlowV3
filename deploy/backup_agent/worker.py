"""Traitement des demandes et des échéances de sauvegarde sur l'hôte Ubuntu."""
import argparse
from contextlib import contextmanager
import ctypes
from datetime import datetime, time, timedelta, timezone
import errno
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unicodedata
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


UTC = timezone.utc
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
CREATE_FILE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
CHUNK = 1024 * 1024
CONFIG_KEYS = {"destination_id", "folder", "enabled", "frequency", "weekday", "time",
               "timezone", "retention_days"}


class BackupError(Exception):
    """Erreur présentable dans l'administration, sans secrets de l'instance."""


def now():
    return datetime.now(UTC)


def publish(path, value, mode=0o644):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".backup-", delete=False) as tmp:
        try:
            tmp.write(json.dumps(value, ensure_ascii=False).encode("utf-8"))
            os.fchmod(tmp.fileno(), mode)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
            fd = os.open(path.parent, DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def validate_target(target):
    disk = target.get("destination_id")
    folder = target.get("folder")
    if not isinstance(disk, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", disk):
        raise BackupError("Sélectionnez une destination autorisée.")
    if not isinstance(folder, str) or not unicodedata.is_normalized("NFC", folder):
        raise BackupError("Le dossier relatif est invalide.")
    parts = folder.split("/") if folder else []
    if (len(folder.encode()) > 240 or len(parts) > 8 or any(
            not re.fullmatch(r"[\w-][\w .-]*", p) or p.endswith((" ", "."))
            or len(p.encode()) > 64 for p in parts)):
        raise BackupError("Le dossier relatif est invalide.")


def validate_config(config):
    if not isinstance(config, dict) or set(config) != CONFIG_KEYS:
        raise BackupError("Les paramètres du calendrier sont incomplets.")
    validate_target(config)
    weekday = config["weekday"]
    if (config["frequency"] not in ("daily", "weekly")
            or type(config["enabled"]) is not bool
            or not isinstance(config["time"], str)
            or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", config["time"], re.ASCII)
            or (weekday is None and config["frequency"] == "weekly")
            or (weekday is not None and (type(weekday) is not int or not 0 <= weekday <= 6))
            or type(config["retention_days"]) is not int or not 1 <= config["retention_days"] <= 3650):
        raise BackupError("La fréquence, l’heure ou la durée de conservation est invalide.")
    try:
        ZoneInfo(config["timezone"])
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise BackupError("Sélectionnez un fuseau horaire IANA valide.") from None


def next_run(config, after):
    if not config["enabled"]:
        return None
    zone = ZoneInfo(config["timezone"])
    day = after.astimezone(zone).date()
    clock = time.fromisoformat(config["time"])
    # fold=0 produit un seul passage au changement d'heure. Une heure inexistante
    # au printemps est décalée de la durée du changement d'heure.
    for offset in range(9):
        candidate = datetime.combine(day + timedelta(days=offset), clock, tzinfo=zone)
        if config["frequency"] == "weekly" and candidate.weekday() != config["weekday"]:
            continue
        instant = candidate.astimezone(UTC)
        if instant > after:
            return instant.isoformat()
    raise BackupError("Impossible de calculer l’échéance suivante.")


def mount_record(path):
    result = subprocess.run(
        ["findmnt", "--json", "--target", str(path), "-o", "TARGET,SOURCE,FSTYPE,ID"],
        check=True, capture_output=True, text=True, timeout=15)
    return json.loads(result.stdout)["filesystems"][0]


def mount_id(fd):
    for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
        if line.startswith("mnt_id:"):
            return int(line.split()[1])
    raise BackupError("Identification du montage impossible.")


def ensure_mounted(record, directory_fd, path=None):
    try:
        active = mount_record(path if path is not None else record["path"])
        matches = (active["source"] == record["source"] and active["target"] == record["mount"]
                   and active["fstype"] == record["fstype"] and int(active["id"]) == mount_id(directory_fd))
    except (OSError, subprocess.SubprocessError, IndexError, KeyError, ValueError):
        matches = False
    if not matches:
        raise BackupError("Le disque ou le partage réseau sélectionné n’est plus monté à l’endroit prévu.")


@contextmanager
def destination(roots_file, target, excluded=()):
    validate_target(target)
    try:
        roots = json.loads(roots_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        roots = []
    record = next((r for r in roots if r["id"] == target["destination_id"]), None)
    if not record or not record.get("available", True):
        raise BackupError("La destination sélectionnée est indisponible sur ce serveur.")
    root = Path(record["path"])
    if not root.is_absolute() or root == Path("/") or ".." in root.parts:
        raise BackupError("Le répertoire de sauvegarde de l’hôte est invalide.")
    path = root / target["folder"]
    if any(p == path or p in path.parents or path in p.parents for p in excluded):
        raise BackupError("La destination recouvre un répertoire réservé à l’instance.")
    fd = os.open("/", DIRECTORY)
    try:
        traversed = Path("/")
        for part in root.parts[1:]:
            traversed /= part
            try:
                child = os.open(part, DIRECTORY, dir_fd=fd)
            except FileNotFoundError:
                if traversed != root or not record.get("create_root") or root == Path(record["mount"]):
                    raise
                ensure_mounted(record, fd, root.parent)
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
            if record.get("create_root") and (record["kind"] == "local" or traversed in Path(record["mount"]).parents):
                info = os.fstat(fd)
                forbidden = 0o077 if traversed == root else 0o022
                if info.st_uid or info.st_mode & forbidden:
                    raise BackupError("Le chemin de sauvegarde du serveur doit être protégé.")
        ensure_mounted(record, fd)
        for part in Path(target["folder"]).parts:
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
            ensure_mounted(record, fd)
        yield fd
        ensure_mounted(record, fd)
    finally:
        os.close(fd)


def digest_file(fd, name):
    result = hashlib.sha256()
    with os.fdopen(os.open(name, READ_FILE, dir_fd=fd), "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise BackupError("Une archive attendue a été remplacée sur la destination.")
        for chunk in iter(lambda: source.read(CHUNK), b""):
            result.update(chunk)
    return result.hexdigest()


def probe(fd):
    name = f".finflow-test-{uuid4()}"
    finished = name + ".ready"
    content = os.urandom(64)
    output = os.fdopen(os.open(name, CREATE_FILE, 0o600, dir_fd=fd), "wb")
    try:
        with output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        rename_new(fd, name, finished)
        name = finished
        if digest_file(fd, name) != hashlib.sha256(content).hexdigest():
            raise BackupError("Le contrôle de relecture sur la destination a échoué.")
    finally:
        os.unlink(name, dir_fd=fd)
    os.fsync(fd)


def build_archive(instance, work, config):
    settings_file = work / "backup-settings.json"
    publish(settings_file, config, 0o600)
    env = dict(os.environ, FINFLOW_DIR=str(instance), BACKUP_ROOT=str(work / "backup"),
               TMPDIR=str(work), SKIP_APP_PAUSE="0", SKIP_MINIO="0", SKIP_SECRETS="0",
               BACKUP_OFFSITE_DIR="", BACKUP_SINGLE_SNAPSHOT="1", FINFLOW_BACKUP_SETTINGS_FILE=str(settings_file))
    passfile = Path(env.get("BACKUP_PASSPHRASE_FILE") or "/root/.finflow-backup-pass")
    if not env.get("BACKUP_PASSPHRASE") and not (passfile.is_file() and passfile.read_bytes().strip()):
        raise BackupError("La clé de chiffrement des sauvegardes est absente du serveur.")
    keys = re.findall(r"^FIELD_ENCRYPTION_KEY=(.*)$", (instance / ".env").read_text(), re.MULTILINE)
    if not keys or not keys[-1].strip().strip("\"'").strip():
        raise BackupError("La configuration à sauvegarder ne contient pas la clé de chiffrement FinFlow.")
    scripts = instance / "deploy" / "backup"
    def run(script, *args):
        completed = subprocess.run(["bash", str(scripts / script), *args], cwd=instance, env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if completed.returncode:
            raise BackupError("Échec de la création du snapshot complet." if script == "backup.sh"
                              else "Le contrôle du contenu de la sauvegarde chiffrée a échoué.")
    run("backup.sh")
    archives = list((work / "backup" / "snapshots").glob("*.tar.gz.gpg"))
    if len(archives) != 1:
        raise BackupError("L’archive chiffrée complète est introuvable.")
    run("verify.sh", str(archives[0]))
    return archives[0]


def rename_new(fd, source, dest):
    # Linux renameat2 interdit l'écrasement, même si un autre client du partage
    # crée le nom final au même instant. NFS propose aussi LINK sans écrasement.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(fd, os.fsencode(source), fd, os.fsencode(dest), 1) == -1:
        code = ctypes.get_errno()
        if code == errno.EEXIST:
            raise BackupError("Un fichier occupe déjà le nom de l’archive.")
        if code in (errno.EOPNOTSUPP, errno.EINVAL, errno.ENOSYS):
            os.link(source, dest, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            os.unlink(source, dir_fd=fd)
            return
        raise OSError(code, os.strerror(code))


def copy_archive(source, fd, partial):
    digest = hashlib.sha256()
    with source.open("rb") as src:
        output = os.fdopen(os.open(partial, CREATE_FILE, 0o600, dir_fd=fd), "wb")
        try:
            with output as dst:
                for chunk in iter(lambda: src.read(CHUNK), b""):
                    dst.write(chunk)
                    digest.update(chunk)
                dst.flush()
                os.fsync(dst.fileno())
            expected = digest.hexdigest()
            if digest_file(fd, partial) != expected:
                raise BackupError("L’empreinte de l’archive relue à destination diffère de l’original.")
        except Exception:
            os.unlink(partial, dir_fd=fd)
            raise
    return expected


def error_message(exc):
    if isinstance(exc, BackupError):
        return str(exc)
    if isinstance(exc, OSError):
        logging.warning("I/O error (%s)", exc.errno)
    else:
        logging.exception("Erreur de traitement de la sauvegarde")
    return "Opération impossible. Vérifiez le montage, les droits et l’espace disponible sur le serveur."


class Worker:
    def __init__(self, instance, state, spool, staging):
        self.instance = instance
        self.state = state
        self.spool = spool
        self.staging = staging
        self.journal = state / "manager.json"
        self.db = {"config": None, "next_run_at": None, "last_success_at": None,
                   "history": [], "archives": [], "pending": None}
        if self.journal.exists():
            self.db = json.loads(self.journal.read_text(encoding="utf-8"))

    def save(self):
        publish(self.journal, self.db, 0o600)
        self.heartbeat()

    def heartbeat(self):
        public = {k: self.db[k] for k in ("config", "next_run_at", "last_success_at", "history")}
        publish(self.spool / "state.json", dict(public, updated_at=now().isoformat()))

    def result(self, request_id, status, message):
        publish(self.spool / "results" / f"{request_id}.json", {
            "id": request_id, "status": status, "message": message, "updated_at": now().isoformat()})

    def open_destination(self, target):
        return destination(self.state / "roots.json", target, (self.instance, self.staging))

    def configure(self, config):
        validate_config(config)
        previous = self.db["config"]
        # Pouvoir désactiver le planning même lorsqu'un NAS est hors ligne.
        disabling = previous and not config["enabled"] and all(
            previous[k] == config[k] for k in ("destination_id", "folder"))
        if not disabling:
            with self.open_destination(config) as fd:
                probe(fd)
        if previous != config:
            self.db["next_run_at"] = next_run(config, now())
            self.db["config"] = config
        self.save()
        publish(self.state / "configured", True, 0o600)

    def prune(self, fd, config, latest_id):
        cutoff = now() - timedelta(days=config["retention_days"])
        kept = 0
        for entry in self.db["archives"][:]:
            if (entry["id"] == latest_id or any(entry[k] != config[k] for k in ("destination_id", "folder"))
                    or datetime.fromisoformat(entry["finished_at"]) > cutoff):
                continue
            # Le registre privé énumère exclusivement les archives publiées par
            # cette instance. Une archive modifiée ou un lien sont conservés.
            try:
                if digest_file(fd, entry["archive"]) != entry["sha256"]:
                    kept += 1
                    continue
                os.unlink(entry["archive"], dir_fd=fd)
            except FileNotFoundError:
                pass
            except (BackupError, OSError):
                kept += 1
                continue
            self.db["archives"].remove(entry)
        os.fsync(fd)
        return kept

    def finish(self, row, status, message):
        row.update(status=status, finished_at=now().isoformat(), message=message)
        if status == "succeeded":
            self.db["last_success_at"] = row["finished_at"]
            p = self.db["pending"]
            self.db["archives"].append(dict(
                {k: row[k] for k in ("id", "archive", "destination_id", "folder", "finished_at")},
                sha256=p["sha256"]))
        else:
            row["archive"] = None
        self.db["pending"] = None
        self.save()

    def recover(self):
        pending = self.db["pending"]
        if not pending:
            return
        row = self.db["history"][0]
        success = False
        try:
            with self.open_destination(row) as fd:
                if pending.get("sha256"):
                    try:
                        success = digest_file(fd, row["archive"]) == pending["sha256"]
                    except FileNotFoundError:
                        pass
                try:
                    os.unlink(pending["partial"], dir_fd=fd)
                except FileNotFoundError:
                    pass
        except (OSError, BackupError):
            success = False
        if self.staging.exists():
            self.check_staging()
            self.cleanup_work(row["id"])
        self.finish(row, "succeeded" if success else "failed", "Archive vérifiée après le redémarrage."
                    if success else "Sauvegarde interrompue avant confirmation de son dépôt.")
        if row["trigger"] == "manual":
            self.result(row["id"], row["status"], row["message"])

    def cleanup_work(self, job_id):
        work = self.staging / f"job-{job_id}"
        if work.exists():
            shutil.rmtree(work)

    @contextmanager
    def workspace(self, job_id):
        if not self.staging.exists():
            parent = next(p for p in self.staging.parents if p.exists())
            self.require_local_work_disk(parent)
        self.staging.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.check_staging()
        work = self.staging / f"job-{job_id}"
        work.mkdir(mode=0o700)
        try:
            yield work
        finally:
            self.cleanup_work(job_id)

    @staticmethod
    def require_local_work_disk(path):
        if mount_record(path)["fstype"] not in ("ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "overlay"):
            raise BackupError("Le répertoire de travail des sauvegardes doit être sur un disque local privé.")

    def check_staging(self):
        self.require_local_work_disk(self.staging)
        if (self.staging.resolve() != self.staging or self.instance in self.staging.parents
                or self.instance == self.staging or self.staging.stat().st_mode & 0o077
                or self.staging.stat().st_uid != os.geteuid()):
            raise BackupError("Le répertoire de travail de l’hôte doit être privé et extérieur à l’instance.")

    def run_backup(self, job_id, trigger):
        config = self.db["config"]
        if not config:
            raise BackupError("Enregistrez une destination avant de lancer une sauvegarde.")
        start = now()
        if trigger == "scheduled":
            self.db["next_run_at"] = next_run(config, start)
        row = {"id": job_id, "status": "running", "trigger": trigger,
               "destination_id": config["destination_id"], "folder": config["folder"],
               "started_at": start.isoformat(), "finished_at": None, "message": "Sauvegarde en cours.",
               "archive": None}
        self.db["history"] = [row, *self.db["history"][:99]]
        partial = f".finflow-{uuid4()}.partial"
        self.db["pending"] = {"partial": partial}
        self.save()
        try:
            with self.open_destination(config) as fd:
                probe(fd)
                with self.workspace(job_id) as work:
                    archive = build_archive(self.instance, work, config)
                    row["archive"] = f"finflow-{start:%Y%m%dT%H%M%SZ}-{job_id}.tar.gz.gpg"
                    self.db["pending"]["sha256"] = copy_archive(archive, fd, partial)
                try:
                    self.save()   # Reprise si l'hôte s'arrête juste après le renommage.
                    rename_new(fd, partial, row["archive"])
                    os.fsync(fd)
                finally:
                    try:
                        os.unlink(partial, dir_fd=fd)
                    except FileNotFoundError:
                        pass
        except (BackupError, OSError, subprocess.SubprocessError) as exc:
            self.finish(row, "failed", error_message(exc))
        else:
            message = "Sauvegarde complète chiffrée et relue sur la destination."
            try:
                with self.open_destination(config) as fd:
                    kept = self.prune(fd, config, job_id)
                    if kept:
                        message += f" Conservation à vérifier pour {kept} ancienne(s) archive(s)."
            except (OSError, BackupError) as exc:
                message += " Conservation à vérifier. " + error_message(exc)
            self.finish(row, "succeeded", message)
        return row

    def process(self, path):
        request_id = path.stem
        if not re.fullmatch(r"[0-9a-f-]{36}", request_id):
            return
        try:
            if str(UUID(request_id)) != request_id:
                return
        except ValueError:
            return
        if stat.S_ISDIR(path.lstat().st_mode):
            return
        receipt = self.spool / "results" / path.name
        if receipt.exists():
            result = json.loads(receipt.read_text(encoding="utf-8"))
            if result["status"] in ("succeeded", "failed"):
                path.unlink(missing_ok=True)
                return
        try:
            with os.fdopen(os.open(path, READ_FILE), "rb") as src:
                if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
                    raise BackupError("Le fichier de demande est invalide.")
                payload = src.read(8193)
            if len(payload) > 8192:
                raise BackupError("La demande est trop volumineuse.")
            data = json.loads(payload)
            if not isinstance(data, dict) or data.get("id") != request_id:
                raise BackupError("L’identifiant de la demande est invalide.")
            action = data.get("action")
            self.result(request_id, "running", "Traitement en cours.")
            if action == "configure":
                self.configure(data.get("config"))
                message = "Paramètres de sauvegarde enregistrés."
            elif action == "test":
                with self.open_destination(data) as fd:
                    probe(fd)
                message = "Écriture, relecture et suppression du fichier de test réussies."
            elif action == "run":
                row = next((r for r in self.db["history"] if r["id"] == request_id), None)
                row = row or self.run_backup(request_id, "manual")
                self.result(request_id, row["status"], row["message"])
                path.unlink(missing_ok=True)
                return
            else:
                raise BackupError("Action de sauvegarde inconnue.")
        except (BackupError, OSError, ValueError, RecursionError, subprocess.SubprocessError) as exc:
            self.result(request_id, "failed", error_message(exc))
        else:
            self.result(request_id, "succeeded", message)
        path.unlink(missing_ok=True)

    def tick(self):
        self.recover()
        self.heartbeat()
        # L'API ne dépose qu'une demande à la fois. En cas de file, terminer
        # les contrôles administratifs avant l'éventuelle échéance automatique.
        for path in sorted((self.spool / "requests").glob("*.json")):
            self.process(path)
        due = self.db["next_run_at"]
        if due and datetime.fromisoformat(due) <= now():
            self.run_backup(str(uuid4()), "scheduled")
        self.heartbeat()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for option in ("instance", "state", "spool", "staging"):
        parser.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    with (args.state / "agent.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(0)
        Worker(**vars(args)).tick()
