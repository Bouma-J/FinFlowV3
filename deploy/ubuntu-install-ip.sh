#!/usr/bin/env bash
# =========================================================================
# FIN_FLOW — déploiement Ubuntu par adresse IP (sans nom de domaine)
#
# Cible : réseau interne (adresse privée et CIDR LAN requis).
# HTTP par défaut. HTTPS optionnel avec certificat auto-signé.
#   sudo bash deploy/tls-ip/enable-ip-tls.sh /opt/finflow --self-signed
#
# Usage :
#   sudo bash deploy/ubuntu-install-ip.sh
#
# Dépôt public : aucun jeton. S'il redevient privé, le script demande
# un jeton GitHub (Contents: Read) et le range hors du projet.
#
# Variante avec noms DNS internes :
#   sudo bash deploy/ubuntu-install.sh
#
# Mise à jour d'une instance déjà déployée :
#   sudo bash deploy/ubuntu-update.sh
# =========================================================================
set -euo pipefail

INSTALL_DIR_DEFAULT="${INSTALL_DIR_DEFAULT:-/opt/finflow}"
COMPOSE_FILES="-f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.ip.yml"
DEPLOY_MODE="ip"
ENABLE_TLS=0
TLS_MODE=""
LAN_CIDR=""
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/lib-ubuntu.sh"
REPO_URL_DEFAULT="${REPO_URL:-$FINFLOW_REPO_DEFAULT}"

if [[ -t 1 ]]; then
  C_INFO='\033[1;36m'
  C_OK='\033[1;32m'
  C_WARN='\033[1;33m'
  C_ERR='\033[1;31m'
  C_RST='\033[0m'
else
  C_INFO='' C_OK='' C_WARN='' C_ERR='' C_RST=''
fi

log()  { echo -e "${C_INFO}[INFO]${C_RST} $*"; }
ok()   { echo -e "${C_OK}[OK]${C_RST} $*"; }
warn() { echo -e "${C_WARN}[WARN]${C_RST} $*"; }
err()  { echo -e "${C_ERR}[ERR]${C_RST} $*" >&2; }
die()  { err "$*"; exit 1; }

installation_exit_notice() {
  local rc=$?
  local dir="${INSTALL_DIR:-}"
  if [[ "$rc" -ne 0 && -n "$dir" && -f "$dir/.env" && -f "$dir/.finflow-install-state" ]]; then
    echo "[WARN] Installation interrompue ; secrets et données conservés. Reprise : sudo bash $dir/deploy/ubuntu-install-ip.sh --resume $dir" >&2
    echo "[INFO] Si le téléchargement d'une image échoue, adaptez MINIO_IMAGE / MINIO_CLIENT_IMAGE dans $dir/.env avant la reprise." >&2
  fi
}
trap installation_exit_notice EXIT

need_root() {
  if [[ "${EUID}" -ne 0 ]]; then
    die "Exécutez ce script en root : sudo bash deploy/ubuntu-install-ip.sh"
  fi
}

prompt() {
  local label="$1"
  local def="${2:-}"
  if [[ -n "$def" ]]; then
    finflow_read -r -p "$label [$def] : " REPLY
    REPLY="${REPLY:-$def}"
  else
    finflow_read -r -p "$label : " REPLY
  fi
}

prompt_secret() {
  local label="$1"
  local def="${2:-}"
  if [[ -n "$def" ]]; then
    finflow_read -r -s -p "$label [généré si vide] : " REPLY
    echo
    REPLY="${REPLY:-$def}"
  else
    finflow_read -r -s -p "$label : " REPLY
    echo
  fi
}

ask_yes_no() {
  local label="$1"
  local def="${2:-y}"
  local hint="y/N"
  [[ "$def" == "y" || "$def" == "Y" ]] && hint="Y/n"
  finflow_read -r -p "$label [$hint] : " REPLY
  REPLY="${REPLY:-$def}"
  [[ "$REPLY" =~ ^[yYoO] ]]
}

rand_secret() {
  openssl rand -base64 48 | tr -d '\n'
}

rand_fernet_key() {
  # Clé Fernet (32 octets, base64 url-safe) pour chiffrement SMTP / secrets au repos
  openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n'
}

validate_fernet_key() {
  printf '%s' "$1" | python3 -c '
import base64, re, sys
key = sys.stdin.read()
if not re.fullmatch(r"[A-Za-z0-9_-]{43}=", key):
    raise SystemExit(1)
try:
    raw = base64.urlsafe_b64decode(key)
except (ValueError, base64.binascii.Error):
    raise SystemExit(1)
raise SystemExit(0 if len(raw) == 32 else 1)
'
}

rand_password() {
  # Hex URL-safe pour .env, URLs PostgreSQL et MC_HOST MinIO.
  openssl rand -hex 18
  echo
}

