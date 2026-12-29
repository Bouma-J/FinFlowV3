"""Inventaire des destinations de sauvegarde montées sur le serveur Ubuntu."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile


LOCAL_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs"}
NETWORK_FS = {"cifs", "smb3", "nfs", "nfs4"}
DEFAULT = Path("/var/backups/finflow")
DIRECTORY = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW


def backup_root(mount, default_mount):
    if mount == default_mount:
        return DEFAULT
    if mount.parts[1:2] in (("mnt",), ("media",), ("srv",)) or re.fullmatch(r"/data[0-9]*", str(mount)):
        return mount / "finflow-sauvegardes"
    return None


def local_space(path, entry):
    """Examiner le disque sans créer de dossier pendant l'inventaire."""
    fd = os.open("/", DIRECTORY)
    try:
        for index, directory in enumerate(path.parts[1:], start=1):
            try:
                child = os.open(directory, DIRECTORY, dir_fd=fd)
            except FileNotFoundError:
                if index == len(path.parts) - 1:
                    break
                raise
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            forbidden = 0o077 if index == len(path.parts) - 1 else 0o022
            if info.st_uid or stat.S_IMODE(info.st_mode) & forbidden:
                raise OSError("Répertoire de sauvegarde indisponible ou non privé")
        if not same_mount(fd, entry["id"]):
            raise OSError("Montage indisponible")
        stats = os.fstatvfs(fd)
        return stats.f_bavail * stats.f_frsize
    finally:
        os.close(fd)


def same_mount(fd, expected):
    return any(line.split() == ["mnt_id:", str(expected)] for line in
               Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines())


def publish(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
            os.fchmod(tmp.fileno(), mode)
            tmp.flush()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def discover(state):
    raw = subprocess.check_output(
        ["findmnt", "--kernel", "--list", "--json", "-o", "TARGET,SOURCE,FSTYPE,OPTIONS,UUID,MAJ:MIN,ID"],
        text=True, timeout=20)
    entries = json.loads(raw)["filesystems"]
    default_mount = max((Path(e["target"]) for e in entries
                         if Path(e["target"]) == DEFAULT or Path(e["target"]) in DEFAULT.parents),
                        key=lambda p: len(p.parts))
    records = []
    public = []
    for entry in entries:
        fstype = entry["fstype"]
        mount = Path(entry["target"])
        root = backup_root(mount, default_mount)
        if root is None or fstype not in LOCAL_FS | NETWORK_FS or "rw" not in entry["options"].split(","):
            continue
        local = fstype in LOCAL_FS
        device = (entry["uuid"] or entry["source"]) if local else entry["source"]
        identity = hashlib.sha256(f"{mount}\n{fstype}\n{device}".encode()).hexdigest()[:24]
        record = {"id": f"backup-{identity}", "path": str(root), "kind": "local" if local else "network",
                  "label": f"{'Disque du serveur' if local else 'Partage réseau'} ({mount})"}
        # Un NFS sans réponse ne doit pas suspendre les sauvegardes d'un
        # autre disque. L'accès réseau n'est testé que sur demande.
        available, free = True, None
        if local:
            try:
                free = local_space(root, entry)
            except OSError:
                available = False
        public.append(dict(record, available=available, free_bytes=free))
        records.append(dict(record, available=available, create_root=True, mount=str(mount),
                            source=entry["source"], fstype=fstype))
    publish(state / "roots.json", records, 0o600)
    publish(state / "exchange/inventory.json",
            {"updated_at": datetime.now(timezone.utc).isoformat(), "destinations": public}, 0o644)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("state", type=Path)
    discover(parser.parse_args().state)
