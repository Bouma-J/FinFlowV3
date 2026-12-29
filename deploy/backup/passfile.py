"""Retrouver le fichier de phrase de l'instance, sans interpréter le cron ou l'environnement."""
import argparse
import base64
import os
from pathlib import Path
import shlex
import stat
import sys
import tempfile

DEFAULT = Path("/root/.finflow-backup-pass")
CRON = Path("/etc/cron.d/finflow-backup")
KEY = "BACKUP_PASSPHRASE_FILE="


def valid_path(value):
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("Le chemin du fichier de phrase doit être absolu et sans caractère de contrôle.")
    return path


def settings_lines(path, private=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & (0o077 if private else 0o022) or info.st_size > 65536):
            raise ValueError("Les paramètres de sauvegarde de l’hôte doivent être protégés et appartenir à root.")
        return stream.read(65537).splitlines()


def stored_path(instance, cron):
    lines = settings_lines(instance / ".finflow-backup" / "agent.env", private=True)
    if lines is not None:
        for line in lines:
            if line.startswith(KEY):
                words = shlex.split(line)
                if len(words) == 1:
                    return valid_path(words[0][len(KEY):])
        raise ValueError("Chemin du fichier de phrase introuvable dans la configuration privée des sauvegardes.")
    # Seule la commande produite par wire-install.sh pour cette instance est reconnue.
    # shlex sépare ses arguments ; aucune substitution shell n'est effectuée.
    matches = set()
    for line in settings_lines(cron) or []:
        if not line.startswith("30 2 * * * root "):
            continue
        command = line[len("30 2 * * * root "):]
        # L'ancien générateur interpolait les chemins sans guillemets, même
        # lorsqu'un répertoire contenait des espaces. Relire ce format littéral.
        if command.startswith("FINFLOW_DIR=") and " BACKUP_ROOT=/var/backups/finflow " + KEY in command:
            old_dir, values = command[len("FINFLOW_DIR="):].split(" BACKUP_ROOT=/var/backups/finflow " + KEY, 1)
            suffix = f" {old_dir}/deploy/backup/backup.sh >> /var/log/finflow-backup.log 2>&1"
            if Path(old_dir) == instance and values.endswith(suffix):
                raw = values[:-len(suffix)]
                if raw.startswith("/"):
                    matches.add(valid_path(raw))
                    continue
        try:
            args = shlex.split(command.replace(r"\%", "%"))
        except ValueError:
            continue
        guard = ["[", "-f", str(instance / ".finflow-backup/configured"), "]", "||"]
        if args[:len(guard)] == guard:
            args = args[len(guard):]
        if (len(args) == 7 and args[0].startswith("FINFLOW_DIR=") and Path(args[0].split("=", 1)[1]) == instance
                and args[1] == "BACKUP_ROOT=/var/backups/finflow" and args[2].startswith(KEY)
                and Path(args[3]) == instance / "deploy/backup/backup.sh"
                and args[4:] == [">>", "/var/log/finflow-backup.log", "2>&1"]):
            matches.add(valid_path(args[2][len(KEY):]))
    if len(matches) > 1:
        raise ValueError("Plusieurs fichiers de phrase sont déclarés pour la même instance.")
    return next(iter(matches), None)


def ensure_secret(path, recorded):
    if not path.exists() and not path.is_symlink():
        if recorded:
            raise ValueError("Le fichier de phrase enregistré est absent. Restaurez-le depuis le coffre.")
        # umask protège aussi les nouveaux répertoires intermédiaires sans
        # modifier les permissions des parents existants (par exemple /etc).
        mask = os.umask(0o077)
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".finflow-pass-") as tmp:
                tmp.write(base64.b64encode(os.urandom(32)) + b"\n")
                tmp.flush()
                os.fsync(tmp.fileno())
                try:
                    os.link(tmp.name, path)
                    print("Phrase de sauvegarde créée. Conservez-la aussi dans un coffre hors du serveur.", file=sys.stderr)
                except FileExistsError:
                    pass
        finally:
            os.umask(mask)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not info.st_size or info.st_nlink != 1:
            raise ValueError("Le fichier de phrase doit être un fichier ordinaire, privé et non vide.")
        if info.st_mode & 0o077:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def passfile(instance, explicit=None, ensure=False, cron=CRON):
    explicit = valid_path(explicit) if explicit else None
    saved = stored_path(instance, cron)
    chosen = explicit or saved or DEFAULT
    if ensure:
        ensure_secret(chosen, saved == chosen)
    return chosen


def cron_line(instance, path):
    def quote(value):
        return shlex.quote(str(value)).replace("%", r"\%")
    return (f"30 2 * * * root [ -f {quote(instance / '.finflow-backup/configured')} ] || "
            f"FINFLOW_DIR={quote(instance)} BACKUP_ROOT=/var/backups/finflow "
            f"BACKUP_PASSPHRASE_FILE={quote(path)} {quote(instance / 'deploy/backup/backup.sh')} "
            ">> /var/log/finflow-backup.log 2>&1")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("instance", type=Path)
    parser.add_argument("--ensure", action="store_true")
    parser.add_argument("--cron-line", action="store_true")
    args = parser.parse_args()
    try:
        instance = args.instance.resolve()
        chosen = passfile(instance, os.getenv("BACKUP_PASSPHRASE_FILE"), args.ensure)
        print(cron_line(instance, chosen) if args.cron_line else chosen)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Configuration du fichier de phrase invalide. {exc}\n")
