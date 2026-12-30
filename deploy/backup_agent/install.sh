#!/usr/bin/env bash
set -euo pipefail
dir="$(realpath -e "$1")"
state="$dir/.finflow-backup"
src="$dir/deploy/backup_agent"
[[ $EUID == 0 ]] || { echo "Privilèges root requis pour installer les sauvegardes." >&2; exit 1; }

# Le processus Web n'a accès qu'aux demandes et aux résultats. Les exécutables,
# la configuration de Compose et le registre de rétention restent protégés.
python3 -I - "$dir" <<'PY'
from pathlib import Path
import stat
import sys

root = Path(sys.argv[1])
deploy = root / "deploy"
paths = {root, *root.parents, deploy, root / ".env", *root.glob("docker-compose*.yml"),
         deploy / "compose-files.sh", deploy / "lan-firewall.sh", deploy / "storage_agent",
         deploy / "storage_agent/maintenance.sh", deploy / "backup", deploy / "backup_agent"}
for subdir, names in (("backup", ("backup.sh", "dossier-files.sql", "lib.sh", "objects.py", "passfile.py", "verify.sh")),
                      ("backup_agent", ("discover.py", "worker.py", "finflow-backup@.service", "finflow-backup@.timer"))):
    paths.update(deploy / subdir / name for name in names)
for p in (root / ".finflow-storage.override.json", root / ".finflow-backup", Path("/var/lib/finflow-backup-agent")):
    if p.exists() or p.is_symlink():
        paths.add(p)
for p in paths:
    s = p.lstat()
    if s.st_uid or s.st_mode & 0o022 or stat.S_ISLNK(s.st_mode):
        sys.exit(f"Le service de sauvegarde exige un chemin protégé appartenant à root : {p}")
PY
install -d -m 0700 "$state" "$state/exchange/requests" /var/lib/finflow-backup-agent
install -d -m 0755 "$state/exchange" "$state/exchange/results"
# Mémoriser le chemin de la phrase utilisée par le snapshot pré-update et le cron historique.
pass_file="$(python3 -I "$dir/deploy/backup/passfile.py" "$dir" --ensure)"
python3 -I - "$state/agent.env" "$pass_file" <<'PY'
import os
from pathlib import Path
import sys
import tempfile
path, secret = Path(sys.argv[1]), sys.argv[2]
if not Path(secret).is_absolute() or any(ord(c) < 32 for c in secret):
    sys.exit("Chemin de la phrase de sauvegarde invalide.")
with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
    f.write('BACKUP_PASSPHRASE_FILE="' + secret.replace("\\", "\\\\").replace('"', '\\"') + '"\n')
os.replace(f.name, path)
PY
install -m 0644 "$src"/finflow-backup@.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now "$(systemd-escape --path --template=finflow-backup@.timer "$dir")"
