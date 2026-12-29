#!/usr/bin/env bash
# Épreuve isolée : dump → verify → restore drill, sans toucher une instance FinFlow.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "${SCRIPT_DIR}/lib.sh"
export MSYS_NO_PATHCONV=1

command -v docker >/dev/null || die "docker est requis"

INSTANCE_DIR="$(finflow_dir)"
POSTGRES_IMAGE="${POSTGRES_IMAGE:-$(load_dotenv_value "$INSTANCE_DIR/.env" POSTGRES_IMAGE)}"
POSTGRES_IMAGE="${POSTGRES_IMAGE:-postgres:16-alpine}"
MINIO_IMAGE="${MINIO_IMAGE:-$(load_dotenv_value "$INSTANCE_DIR/.env" MINIO_IMAGE)}"
MINIO_IMAGE="${MINIO_IMAGE:-pgsty/silo:RELEASE.2026-10-26T00-00-00Z}"
MINIO_CLIENT_IMAGE="${MINIO_CLIENT_IMAGE:-$(load_dotenv_value "$INSTANCE_DIR/.env" MINIO_CLIENT_IMAGE)}"
MINIO_CLIENT_IMAGE="${MINIO_CLIENT_IMAGE:-pgsty/silo:RELEASE.2026-10-26T00-00-00Z}"
export POSTGRES_IMAGE MINIO_IMAGE MINIO_CLIENT_IMAGE

if [[ -n "${LOCALAPPDATA:-}" ]]; then
  _tmp="$(cygpath -u "$LOCALAPPDATA" 2>/dev/null || echo "$LOCALAPPDATA")/Temp"
elif [[ -d /c/Windows/Temp ]]; then
  _tmp="/c/Windows/Temp"
else
  _tmp="${TMPDIR:-/tmp}"
fi
mkdir -p "$_tmp"
TEST_ROOT="$(mktemp -d "${_tmp}/finflow-backup-selftest.XXXXXX")"
WORKDIR="$TEST_ROOT/instance"
mkdir -p "$WORKDIR"
cleanup() {
  if [[ -n "${WORKDIR:-}" ]]; then
    local host
    host="$(host_path "$WORKDIR" 2>/dev/null || echo "$WORKDIR")"
    docker compose --project-directory "$host" down -v >/dev/null 2>&1 || true
    case "$TEST_ROOT" in "${_tmp}"/finflow-backup-selftest.*) rm -rf -- "$TEST_ROOT" ;; esac
  fi
}
trap cleanup EXIT

log "Atelier selftest : ${WORKDIR}"

cat > "${WORKDIR}/docker-compose.yml" <<'YAML'
name: ffbackupselftest
services:
  db:
    image: ${POSTGRES_IMAGE}
    environment:
      POSTGRES_USER: finflow
      POSTGRES_PASSWORD: selftest
      POSTGRES_DB: finflow
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U finflow"]
      interval: 2s
      timeout: 3s
      retries: 30
  minio:
    image: ${MINIO_IMAGE}
    user: "0:0"
    command: server /data --console-address ":9001"
    environment:
      MINIO_ROOT_USER: minioadmin
      MINIO_ROOT_PASSWORD: minioadmin
YAML

cat > "${WORKDIR}/.env" <<ENV
POSTGRES_USER=finflow
POSTGRES_DB=finflow
MINIO_ROOT_USER=minioadmin
MINIO_ROOT_PASSWORD=minioadmin
POSTGRES_IMAGE=${POSTGRES_IMAGE}
MINIO_IMAGE=${MINIO_IMAGE}
MINIO_CLIENT_IMAGE=${MINIO_CLIENT_IMAGE}
AWS_STORAGE_BUCKET_NAME=finflow-documents
FINFLOW_NAS_S3_ENDPOINT_URL=http://minio:9000
FINFLOW_NAS_S3_BUCKET_NAME=finflow-documents-nas
FINFLOW_NAS_S3_ACCESS_KEY_ID=minioadmin
FINFLOW_NAS_S3_SECRET_ACCESS_KEY=minioadmin
FIELD_ENCRYPTION_KEY=selftest-fernet-key-not-for-prod
DJANGO_SECRET_KEY=selftest-django-secret
ENV

WORKDIR_HOST="$(host_path "$WORKDIR")"
docker compose --project-directory "$WORKDIR_HOST" -f "$WORKDIR_HOST/docker-compose.yml" up -d
for _ in $(seq 1 40); do
  if docker compose --project-directory "$WORKDIR_HOST" exec -T db pg_isready -h 127.0.0.1 -U finflow -d finflow >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

docker compose --project-directory "$WORKDIR_HOST" exec -T db \
  psql -U finflow -d finflow -v ON_ERROR_STOP=1 \
  -c "CREATE TABLE restore_marker (id int PRIMARY KEY, label text);" \
  -c "INSERT INTO restore_marker VALUES (7, 'finflow-backup-selftest');"

