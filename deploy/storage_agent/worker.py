"""Agent Ubuntu de déplacement à froid du volume MinIO serveur de FinFlow."""
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import ipaddress
from itertools import zip_longest
import json
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time
import unicodedata
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener
from uuid import UUID


class MoveError(Exception):
    """Message destiné à l'administrateur FinFlow."""


def now():
    return datetime.now(timezone.utc).isoformat()


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(path, value, mode=0o644):
    # Renommage atomique sur le même système de fichiers, durable après un arrêt.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".new-", delete=False) as tmp:
        try:
            tmp.write(json.dumps(value, ensure_ascii=False).encode("utf-8"))
            os.fchmod(tmp.fileno(), mode)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
            sync_dir(path.parent)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def trusted_directory(path):
    """Refuse liens, traversée et ancêtres modifiables par un compte applicatif."""
    if not path.is_absolute() or ".." in path.parts or path == Path("/"):
        raise MoveError("Répertoire de stockage invalide.")
    for item in [*reversed(path.parents), path]:
        info = item.lstat()
        sticky_parent = item != path and info.st_mode & stat.S_ISVTX
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
                or (info.st_mode & 0o022 and not sticky_parent)):
            raise MoveError("Le chemin doit être constitué de répertoires protégés appartenant à root.")


def command(*args, cwd=None, timeout=60):
    return subprocess.run(args, cwd=cwd, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=True, timeout=timeout).stdout.strip()


def disk_identity(path):
    def find(field):
        return command("findmnt", "-n", "-o", field, "--target", str(path))
    return find("UUID") or find("MAJ:MIN")


def submounts(path):
    # st_dev et os.path.ismount ne détectent pas les bind mounts du même disque.
    for entry in Path("/proc/self/mountinfo").read_text().splitlines():
        raw = entry.split()[4]
        mount = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), raw))
        if path in mount.parents:
            yield mount


def disk_root(record):
    root = Path(record["path"])
    trusted_directory(root)
    if not record.get("device") or disk_identity(root) != record["device"]:
        raise MoveError("Le disque autorisé n’est plus monté au même endroit.")
    if os.statvfs(root).f_flag & os.ST_RDONLY:
        raise MoveError("Le disque sélectionné est en lecture seule.")
    return root


def checked_target(record, folder, source):
    parts = folder.split("/") if isinstance(folder, str) else []
    if (not 1 <= len(parts) <= 8 or not unicodedata.is_normalized("NFC", folder)
            or len(folder.encode("utf-8")) > 240 or any(
                not re.fullmatch(r"[\w-][\w .-]*", p) or p.endswith((" ", ".")) or len(p.encode("utf-8")) > 64
                for p in parts
            )):
        raise MoveError("Le dossier doit être un chemin relatif valide sur le disque sélectionné.")
    root = disk_root(record)
    target = root.joinpath(*parts)
    if source == target or source in target.parents or target in source.parents:
        raise MoveError("La destination se confond avec le stockage actif ou le contient.")
    if any(mount in (*target.parents, target) or target in mount.parents for mount in submounts(root)):
        raise MoveError("Le dossier traverse un autre point de montage.")
    device = root.stat().st_dev
    current = root
    for part in parts:
        current = current / part
        current.mkdir(mode=0o700, exist_ok=True)
        trusted_directory(current)
        if current.stat().st_dev != device or os.path.ismount(current):
            raise MoveError("Le dossier traverse un autre point de montage.")
    if any(target.iterdir()):
        raise MoveError("Le dossier de destination doit être vide.")
    return target


def inspect_tree(root, *, hash_files=True):
    """Parcours ordonné y compris les métadonnées, sans garder tout le bucket en mémoire."""
    if any(submounts(root)):
        raise MoveError("Le stockage contient un point de montage imbriqué.")
    device = root.stat().st_dev
    def visit(path):
        for child in sorted(path.iterdir()):
            info = child.lstat()
            key = child.relative_to(root)
            if info.st_dev != device:
                raise MoveError("Le stockage contient un point de montage imbriqué.")
            if stat.S_ISDIR(info.st_mode):
                yield key, None, None
                yield from visit(child)
            elif stat.S_ISREG(info.st_mode):
                digest = None
                if hash_files:
                    digest = hashlib.sha256()
                    with child.open("rb") as stream:
                        for block in iter(lambda: stream.read(1024 * 1024), b""):
                            digest.update(block)
                yield key, info.st_size, digest.digest() if digest else None
            else:
                raise MoveError("Le stockage contient un lien ou un fichier spécial non pris en charge.")
    yield from visit(root)


def copy_and_verify(source, target):
    if not (source / ".minio.sys" / "format.json").is_file():
        raise MoveError("Le volume source ne contient pas les métadonnées attendues de MinIO.")
    size = sum(size or 0 for _, size, _ in inspect_tree(source, hash_files=False))
    if size > shutil.disk_usage(target).free:
        raise MoveError("Le disque de destination manque d’espace pour la copie intégrale.")
    # cp -a conserve propriétaires, ACL, attributs, dates et liens physiques.
    command("cp", "-a", "--", str(source) + "/.", str(target), timeout=None)
    command("sync", "-f", str(target), timeout=None)
    if any(left != right for left, right in zip_longest(inspect_tree(source), inspect_tree(target))):
        raise MoveError("La vérification des noms, des tailles ou des empreintes a échoué.")


