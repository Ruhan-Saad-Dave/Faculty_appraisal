#!/usr/bin/env bash
# ==============================================================================
# PBAS Testing-Server Automated Backup Script (Production-Isolated)
# ==============================================================================
# Backs up ONLY the Testing PostgreSQL database and `uploads_test/` into:
#   /home/dypiu/backups/test_automated/
#     ├── db/<db_name>_YYYY-MM-DD_HHMMSS.sql.gz
#     ├── uploads/uploads_test_YYYY-MM-DD_HHMMSS.tar.gz
#     └── manifests/YYYY-MM-DD_HHMMSS.sha256
#
# Safety invariants:
#   1. Reads DB connection from Faculty_appraisal/.env.test (no hardcoded secrets).
#   2. HARD GUARD: Refuses to run if DB name is `faculty_appraisal` (production)
#      or does not contain `test`, `staging`, or `demo`.
#   3. Aborts cleanly if disk usage >= 85% so Postgres/Docker never run out of disk.
#   4. Verifies gzip + tar archive integrity and generates SHA-256 checksums.
#   5. Prunes backups older than RETENTION_DAYS (default: 7 days).
# ==============================================================================
set -euo pipefail

BASE_DIR="${PBAS_BASE_DIR:-/home/dypiu}"
ENV_FILE="${PBAS_TEST_ENV_FILE:-$BASE_DIR/Faculty_appraisal/.env.test}"
UPLOADS_DIR="${PBAS_TEST_UPLOADS_DIR:-$BASE_DIR/Faculty_appraisal/uploads_test}"
BACKUP_ROOT="${PBAS_TEST_BACKUP_DIR:-$BASE_DIR/backups/test_automated}"
RETENTION_DAYS="${PBAS_TEST_RETENTION_DAYS:-7}"
MAX_DISK_PCT="${PBAS_MAX_DISK_PCT:-85}"

STAMP="$(date +%Y-%m-%d_%H%M%S)"
DB_DIR="$BACKUP_ROOT/db"
UP_DIR="$BACKUP_ROOT/uploads"
MANIFEST_DIR="$BACKUP_ROOT/manifests"

mkdir -p "$DB_DIR" "$UP_DIR" "$MANIFEST_DIR"

# Prevent overlapping backup runs
exec 7>"/tmp/pbas-test-backup.lock"
flock -n 7 || { echo "[$(date -Is)] Backup already running; exiting."; exit 0; }

# 1. Disk-space safety guard
DISK_PCT="$(df -P "$BACKUP_ROOT" | awk 'NR==2 {gsub("%","",$5); print $5}')"
if [[ -n "$DISK_PCT" && "$DISK_PCT" -ge "$MAX_DISK_PCT" ]]; then
  echo "[$(date -Is)] ABORTED: Disk usage is ${DISK_PCT}% (>= ${MAX_DISK_PCT}%). Free disk space before backing up." >&2
  exit 1
fi

# 2. Parse DATABASE_URL safely from .env.test (without echoing credentials)
if [[ ! -f "$ENV_FILE" ]]; then
  echo "[$(date -Is)] ERROR: Testing env file not found: $ENV_FILE" >&2
  exit 1
fi

read -r DB_HOST DB_PORT DB_USER DB_NAME DB_PASS < <(
  python3 - "$ENV_FILE" << 'PY'
import sys
from urllib.parse import urlparse, unquote

env_path = sys.argv[1]
db_url = ""
with open(env_path, "r", encoding="utf-8") as f:
    for line in f:
        s = line.strip()
        if s.startswith("DATABASE_URL="):
            db_url = s.split("=", 1)[1].strip().strip('"').strip("'")

if not db_url:
    sys.exit(2)

norm = db_url.replace("postgresql+asyncpg://", "postgresql://").replace("postgresql+psycopg2://", "postgresql://")
u = urlparse(norm)
host = u.hostname or "127.0.0.1"
if host == "host.docker.internal":
    host = "127.0.0.1"
port = str(u.port or 5432)
user = unquote(u.username or "postgres")
dbname = (u.path or "").lstrip("/")
password = unquote(u.password or "")
print(host, port, user, dbname, password)
PY
)

if [[ -z "${DB_NAME:-}" ]]; then
  echo "[$(date -Is)] ERROR: Could not parse DATABASE_URL from $ENV_FILE" >&2
  exit 1
fi

# 3. Hard testing-only database guard (never touch production DB!)
DB_NAME_LOW="$(echo "$DB_NAME" | tr '[:upper:]' '[:lower:]')"
if [[ "$DB_NAME_LOW" == "faculty_appraisal" ]] || [[ ! "$DB_NAME_LOW" =~ (test|staging|demo) ]]; then
  echo "[$(date -Is)] ABORTED: Refusing to run testing backup against non-test DB '$DB_NAME'." >&2
  exit 3
fi

echo "[$(date -Is)] Starting PBAS TESTING backup (db=$DB_NAME, disk=${DISK_PCT}%)"

# 4. Transactionally consistent PostgreSQL dump + gzip integrity check
DB_OUT="$DB_DIR/${DB_NAME}_${STAMP}.sql.gz"
PGPASSWORD="$DB_PASS" pg_dump \
  -h "$DB_HOST" \
  -p "$DB_PORT" \
  -U "$DB_USER" \
  -d "$DB_NAME" \
  --no-owner \
  --no-privileges \
  -F p | gzip -9 > "$DB_OUT"
unset DB_PASS

gzip -t "$DB_OUT"
if [[ ! -s "$DB_OUT" ]]; then
  echo "[$(date -Is)] ERROR: Generated DB backup is empty: $DB_OUT" >&2
  rm -f "$DB_OUT"
  exit 1
fi
chmod 600 "$DB_OUT"
echo "[$(date -Is)] DB backup verified: $DB_OUT ($(du -h "$DB_OUT" | awk '{print $1}'))"

# 5. Archive uploads_test (if present) + tar integrity check
UP_OUT="$UP_DIR/uploads_test_${STAMP}.tar.gz"
if [[ -d "$UPLOADS_DIR" ]]; then
  tar -czf "$UP_OUT" -C "$UPLOADS_DIR" .
  tar -tzf "$UP_OUT" >/dev/null
  chmod 600 "$UP_OUT"
  echo "[$(date -Is)] Uploads backup verified: $UP_OUT ($(du -h "$UP_OUT" | awk '{print $1}'))"
else
  echo "[$(date -Is)] Note: $UPLOADS_DIR does not exist yet; skipping uploads archive."
  UP_OUT=""
fi

# 6. Write SHA-256 manifest for off-site server-admin sync verification
MANIFEST_FILE="$MANIFEST_DIR/${STAMP}.sha256"
if [[ -n "$UP_OUT" ]]; then
  sha256sum "$DB_OUT" "$UP_OUT" > "$MANIFEST_FILE"
else
  sha256sum "$DB_OUT" > "$MANIFEST_FILE"
fi
chmod 600 "$MANIFEST_FILE"

# 7. Retention pruning (keep last RETENTION_DAYS days)
find "$DB_DIR" -type f -name "*.sql.gz" -mtime +"$RETENTION_DAYS" -delete
find "$UP_DIR" -type f -name "*.tar.gz" -mtime +"$RETENTION_DAYS" -delete
find "$MANIFEST_DIR" -type f -name "*.sha256" -mtime +"$RETENTION_DAYS" -delete

echo "[$(date -Is)] PBAS TESTING backup complete (retention=${RETENTION_DAYS}d)."