escape_env() {
  # Les valeurs Compose single-quoted sont littérales, notamment les $ des mots de passe SMTP.
  printf '%s' "$1" | sed "s/'/\\\\'/g"
}

env_line() {
  local key="$1"
  local val="$2"
  printf "%s='%s'\n" "$key" "$(escape_env "$val")"
}

detect_default_ip() {
  local ip=""
  ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '/src/ {for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}' || true)"
  if [[ -z "$ip" ]]; then
    ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
  fi
  printf '%s' "${ip:-}"
}

is_ipv4() {
  python3 - "$1" <<'PY' >/dev/null 2>&1
import ipaddress, sys
ip = ipaddress.ip_address(sys.argv[1])
raise SystemExit(0 if isinstance(ip, ipaddress.IPv4Address) else 1)
PY
}

is_private_ip() {
  python3 - "$1" <<'PY' >/dev/null 2>&1
import ipaddress, sys
ip = ipaddress.ip_address(sys.argv[1])
ranges = map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
raise SystemExit(0 if any(ip in net for net in ranges) else 1)
PY
}

valid_image_ref() { [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._:/@-]*$ ]]; }

detect_default_lan_cidr() {
  bash "$SCRIPT_DIR/lan-firewall.sh" detect-default-cidr
}

validate_lan_settings() {
  LAN_CIDR="$(bash "$SCRIPT_DIR/lan-firewall.sh" validate-cidr "$LAN_CIDR")" \
    || die "CIDR LAN invalide : $LAN_CIDR"
  ip -4 -o addr show scope global | awk '$2 !~ /^(docker|br-|veth)/ {split($4, a, "/"); print a[1]}' \
    | grep -Fxq "$APP_IP" || die "L'adresse ${APP_IP} n'est pas attribuée à une interface LAN du serveur."
  python3 - "$APP_IP" "$LAN_CIDR" <<'PY' >/dev/null 2>&1 \
    || die "L'adresse IP FinFlow doit appartenir au réseau LAN privé autorisé ($LAN_CIDR)."
import ipaddress, sys
ip = ipaddress.ip_address(sys.argv[1])
net = ipaddress.ip_network(sys.argv[2])
raise SystemExit(0 if ip in net and ip.is_private else 1)
PY
}

detect_ubuntu() {
  if [[ ! -f /etc/os-release ]]; then
    die "OS non détecté (/etc/os-release manquant)."
  fi
  # shellcheck disable=SC1091
  . /etc/os-release
  [[ "${ID:-}" == "ubuntu" ]] || die "Ce script cible Ubuntu (détecté: ${ID:-inconnu})."
  case "${VERSION_ID:-}" in
    22.04|24.04|26.04) ok "Ubuntu ${VERSION_ID} LTS détecté." ;;
    *) warn "Ubuntu ${VERSION_ID:-?} — cibles LTS prévues : 22.04, 24.04 et 26.04." ;;
  esac
}

install_base_packages() {
  log "Mise à jour APT et paquets de base…"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get upgrade -y
  local -a packages=(
    ca-certificates curl wget gnupg lsb-release \
    apt-transport-https software-properties-common \
    unzip jq htop net-tools openssl ufw fail2ban \
    dnsutils rsync openssh-server \
    nginx
  )
  [[ -n "${FINFLOW_LOCAL_SOURCE_DIR:-}" ]] || packages+=(git)
  apt-get install -y "${packages[@]}"
  ok "Paquets système installés."
}

install_docker() {
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    local compose_version
    compose_version="$(docker compose version --short 2>/dev/null)"
    compose_version="${compose_version#v}"
    if dpkg --compare-versions "$compose_version" ge 2.24.4; then
      systemctl enable --now docker
      ok "Docker déjà installé : $(docker --version), Compose ${compose_version}"
      return
    fi
    warn "Docker Compose ${compose_version} est trop ancien ; installation de la version requise (≥ 2.24.4)."
  fi
  log "Installation Docker Engine + Compose plugin…"
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
    -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  # shellcheck disable=SC1091
  . /etc/os-release
  local ubuntu_codename="${UBUNTU_CODENAME:-${VERSION_CODENAME:-}}"
  [[ -n "$ubuntu_codename" ]] || die "Nom de version Ubuntu introuvable pour le dépôt Docker."
  rm -f /etc/apt/sources.list.d/docker.list
  cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: ${ubuntu_codename}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
  apt-get update -y
  apt-get install -y docker-ce docker-ce-cli containerd.io \
    docker-buildx-plugin docker-compose-plugin
  local compose_version
  compose_version="$(docker compose version --short 2>/dev/null)"
  compose_version="${compose_version#v}"
  dpkg --compare-versions "$compose_version" ge 2.24.4 \
    || die "Docker Compose ${compose_version:-inconnu} ne prend pas en charge !override (2.24.4 requis)."
  systemctl enable --now docker
  ok "Docker installé."
}