class Minio:
    def __init__(self, instance):
        self.instance = instance

    def compose(self, *args):
        files = command("bash", "deploy/compose-files.sh", str(self.instance), cwd=self.instance)
        return command("docker", "compose", *files.split(), *args, cwd=self.instance, timeout=180)

    def container(self):
        container = self.compose("ps", "-q", "--all", "minio")
        if not re.fullmatch("[0-9a-f]{12,64}", container):
            raise MoveError("Le service MinIO serveur doit avoir une instance unique.")
        return container

    def mount(self, container):
        mounts = json.loads(command("docker", "inspect", "-f", "{{json .Mounts}}", container))
        data = [m for m in mounts if m["Destination"] == "/data" and m["Type"] in ("volume", "bind")]
        if len(data) != 1 or not data[0].get("RW") or any(m["Destination"].startswith("/data/") for m in mounts):
            raise MoveError("Le service MinIO doit disposer d’un volume /data unique et inscriptible.")
        cmd = json.loads(command("docker", "inspect", "-f", "{{json .Config.Cmd}}", container))
        if cmd not in (["server", "/data", "--console-address", ":9001"], ["server", "/data"]):
            raise MoveError("Seule l’installation MinIO FinFlow à un volume local peut être déplacée.")
        return Path(data[0]["Source"])

    def running(self, container):
        return command("docker", "inspect", "-f", "{{.State.Running}}", container) == "true"

    def stop(self, container):
        command("docker", "stop", "--time", "60", container, timeout=90)
        if self.running(container):
            raise MoveError("Le service MinIO n’a pas confirmé son arrêt.")

    def start_original(self, container):
        if not self.running(container):
            command("docker", "start", container)
        self.ready(container)

    def activate(self, target):
        # Un autre opérateur a pu redémarrer l'ancien service après une panne.
        # Il a alors potentiellement accepté des écritures depuis la copie.
        current = self.compose("ps", "-q", "--all", "minio")
        if current and self.running(current) and self.mount(current) != target:
            raise MoveError("Un autre volume est redevenu actif. Un contrôle du stockage est nécessaire.")
        override = {"services": {"minio": {"volumes": [{"type": "bind", "target": "/data",
                    "source": str(target).replace("$", "$$"), "bind": {"create_host_path": False}}]}}}
        publish(self.instance / ".finflow-storage.override.json", override)
        self.compose("up", "-d", "--no-deps", "minio")
        container = self.container()
        if self.mount(container) != target:
            raise MoveError("Le montage réellement utilisé par MinIO ne correspond pas à la destination.")
        self.ready(container)

    @staticmethod
    def readiness_url(mappings):
        # En mode IP/HTTP, Docker publie MinIO exclusivement sur l'adresse LAN.
        for line in mappings:
            host, _, port = line.rpartition(":")
            try:
                address = ipaddress.ip_address(host.strip("[]"))
                if not 0 < int(port) < 65536:
                    continue
            except ValueError:
                continue
            if address.is_unspecified:
                address = ipaddress.ip_address("127.0.0.1" if address.version == 4 else "::1")
            authority = str(address) if address.version == 4 else f"[{address}]"
            return f"http://{authority}:{port}/minio/health/ready"
        raise MoveError("Le port de vérification MinIO est indisponible.")

    @staticmethod
    def ready(container):
        url = Minio.readiness_url(command("docker", "port", container, "9000/tcp").splitlines())
        opener = build_opener(ProxyHandler({}))
        for _ in range(30):
            try:
                with opener.open(url, timeout=2) as response:
                    if response.status == 200:
                        return
            except (URLError, OSError):
                pass
            time.sleep(1)
        raise MoveError("MinIO n’a pas confirmé sa disponibilité.")