NETWORK="$(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' \
  "$(docker compose --project-directory "$WORKDIR_HOST" ps -q minio)")"
docker run --rm --network "$NETWORK" \
  -e MC_HOST_src="http://minioadmin:minioadmin@minio:9000" \
  --entrypoint mcli "$MINIO_CLIENT_IMAGE" mb -p src/finflow-documents src/finflow-documents-nas
printf 'ged-selftest' > "${WORKDIR}/selftest.txt"
printf 'contrat-selftest' > "${WORKDIR}/contract.txt"
docker compose --project-directory "$WORKDIR_HOST" exec -T db psql -U finflow -d finflow -v ON_ERROR_STOP=1 <<'SQL'
CREATE TABLE django_content_type (id int, app_label text, model text);
CREATE TABLE credits_creditapplication (id int, tenant_id int);
CREATE TABLE documents_document (content_type_id int, object_id int, tenant_id int, file text, sha256 text, is_deleted boolean);
CREATE TABLE contracts_generatedcontract (application_id int, tenant_id int, file text, signed_file text);
INSERT INTO django_content_type VALUES (1,'credits','creditapplication');
INSERT INTO credits_creditapplication VALUES (22,1);
INSERT INTO documents_document VALUES (1,22,1,'selftest.txt',encode(sha256('ged-selftest'::bytea),'hex'),false);
INSERT INTO contracts_generatedcontract VALUES (22,1,'contract.txt','~nas/selftest.txt');
SQL
docker run --rm --network "$NETWORK" -e MC_HOST_src="http://minioadmin:minioadmin@minio:9000" \
  -v "$(host_path "${WORKDIR}/contract.txt"):/data/contract.txt:ro" --entrypoint mcli "$MINIO_CLIENT_IMAGE" \
  cp /data/contract.txt src/finflow-documents/contract.txt
docker run --rm --network "$NETWORK" -e MC_HOST_src="http://minioadmin:minioadmin@minio:9000" \
  -v "$(host_path "${WORKDIR}/contract.txt"):/data/contract.txt:ro" --entrypoint mcli "$MINIO_CLIENT_IMAGE" \
  cp /data/contract.txt src/finflow-documents-nas/selftest.txt
docker run --rm --network "$NETWORK" \
  -e MC_HOST_src="http://minioadmin:minioadmin@minio:9000" \
  --user 0:0 \
  -v "$(host_path "${WORKDIR}/selftest.txt"):/data/selftest.txt:ro" \
  --entrypoint mcli "$MINIO_CLIENT_IMAGE" cp /data/selftest.txt src/finflow-documents/selftest.txt

export FINFLOW_DIR="$WORKDIR"
export COMPOSE_FILES="-f docker-compose.yml"
export BACKUP_ROOT="${TEST_ROOT}/backups"
export BACKUP_PASSPHRASE="selftest-passphrase"
export SKIP_APP_PAUSE=1
export FINFLOW_DRILL_MIN_TABLES=1

cp "$WORKDIR/.env" "$WORKDIR/.env.full"
sed -i '/^FINFLOW_NAS_S3_ENDPOINT_URL=/d' "$WORKDIR/.env"
if bash "${SCRIPT_DIR}/backup.sh" > "$TEST_ROOT/missing-nas.log" 2>&1; then
  die "Une sauvegarde complète a réussi malgré une référence NAS inaccessible."
fi
grep -q 'configuration NAS' "$TEST_ROOT/missing-nas.log" || die "Motif inattendu du refus de sauvegarde."
mv "$WORKDIR/.env.full" "$WORKDIR/.env"
ok "Sauvegarde complète refusée pour une ancienne pièce NAS sans destination configurée"

SNAP="$(bash "${SCRIPT_DIR}/backup.sh" | tail -n 1)"
[[ -f "$SNAP" ]] || die "backup.sh n'a pas renvoyé une archive chiffrée"
bash "${SCRIPT_DIR}/verify.sh" "$SNAP"

bash "${SCRIPT_DIR}/restore.sh" --target drill --snapshot "$SNAP" --keep
# restore.sh --keep laisse finflow-drill-db : on y lit le marqueur
MARKER="$(docker exec -e PGPASSWORD=drill finflow-drill-db \
  psql -U finflow -d finflow -tAc "SELECT label FROM restore_marker WHERE id=7")"
docker rm -fv finflow-drill-db finflow-drill-minio >/dev/null 2>&1 || true
docker network rm finflow-backup-drill >/dev/null 2>&1 || true

[[ "${MARKER// /}" == "finflow-backup-selftest" ]] || die "Marqueur restauré incorrect : [${MARKER}]"
ok "Selftest : dump → verify → restore drill, marqueur et GED OK"