configure_ufw() {
  local ports="22 80 9000"
  [[ "${ENABLE_TLS:-0}" -eq 1 ]] && ports="${ports} 443"
  log "Restriction UFW et Docker au LAN ${LAN_CIDR}…"
  bash "$INSTALL_DIR/deploy/lan-firewall.sh" apply "$LAN_CIDR" "$ports" \
    "$INSTALL_DIR/deploy/lan-firewall.sh"
}

prepare_install_dir() {
  local dir="$1"
  local repo="$2"
  local branch="$3"

  [[ ! -e "$dir/.env" ]] || die "Un .env existe déjà dans $dir. L'installateur refuse d'écraser les secrets ; utilisez ubuntu-update.sh."
  mkdir -p "$dir"
  if [[ -n "${FINFLOW_LOCAL_SOURCE_DIR:-}" ]]; then
    local source_dir="$(cd "$FINFLOW_LOCAL_SOURCE_DIR" && pwd)"
    [[ -f "$source_dir/docker-compose.yml" && -f "$source_dir/docker-compose.ip.yml" ]] \
      || die "Archive locale incomplète : docker-compose.yml ou docker-compose.ip.yml manquant."
    [[ -z "$(ls -A "$dir" 2>/dev/null || true)" ]] \
      || die "Le répertoire $dir n'est pas vide ; choisissez un répertoire neuf ou reprenez l'installation interrompue."
    cp -a "$source_dir/." "$dir/"
    log "Code copié depuis l'archive locale vers $dir (sans Git)."
  elif [[ -f "$dir/docker-compose.yml" && -f "$dir/docker-compose.prod.yml" ]]; then
    [[ -d "$dir/.git" ]] || die "Le projet présent dans $dir n'est pas un dépôt Git."
    finflow_prepare_git_auth
    log "Projet déjà présent dans $dir — synchronisation stricte de $branch…"
    if finflow_git "$dir" remote get-url origin >/dev/null 2>&1; then
      finflow_git "$dir" remote set-url origin "$repo"
    else
      finflow_git "$dir" remote add origin "$repo"
    fi
    finflow_git "$dir" fetch origin "$branch" --prune
    if finflow_git "$dir" show-ref --verify --quiet "refs/heads/$branch"; then
      finflow_git "$dir" checkout "$branch"
    else
      finflow_git "$dir" checkout --track -b "$branch" "origin/$branch"
    fi
    finflow_git "$dir" pull --ff-only origin "$branch"
  else
    if [[ -n "$(ls -A "$dir" 2>/dev/null || true)" ]]; then
      die "Le répertoire $dir n'est pas vide et ne contient pas FinFlow."
    fi
    log "Clone de $repo → $dir (branche $branch)…"
    finflow_prepare_git_auth
    finflow_clone "$repo" "$dir" "$branch" \
      || die "git clone impossible. Si le dépôt est privé, relancez avec un jeton GitHub (Contents: Read)."
  fi

  if [[ ! -f "$dir/docker-compose.ip.yml" ]]; then
    die "docker-compose.ip.yml manquant — tirez la dernière version du dépôt (git pull)."
  fi
  ok "Code prêt dans $dir"
}