class Worker:
    def __init__(self, instance, state, spool):
        self.minio = Minio(instance)
        self.state, self.spool = state, spool
        self.journal = state / "move.json"

    def roots(self):
        roots = json.loads((self.state / "roots.json").read_text())
        return {r["id"]: r for r in roots}

    def inventory(self):
        disks = []
        for record in self.roots().values():
            disk = {k: record[k] for k in ("id", "label", "path")}
            try:
                root = disk_root(record)
                disk.update(available=True, free_bytes=shutil.disk_usage(root).free)
            except (MoveError, OSError, subprocess.SubprocessError):
                disk.update(available=False, free_bytes=0)
            disks.append(disk)
        try:
            current = str(self.minio.mount(self.minio.container()))
        except (MoveError, OSError, subprocess.SubprocessError):
            current = None
        publish(self.spool / "inventory.json", {"disks": disks, "updated_at": now(), "current_path": current})

    def result(self, job_id, status, message):
        publish(self.spool / "results" / (job_id + ".json"),
                {"id": job_id, "status": status, "message": message, "updated_at": now()})

    def finish(self, job_id, status, message):
        self.result(job_id, status, message)
        self.journal.unlink(missing_ok=True)
        sync_dir(self.state)
        (self.spool / "requests" / (job_id + ".json")).unlink(missing_ok=True)

    def recover(self, job, reason=None):
        job_id = job["id"]
        if job["phase"] == "copying":
            # Le conteneur original existe toujours et son montage est intact.
            self.minio.start_original(job["container"])
            self.finish(job_id, "failed", reason or "Opération interrompue. Le stockage d’origine est disponible.")
        else:
            # Dès cette décision durable, le nouveau magasin a pu recevoir des PUT
            # présignés. Toujours reprendre sur la cible, jamais sur l'ancien volume.
            target = Path(job["target"])
            record = self.roots()[job["disk_id"]]
            root = disk_root(record)
            if (target != root / job["folder"] or target.stat().st_dev != root.stat().st_dev
                    or target.stat().st_ino != job["target_inode"]
                    or any(m in (*target.parents, target) or target in m.parents for m in submounts(root))):
                raise MoveError("La destination vérifiée n’est plus montée.")
            trusted_directory(target)
            if not (target / ".minio.sys/format.json").is_file():
                raise MoveError("Le stockage vérifié est absent du disque.")
            self.minio.activate(target)
            self.finish(job_id, "succeeded", "Copie vérifiée. MinIO utilise le disque et le dossier choisis.")

    def move(self, job_id, request):
        if request.get("id") != job_id:
            raise MoveError("Identifiant de demande incohérent.")
        record = self.roots().get(request.get("disk_id"))
        if not record:
            raise MoveError("Le disque demandé ne figure pas dans les emplacements autorisés.")
        container = self.minio.container()
        if not self.minio.running(container):
            raise MoveError("Le service MinIO doit être disponible au début du déplacement.")
        self.minio.ready(container)
        source = self.minio.mount(container)
        trusted_directory(source)
        target = checked_target(record, request.get("folder"), source)
        job = {"id": job_id, "phase": "copying", "container": container, "target": str(target),
               "target_inode": target.stat().st_ino,
               "disk_id": record["id"], "folder": request["folder"]}
        publish(self.journal, job, 0o600)
        self.result(job_id, "running", "Arrêt de MinIO, copie des pièces et vérification des empreintes.")
        self.minio.stop(container)
        copy_and_verify(source, target)
        # cp conserve les permissions de la racine d'origine. Vérifier à nouveau
        # avant de rendre ce répertoire accessible au service persistant.
        trusted_directory(target)
        if (self.minio.running(container) or disk_root(record).stat().st_dev != target.stat().st_dev
                or target.stat().st_ino != job["target_inode"]):
            raise MoveError("La source ou le disque a changé pendant la copie.")
        job["phase"] = "committed"
        publish(self.journal, job, 0o600)
        self.result(job_id, "running", "Copie vérifiée. Activation du montage et contrôle de MinIO.")
        self.recover(job)

    def cycle(self):
        if self.journal.exists():
            job = json.loads(self.journal.read_text())
            try:
                self.recover(job)
            except Exception:
                logging.exception("Reprise du déplacement %s en attente", job["id"])
                self.result(job["id"], "running", "Reprise en attente. Vérifiez le disque et le service MinIO sur le serveur.")
            return
        for path in sorted((self.spool / "requests").glob("*.json")):
            try:
                job_id = str(UUID(path.stem))
            except ValueError:
                continue
            if job_id != path.stem:
                continue
            result_path = self.spool / "results" / path.name
            if result_path.exists() and json.loads(result_path.read_text())["status"] in ("failed", "succeeded"):
                path.unlink(missing_ok=True)
                continue
            try:
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
                    info = os.fstat(f.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
                        raise MoveError("Format de demande invalide.")
                    request = json.loads(f.read(4097))
                self.move(job_id, request)
            except Exception as exc:
                logging.exception("Déplacement %s en échec", job_id)
                reason = str(exc) if isinstance(exc, MoveError) else "Échec du déplacement. Consultez le journal de l’agent."
                if not self.journal.exists():
                    self.finish(job_id, "failed", reason)
                else:
                    job = json.loads(self.journal.read_text())
                    if job["phase"] == "copying":
                        self.recover(job, reason)
                    else:
                        self.result(job_id, "running", "Copie vérifiée. Redémarrage de MinIO en attente sur la destination.")
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--spool", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    worker = Worker(args.instance, args.state, args.spool)
    last_inventory = 0
    while True:
        with (worker.state / "operation.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                try:
                    has_work = worker.journal.exists() or any((worker.spool / "requests").glob("*.json"))
                    if has_work:
                        worker.cycle()
                    if has_work or time.monotonic() - last_inventory > 20 or args.once:
                        worker.inventory()
                        last_inventory = time.monotonic()
                except Exception:
                    logging.exception("Contrôle du stockage différé")
                    if args.once:
                        raise
        if args.once:
            break
        time.sleep(3)


if __name__ == "__main__":
    main()
