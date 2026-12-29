#!/usr/bin/env bash
# Branche les scripts de sauvegarde sur une instance installée.
# Appelé par ubuntu-install.sh / ubuntu-install-ip.sh / ubuntu-update.sh :
#   bash deploy/backup/wire-install.sh /opt/finflow
#
# Les dumps vont dans /var/backups/finflow (hors du dépôt /opt/finflow).
set -euo pipefail

DIR="${1:-}"
[[ -n "$DIR" && -d "$DIR" ]] || {
  echo "[ERR] Usage: wire-install.sh /opt/finflow" >&2
  exit 1
}

SCRIPT_SRC="${DIR}/deploy/backup"
BACKUP_ROOT="/var/backups/finflow"
mkdir -p "${DIR}/scripts" "${BACKUP_ROOT}/snapshots" /var/log
chmod 700 "${BACKUP_ROOT}" 2>/dev/null || true

chmod +x "${SCRIPT_SRC}/backup.sh" "${SCRIPT_SRC}/restore.sh" \
  "${SCRIPT_SRC}/verify.sh" "${SCRIPT_SRC}/selftest.sh" 2>/dev/null || true

ln -sfn "${SCRIPT_SRC}/backup.sh" "${DIR}/scripts/backup.sh"
ln -sfn "${SCRIPT_SRC}/restore.sh" "${DIR}/scripts/restore.sh"
ln -sfn "${SCRIPT_SRC}/verify.sh" "${DIR}/scripts/verify.sh"

cat > "${DIR}/scripts/backup-db.sh" <<EOF
#!/usr/bin/env bash
# Compatibilité : l'ancien cron appelait backup-db.sh (dump SQL seul).
set -euo pipefail
export FINFLOW_DIR="${DIR}"
exec "${SCRIPT_SRC}/backup.sh" "\$@"
EOF
chmod +x "${DIR}/scripts/backup-db.sh"

cron_line="$(python3 -I "$SCRIPT_SRC/passfile.py" "$DIR" --ensure --cron-line)"

if [[ -d /etc/cron.d ]]; then
  cat > /etc/cron.d/finflow-backup <<EOF
# FinFlow — archive chiffrée quotidienne à 02:30 jusqu'au premier réglage dans l'écran Sauvegardes
# Destination : ${BACKUP_ROOT}/snapshots (hors du projet ${DIR})
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
${cron_line}
EOF
  chmod 644 /etc/cron.d/finflow-backup
  echo "[OK] Cron de 02:30 installé. Le calendrier Groupe prend le relais dès le premier réglage."
else
  echo "[WARN] /etc/cron.d absent — cron de sauvegarde non posé." >&2
fi

echo "[OK] Wrappers : ${DIR}/scripts/backup.sh restore.sh verify.sh backup-db.sh"