write_env_file() {
  local dir="$1"
  local env_file="$dir/.env"
  local base_url="http://${APP_IP}"
  [[ ! -e "$env_file" ]] || die "Refus d'écraser le fichier de secrets existant : $env_file"

  {
    echo "# Généré par deploy/ubuntu-install-ip.sh — $(date -Iseconds)"
    echo "# Mode IP — ne pas committer. HTTPS via deploy/tls-ip/enable-ip-tls.sh"
    echo
    env_line DJANGO_SECRET_KEY "$DJANGO_SECRET_KEY"
    echo 'DJANGO_DEBUG="False"'
    env_line DJANGO_ALLOWED_HOSTS "${APP_IP},localhost,127.0.0.1,backend"
    echo 'DJANGO_SECURE_SSL_REDIRECT="False"'
    echo 'DJANGO_SECURE_HSTS_SECONDS="0"'
    echo 'DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS="False"'
    echo 'DJANGO_SECURE_HSTS_PRELOAD="False"'
    env_line DJANGO_CORS_ALLOWED_ORIGINS "$base_url"
    env_line FRONTEND_BASE_URL "$base_url"
    env_line FINFLOW_PUBLIC_IP "$APP_IP"
    env_line POSTGRES_IMAGE "${POSTGRES_IMAGE:-postgres:16-alpine}"
    env_line REDIS_IMAGE "${REDIS_IMAGE:-redis:7-alpine}"
    env_line MINIO_IMAGE "$MINIO_IMAGE"
    env_line MINIO_CLIENT_IMAGE "$MINIO_CLIENT_IMAGE"
    env_line PYTHON_BASE_IMAGE "${PYTHON_BASE_IMAGE:-python:3.12-slim}"
    env_line NODE_BUILD_IMAGE "${NODE_BUILD_IMAGE:-node:24-alpine}"
    env_line NGINX_RUNTIME_IMAGE "${NGINX_RUNTIME_IMAGE:-nginx:1.30-alpine}"
    echo 'SEED_DEMO="0"'
    echo 'SMTP_SSL_VERIFY="1"'
    env_line FIELD_ENCRYPTION_KEY "$FIELD_ENCRYPTION_KEY"
    echo
    env_line POSTGRES_PASSWORD "$POSTGRES_PASSWORD"
    echo
    env_line MINIO_ROOT_USER "$MINIO_ROOT_USER"
    env_line MINIO_ROOT_PASSWORD "$MINIO_ROOT_PASSWORD"
    env_line AWS_S3_CUSTOM_DOMAIN "${APP_IP}:9000"
    echo 'AWS_S3_URL_PROTOCOL="http:"'
    echo 'AWS_STORAGE_BUCKET_NAME="finflow-documents"'
    echo
    # Pile e-mail : backend SMTP + worker Celery (alertes async) via Compose
    env_line EMAIL_BACKEND "$EMAIL_BACKEND"
    env_line EMAIL_HOST "$EMAIL_HOST"
    env_line EMAIL_PORT "$EMAIL_PORT"
    env_line EMAIL_USE_TLS "$EMAIL_USE_TLS"
    env_line EMAIL_USE_SSL "$EMAIL_USE_SSL"
    env_line EMAIL_HOST_USER "$EMAIL_HOST_USER"
    env_line EMAIL_HOST_PASSWORD "$EMAIL_HOST_PASSWORD"
    env_line DEFAULT_FROM_EMAIL "$DEFAULT_FROM_EMAIL"
  } > "$env_file"

  chmod 600 "$env_file"
  ok "Fichier .env écrit (${env_file})."
}

write_install_state() {
  local dir="$1"
  printf '%s\n' "$LAN_CIDR" > "$dir/.finflow-lan-cidr"
  chmod 644 "$dir/.finflow-lan-cidr"
  {
    printf 'LAN_CIDR=%s\n' "$LAN_CIDR"
    printf 'TLS_MODE=%s\n' "$TLS_MODE"
  } > "$dir/.finflow-install-state"
  chmod 600 "$dir/.finflow-install-state"
}

resume_install() {
  local dir="${1:-$INSTALL_DIR_DEFAULT}" key value
  [[ -f "$dir/.env" ]] || die "Aucun .env à reprendre dans $dir. Relancez l'installation normale."
  [[ -f "$dir/.finflow-install-state" ]] || die "État de reprise absent : $dir/.finflow-install-state. L'installation est trop ancienne pour une reprise automatique."
  [[ -f "$dir/deploy/lan-firewall.sh" ]] || die "Script LAN manquant dans $dir/deploy/lan-firewall.sh. Actualisez le dépôt avant reprise."
  INSTALL_DIR="$dir"
  while IFS='=' read -r key value; do
    case "$key" in
      LAN_CIDR) LAN_CIDR="$value" ;;
      TLS_MODE) TLS_MODE="$value" ;;
    esac
  done < "$dir/.finflow-install-state"
  APP_IP="$(python3 - "$dir/.env" <<'PY'
import sys
for line in open(sys.argv[1], encoding="utf-8"):
    if line.startswith("FINFLOW_PUBLIC_IP="):
        value = line.split("=", 1)[1].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        print(value)
        break
PY
)"
  [[ -n "$APP_IP" && -n "$LAN_CIDR" ]] || die "IP ou CIDR LAN absent du fichier de reprise."
  validate_lan_settings
  ENABLE_TLS=0
  [[ "$TLS_MODE" == "selfsigned" ]] && ENABLE_TLS=1

  log "Reprise de l'installation partielle dans $dir"
  install_docker
  systemctl enable --now nginx
  systemctl enable --now fail2ban 2>/dev/null || true
  configure_ufw
  write_nginx_ip "$APP_IP"
  write_helpers "$dir"
  start_stack "$dir"
  post_deploy_commands "$dir"
  if [[ "$ENABLE_TLS" -eq 1 && ! -f "$dir/.finflow-tls-mode" ]]; then
    bash "$dir/deploy/tls-ip/enable-ip-tls.sh" "$dir" --self-signed
  fi
  rm -f "$dir/.finflow-install-state"
  print_summary
}

