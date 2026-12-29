#!/usr/bin/env bash
# Appelé par les procédures Ubuntu d'installation et de mise à jour.
set -euo pipefail
dir="$(realpath -e "$1")"
src="$dir/deploy/storage_agent"
state="$dir/.finflow-storage"
[[ $EUID == 0 ]] || { echo "Installation du service hôte : privilèges root requis." >&2; exit 1; }

# Les scripts, fichiers Compose et répertoires d'installation qu'exécutera le
# service hôte doivent rester sous le contrôle de l'exploitant du serveur.
python3 -I - "$dir" <<'PY'
import stat
import sys
from pathlib import Path

root = Path(sys.argv[1])
paths = [root, *root.parents, root / "deploy", root / "deploy/compose-files.sh",
         root / "deploy/storage_agent", root / ".env", *root.glob("docker-compose*.yml"),
         *[root / "deploy/storage_agent" / f for f in
           ("discover.py", "worker.py", "finflow-storage@.service", "finflow-storage@.timer")]]
paths.extend(p for p in (root / ".finflow-storage", root / ".finflow-storage.override.json")
             if p.exists() or p.is_symlink())
for path in paths:
    info = path.lstat()
    if info.st_uid or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
        sys.exit(f"Le service de stockage nécessite un chemin protégé appartenant à root : {path}")
PY
install -d -m 0700 "$state"
install -d -m 0755 "$state/exchange" "$state/exchange/results"
install -d -m 0700 "$state/exchange/requests"
install -m 0644 "$src"/finflow-storage@.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now "$(systemd-escape --path --template=finflow-storage@.timer "$dir")"
