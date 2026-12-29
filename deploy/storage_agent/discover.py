"""Inventorier les systèmes de fichiers locaux utilisables par le MinIO serveur."""
import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path


def storage_root(mount):
    if mount == Path("/"):
        return Path("/srv/finflow-documents")
    if mount.parts[1:2] in (("mnt",), ("media",), ("srv",)) or re.fullmatch(r"/data[0-9]*", str(mount)):
        return mount / "finflow-documents"
    return None


def prepare_root(path, device):
    """Utiliser des descripteurs de répertoires pour rester sur le disque inventorié."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parent.parts[1:]:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
            info = os.fstat(fd)
            if info.st_uid or info.st_mode & 0o022:
                return False
        parent = os.fstat(fd)
        if device != f"{os.major(parent.st_dev)}:{os.minor(parent.st_dev)}":
            return False
        try:
            os.mkdir(path.name, mode=0o700, dir_fd=fd)
        except FileExistsError:
            pass
        info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        return (stat.S_ISDIR(info.st_mode) and info.st_dev == parent.st_dev
                and info.st_uid == 0 and not info.st_mode & 0o077)
    finally:
        os.close(fd)


def discover(state):
    mounts = subprocess.run(
        ["findmnt", "--kernel", "--json", "--list", "-o", "TARGET,SOURCE,FSTYPE,OPTIONS,UUID,MAJ:MIN,FSROOT"],
        check=True, capture_output=True, text=True,
    )
    records = []
    for entry in json.loads(mounts.stdout)["filesystems"]:
        mount = Path(entry["target"])
        root = storage_root(mount)
        if (root is None or entry["fstype"] not in {"ext4", "ext3", "xfs", "btrfs"}
                or "rw" not in entry["options"].split(",") or not entry["source"].startswith("/dev/")
                or (entry["fsroot"] != "/" and entry["fstype"] != "btrfs")):
            continue
        device = entry["maj:min"]
        try:
            if not prepare_root(root, device):
                continue
        except OSError:
            continue
        pin = entry["uuid"] or device
        identity = hashlib.sha256(f"{mount}\n{pin}".encode()).hexdigest()[:16]
        records.append({"id": f"disk-{identity}", "label": f"{entry['source']} ({mount})",
                        "device": pin, "path": str(root)})
    fd, name = tempfile.mkstemp(dir=state, prefix=".disks-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(records, output, ensure_ascii=False)
        os.replace(name, state / "roots.json")
    finally:
        Path(name).unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("state", type=Path)
    discover(parser.parse_args().state)