write_nginx_ip() {
  local app_ip="$1"

  # Retirer les vhosts domaine/TLS éventuels d'une install précédente
  rm -f /etc/nginx/sites-enabled/finflow-minio
  rm -f /etc/nginx/sites-enabled/default

  cat > /etc/nginx/sites-available/finflow <<EOF
# FIN_FLOW — accès par IP (généré par ubuntu-install-ip.sh)
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name ${app_ip} _;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 120s;
        client_max_body_size 25m;
    }
}
EOF

  ln -sf /etc/nginx/sites-available/finflow /etc/nginx/sites-enabled/finflow
  nginx -t
  systemctl enable nginx
  systemctl reload nginx
  ok "Nginx HTTP configuré pour http://${app_ip}/"
}

start_stack() {
  local dir="$1"
  cd "$dir"
  bash "$dir/deploy/storage_agent/install.sh" "$dir"
  bash "$dir/deploy/backup_agent/install.sh" "$dir"
  source "$dir/deploy/storage_agent/maintenance.sh"
  finflow_lock_storage "$dir"
  COMPOSE_FILES="$(bash "$dir/deploy/compose-files.sh" "$dir")"
  log "Build & démarrage Docker Compose (prod + IP)…"
  # shellcheck disable=SC2086
  docker compose $COMPOSE_FILES pull
  # shellcheck disable=SC2086
  docker compose $COMPOSE_FILES up -d --build
  ok "Stack démarrée."

  log "Attente health API (max ~3 min)…"
  local i
  for i in $(seq 1 36); do
    if curl -fsS http://127.0.0.1:8080/api/v1/health/ >/dev/null 2>&1; then
      ok "API prête : http://127.0.0.1:8080/api/v1/health/"
      return
    fi
    sleep 5
  done
  docker compose $COMPOSE_FILES logs --tail=100 backend db minio frontend || true
  die "L'API n'est pas saine après le démarrage. Corrigez les logs avant de poursuivre."
}

write_helpers() {
  local dir="$1"
  mkdir -p "$dir/scripts"

  cat > "$dir/scripts/finflow" <<EOF
#!/usr/bin/env bash
set -euo pipefail
cd "$dir"
if [[ -f "$dir/deploy/compose-files.sh" ]]; then
  exec docker compose \$(bash "$dir/deploy/compose-files.sh" "$dir") "\$@"
fi
exec docker compose $COMPOSE_FILES "\$@"
EOF
  chmod +x "$dir/scripts/finflow"

  if [[ -f "$dir/deploy/backup/wire-install.sh" ]]; then
    bash "$dir/deploy/backup/wire-install.sh" "$dir" \
      || die "Cron de sauvegarde non posé (/var/backups/finflow)."
  else
    die "deploy/backup/wire-install.sh manquant — sauvegarde automatique obligatoire."
  fi

  echo "$DEPLOY_MODE" > "$dir/.finflow-deploy-mode"
  chmod 644 "$dir/.finflow-deploy-mode"

  if [[ -f "$dir/deploy/ubuntu-update.sh" ]]; then
    chmod +x "$dir/deploy/ubuntu-update.sh"
    ln -sf "$dir/deploy/ubuntu-update.sh" "$dir/scripts/update.sh"
    ln -sf "$dir/deploy/ubuntu-update.sh" /usr/local/bin/finflow-update
  fi

  ln -sf "$dir/scripts/finflow" /usr/local/bin/finflow
  ok "Helpers : finflow, finflow-update, $dir/scripts/backup.sh"
}

post_deploy_commands() {
  local dir="$1"
  cd "$dir"
  log "Post-déploiement : migrations, rôles, bootstrap filiales…"
  # shellcheck disable=SC2086
  docker compose $COMPOSE_FILES exec -T backend \
    python manage.py migrate --noinput
  ok "Migrations OK."

  # shellcheck disable=SC2086
  docker compose $COMPOSE_FILES exec -T backend \
    python manage.py sync_role_packs
  ok "Packs de rôles synchronisés."

  # shellcheck disable=SC2086
  docker compose $COMPOSE_FILES exec -T backend \
    python manage.py bootstrap_all_tenants
  ok "Filiales bootstrapées (circuits ML / Dation / Formalisation)."

  log "Vérification pile e-mail (cryptography, backend SMTP, worker)…"
  # shellcheck disable=SC2086
  if docker compose $COMPOSE_FILES exec -T backend \
    python manage.py shell -c "
from django.conf import settings
from cryptography.fernet import Fernet  # noqa: F401
from apps.common.secret_crypto import encrypt_str, decrypt_str
assert decrypt_str(encrypt_str('install-check')) == 'install-check'
backend = settings.EMAIL_BACKEND or ''
assert 'smtp' in backend.lower(), backend
print('OK EMAIL_BACKEND=smtp')
print('OK SMTP_SSL_VERIFY=', getattr(settings, 'SMTP_SSL_VERIFY', None))
print('OK FIELD_ENCRYPTION=', 'set' if (getattr(settings, 'FIELD_ENCRYPTION_KEY', '') or '').strip() else 'derived')
print('OK DEFAULT_FROM_EMAIL=', settings.DEFAULT_FROM_EMAIL)
"
  then
    ok "Pile crypto / settings e-mail OK."
  else
    warn "Vérification e-mail incomplète — contrôlez les logs backend."
  fi

  # shellcheck disable=SC2086
  if docker compose $COMPOSE_FILES ps --status running 2>/dev/null | grep -qE '[[:space:]]worker[[:space:]]'; then
    ok "Worker Celery actif (envoi async des alertes)."
  else
    warn "Worker Celery non détecté — les alertes e-mail async ne partiront pas."
  fi
}

print_summary() {
  local scheme="http"
  local title="déploiement IP / HTTP terminé"
  local extra_tls=""
  if [[ "${ENABLE_TLS:-0}" -eq 1 ]]; then
    scheme="https"
    title="déploiement IP / HTTPS terminé"
    extra_tls="  TLS          : certificat auto-signé (avertissement navigateur) · HSTS off
"
  fi
  cat <<EOF

${C_OK}═══════════════════════════════════════════════════════════${C_RST}
${C_OK} FIN_FLOW — ${title}${C_RST}
${C_OK}═══════════════════════════════════════════════════════════${C_RST}

  Application : ${scheme}://${APP_IP}/
  API health  : ${scheme}://${APP_IP}/api/v1/health/
  MinIO API   : ${scheme}://${APP_IP}:9000/
  Répertoire  : ${INSTALL_DIR}
  Compose     : finflow ps   |   finflow logs -f backend
${extra_tls}
  Prochaines étapes :
    1. Créer un super-utilisateur :
         cd ${INSTALL_DIR}
         finflow exec backend python manage.py createsuperuser
    2. Vérifier bootstrap (si filiales déjà créées) :
         finflow exec backend python manage.py bootstrap_all_tenants
    3. E-mail : Administration → Alertes e-mail (SMTP filiale) + bouton Test
       (repli global déjà dans .env si configuré à l'install)
    4. Sauvegardes auto : calendrier Groupe dans Administration → Supervision → Sauvegardes.
       Avant le premier réglage, sauvegarde à 02:30 dans /var/backups/finflow/snapshots.
       Épreuve : ${INSTALL_DIR}/scripts/restore.sh --target drill --snapshot <dir>
       Sinistre : … --target live --confirm=RESTORE
    5. Mises à jour ultérieures (copie propre, sans git pull dans /opt/finflow) :
         sudo git clone https://github.com/Bouma-J/FinFlowV3.git /opt/finflow-update
         sudo bash /opt/finflow-update/deploy/ubuntu-update.sh
         # ensuite : sudo finflow-update

  Conservez précieusement le fichier ${INSTALL_DIR}/.env (secrets,
  dont FIELD_ENCRYPTION_KEY — ne pas régénérer après sauvegarde de mots de passe SMTP).
  Copiez aussi /root/.finflow-backup-pass dans un coffre sécurisé hors serveur.

  HTTPS plus tard (instance déjà en HTTP) :
    sudo bash ${INSTALL_DIR}/deploy/tls-ip/enable-ip-tls.sh ${INSTALL_DIR} --self-signed

  Passage ultérieur à des noms DNS internes :
    sudo bash ${INSTALL_DIR}/deploy/ubuntu-install.sh

EOF
}

collect_inputs() {
  echo
  echo "========== Déploiement FIN_FLOW par IP =========="
  echo "  Sans domaine DNS · IP privée · HTTP ou HTTPS auto-signé"
  echo

  if [[ -n "${FINFLOW_LOCAL_INSTALL_DIR:-}" ]]; then
    INSTALL_DIR="$FINFLOW_LOCAL_INSTALL_DIR"
    echo "Répertoire d'installation : $INSTALL_DIR"
  else
    prompt "Répertoire d'installation" "$INSTALL_DIR_DEFAULT"
    INSTALL_DIR="$REPLY"
  fi

  if [[ -n "${FINFLOW_LOCAL_SOURCE_DIR:-}" ]]; then
    REPO_URL="archive locale"
    GIT_BRANCH="sans Git"
    echo "Source du code : archive locale (sans Git)"
  else
    prompt "URL du dépôt Git" "$REPO_URL_DEFAULT"
    REPO_URL="$REPLY"
    prompt "Branche Git" "${GIT_BRANCH:-main}"
    GIT_BRANCH="$REPLY"
    finflow_prepare_git_auth
    if [[ -f "$FINFLOW_GIT_TOKEN_FILE" ]]; then
      ok "Jeton GitHub déjà enregistré (${FINFLOW_GIT_TOKEN_FILE})."
    else
      prompt_secret "Jeton GitHub (laisser vide si le dépôt est public)" ""
      if [[ -n "$REPLY" ]]; then
        finflow_save_github_token "$REPLY"
        unset REPLY
        ok "Jeton enregistré (${FINFLOW_GIT_TOKEN_FILE}, mode 600)."
      else
        ok "Pas de jeton — clone public, sans authentification."
      fi
    fi
  fi

  DEFAULT_IP="$(detect_default_ip)"
  prompt "Adresse IP d'accès (IPv4)" "${DEFAULT_IP}"
  APP_IP="$REPLY"
  is_ipv4 "$APP_IP" || die "Adresse IPv4 invalide : ${APP_IP}"
  is_private_ip "$APP_IP" || die "Le mode LAN exige une adresse privée RFC1918 (10/8, 172.16/12 ou 192.168/16)."
  prompt "CIDR du réseau local autorisé" "$(detect_default_lan_cidr)"
  LAN_CIDR="$REPLY"
  validate_lan_settings

  prompt "Image MinIO accessible depuis ce serveur" "${MINIO_IMAGE:-pgsty/silo:RELEASE.2026-10-26T00-00-00Z}"
  MINIO_IMAGE="$REPLY"
  valid_image_ref "$MINIO_IMAGE" || die "Référence d'image MinIO invalide."
  prompt "Image du client MinIO (mcli, même image Silo par défaut)" "${MINIO_CLIENT_IMAGE:-pgsty/silo:RELEASE.2026-10-26T00-00-00Z}"
  MINIO_CLIENT_IMAGE="$REPLY"
  valid_image_ref "$MINIO_CLIENT_IMAGE" || die "Référence d'image minio-client invalide."

  GEN_PG="$(rand_password | tr -d '\n')"
  prompt_secret "Mot de passe PostgreSQL (lettres, chiffres, . _ - ~)" "$GEN_PG"
  POSTGRES_PASSWORD="$REPLY"
  [[ ${#POSTGRES_PASSWORD} -ge 12 ]] || die "Mot de passe PostgreSQL trop court (≥ 12)."
  [[ "$POSTGRES_PASSWORD" =~ ^[A-Za-z0-9._~-]+$ ]] || die "Mot de passe PostgreSQL : utilisez uniquement lettres, chiffres, point, tiret, underscore ou tilde (URL PostgreSQL)."

  prompt "Utilisateur MinIO (root)" "finflow_minio_admin"
  MINIO_ROOT_USER="$REPLY"
  [[ "$MINIO_ROOT_USER" =~ ^[A-Za-z0-9_-]{3,20}$ ]] || die "Utilisateur MinIO : 3 à 20 caractères alphanumériques, underscore ou tiret."
  GEN_MINIO="$(rand_password | tr -d '\n')"
  prompt_secret "Mot de passe MinIO (lettres, chiffres, . _ - ~)" "$GEN_MINIO"
  MINIO_ROOT_PASSWORD="$REPLY"
  [[ ${#MINIO_ROOT_PASSWORD} -ge 12 ]] || die "Mot de passe MinIO trop court (≥ 12)."
  [[ "$MINIO_ROOT_PASSWORD" =~ ^[A-Za-z0-9._~-]+$ ]] || die "Mot de passe MinIO : utilisez uniquement lettres, chiffres, point, tiret, underscore ou tilde."

  GEN_DJANGO="$(rand_secret)"
  prompt_secret "DJANGO_SECRET_KEY" "$GEN_DJANGO"
  DJANGO_SECRET_KEY="$REPLY"
  [[ ${#DJANGO_SECRET_KEY} -ge 40 ]] || die "DJANGO_SECRET_KEY doit contenir au moins 40 caractères."
  case "${DJANGO_SECRET_KEY,,}" in
    *change-me*|*insecure*|secret|changeme) die "DJANGO_SECRET_KEY est une valeur interdite en production." ;;
  esac

  GEN_FERNET="$(rand_fernet_key)"
  prompt_secret "FIELD_ENCRYPTION_KEY (chiffrement mots de passe SMTP filiale)" "$GEN_FERNET"
  FIELD_ENCRYPTION_KEY="$REPLY"
  validate_fernet_key "$FIELD_ENCRYPTION_KEY" || die "FIELD_ENCRYPTION_KEY doit être une clé Fernet valide (32 octets encodés en base64 URL-safe)."

  echo
  SMTP_GLOBAL_CONFIGURED=0
  if ask_yes_no "Configurer un SMTP global maintenant ? (sinon UI filiale Admin → Alertes)" "y"; then
    EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend"
    prompt "SMTP host" "smtp.gmail.com"
    EMAIL_HOST="$REPLY"
    prompt "SMTP port" "587"
    EMAIL_PORT="$REPLY"
    EMAIL_USE_TLS="True"
    EMAIL_USE_SSL="False"
    prompt "SMTP user" ""
    EMAIL_HOST_USER="$REPLY"
    prompt_secret "SMTP password / app password" ""
    EMAIL_HOST_PASSWORD="$REPLY"
    prompt "DEFAULT_FROM_EMAIL" "FIN_FLOW <noreply@${APP_IP}>"
    DEFAULT_FROM_EMAIL="$REPLY"
    [[ -n "$EMAIL_HOST" ]] || die "SMTP host obligatoire."
    [[ -n "$EMAIL_HOST_USER" ]] || die "SMTP user obligatoire."
    [[ -n "$EMAIL_HOST_PASSWORD" ]] || die "SMTP password obligatoire."
    SMTP_GLOBAL_CONFIGURED=1
  else
    # Toujours le backend SMTP en prod : sans credentials = repli UI filiale
    EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST=""
    EMAIL_PORT="587"
    EMAIL_USE_TLS="True"
    EMAIL_USE_SSL="False"
    EMAIL_HOST_USER=""
    EMAIL_HOST_PASSWORD=""
    DEFAULT_FROM_EMAIL="FIN_FLOW <noreply@${APP_IP}>"
    warn "SMTP global vide — configurez chaque filiale dans Administration → Alertes e-mail."
  fi

  echo
  ENABLE_TLS=0
  TLS_MODE=""
  if is_private_ip "$APP_IP"; then
    if ask_yes_no "Activer HTTPS (certificat auto-signé, avertissement navigateur, sans HSTS) ?" "y"; then
      ENABLE_TLS=1
      TLS_MODE="selfsigned"
    fi
  fi

  echo
  SETUP_UFW=1

  local url_scheme="http"
  local tls_label="HTTP (sans TLS)"
  [[ "$ENABLE_TLS" -eq 1 ]] && url_scheme="https"
  [[ "$TLS_MODE" == "selfsigned" ]] && tls_label="HTTPS auto-signé (HSTS off)"

  echo
  echo "---------- Récapitulatif ----------"
  echo "  Mode         : IP / ${tls_label}"
  echo "  Install dir  : $INSTALL_DIR"
  echo "  Repo/branch  : $REPO_URL @ $GIT_BRANCH"
  echo "  IP d'accès   : $APP_IP"
  echo "  LAN autorisé : $LAN_CIDR"
  echo "  URL app      : ${url_scheme}://${APP_IP}/"
  echo "  MinIO        : ${url_scheme}://${APP_IP}:9000/"
  echo "  DB user      : finflow"
  echo "  MinIO user   : $MINIO_ROOT_USER"
  echo "  SMTP global  : $([[ $SMTP_GLOBAL_CONFIGURED -eq 1 ]] && echo "oui ($EMAIL_HOST)" || echo "non — UI filiale")"
  echo "  E-mail pile  : SMTP backend + SSL verify + Fernet + worker Celery"
  echo "  UFW          : $([[ $SETUP_UFW -eq 1 ]] && echo oui || echo non)"
  echo "----------------------------------"
  ask_yes_no "Lancer le déploiement ?" "y" || die "Annulé."
}

main() {
  need_root
  detect_ubuntu

  if [[ "${1:-}" == "--resume" ]]; then
    shift
    resume_install "${1:-$INSTALL_DIR_DEFAULT}"
    return
  fi

  finflow_require_tty "sudo bash deploy/ubuntu-install-ip.sh"

  echo
  echo "FIN_FLOW — installation interactive par IP (HTTP ou HTTPS sans domaine)"
  echo "Répondez aux questions dans ce terminal. Entrée conserve la valeur entre crochets."
  echo "Variante domaines + TLS : deploy/ubuntu-install.sh"
  echo "Guide : documentation/13-guide-deploiement-ubuntu.md"
  echo

  collect_inputs
  [[ ! -e "$INSTALL_DIR/.env" ]] || die "Une installation existe déjà dans $INSTALL_DIR. Utilisez deploy/ubuntu-update.sh pour la mettre à jour."
  install_base_packages
  install_docker
  systemctl enable --now fail2ban || true

  prepare_install_dir "$INSTALL_DIR" "$REPO_URL" "$GIT_BRANCH"
  write_env_file "$INSTALL_DIR"
  write_install_state "$INSTALL_DIR"
  write_helpers "$INSTALL_DIR"
  configure_ufw
  write_nginx_ip "$APP_IP"
  start_stack "$INSTALL_DIR"
  post_deploy_commands "$INSTALL_DIR"

  if [[ "${ENABLE_TLS:-0}" -eq 1 ]]; then
    local tls_args=(--self-signed)
    log "Activation HTTPS (${TLS_MODE})…"
    bash "$INSTALL_DIR/deploy/tls-ip/enable-ip-tls.sh" "$INSTALL_DIR" "${tls_args[@]}"
  fi

  rm -f "$INSTALL_DIR/.finflow-install-state"
  print_summary
}

main "$@"
