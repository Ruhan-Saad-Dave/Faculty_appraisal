#!/usr/bin/env bash
# ==============================================================================
# PBAS Testing-Server-Only Deployment Script (Production-Isolated)
# ==============================================================================
# Allowed arguments: backend | frontend | admin | analytics
#
# Safety invariants (HARDCODED — cannot be bypassed via arguments):
#   1. Only pulls and resets the `staging` branch (never `main`).
#   2. Only operates on `*_test` containers and `.env.test` files.
#   3. Refuses to bind to any production port (8000, 3000, 3007, 8004).
#   4. Uses per-service `flock` lock to prevent overlapping concurrent builds.
#   5. Builds new image BEFORE touching the running test container, tags the
#      previous image as `:prev-test`, and auto-rolls back if health check fails.
# ==============================================================================
set -euo pipefail

SERVICE="${1:-}"
BRANCH="staging"
BASE_DIR="${PBAS_BASE_DIR:-/home/dypiu}"
LOG_DIR="${PBAS_CI_LOG_DIR:-/home/dypiu/pbas_ci/logs}"
LOCK_DIR="/tmp"

mkdir -p "$LOG_DIR"

# Support either direct docker access (user in docker group) or passwordless sudo
if docker info >/dev/null 2>&1; then
  DOCKER="docker"
elif sudo -n docker info >/dev/null 2>&1; then
  DOCKER="sudo -n docker"
else
  echo "ERROR: Cannot run docker non-interactively. Add user to 'docker' group or configure sudoers." >&2
  exit 1
fi

case "$SERVICE" in
  backend)
    REPO_DIR="$BASE_DIR/Faculty_appraisal"
    CONTAINER_NAME="faculty_appraisal_backend_test"
    IMAGE_NAME="faculty_appraisal_backend:test"
    PREV_IMAGE="faculty_appraisal_backend:prev-test"
    HOST_PORT="8002"
    CONTAINER_PORT="8080"
    ENV_FILE="$REPO_DIR/.env.test"
    HEALTH_URL="http://127.0.0.1:8002/"
    ;;
  frontend)
    REPO_DIR="$BASE_DIR/Appraisal-form-2.0"
    CONTAINER_NAME="faculty_appraisal_frontend_test"
    IMAGE_NAME="faculty_appraisal_frontend:test"
    PREV_IMAGE="faculty_appraisal_frontend:prev-test"
    HOST_PORT="3002"
    CONTAINER_PORT="8080"
    ENV_FILE="$REPO_DIR/.env.test"
    HEALTH_URL="http://127.0.0.1:3002/"
    ;;
  admin)
    REPO_DIR="$BASE_DIR/pbas_admin"
    CONTAINER_NAME="pbas_admin_test"
    IMAGE_NAME="pbas_admin:test"
    PREV_IMAGE="pbas_admin:prev-test"
    HOST_PORT="3006"
    CONTAINER_PORT="8080"
    ENV_FILE="$REPO_DIR/.env.test"
    HEALTH_URL="http://127.0.0.1:3006/panel/"
    ;;
  analytics)
    REPO_DIR="$BASE_DIR/Faculty_appraisal_Analytics"
    CONTAINER_NAME="faculty_appraisal_analytics_test"
    IMAGE_NAME="faculty_appraisal_analytics:test"
    PREV_IMAGE="faculty_appraisal_analytics:prev-test"
    HOST_PORT="8082"
    CONTAINER_PORT="8080"
    ENV_FILE="$REPO_DIR/.env.test"
    HEALTH_URL="http://127.0.0.1:8082/api/v1/analytics/research/health"
    ;;
  *)
    echo "Usage: $0 {backend|frontend|admin|analytics}" >&2
    exit 2
    ;;
esac

# Hard production isolation assertions
if [[ "$CONTAINER_NAME" != *_test ]]; then
  echo "ABORTED: Refusing to operate on non-test container '$CONTAINER_NAME'." >&2
  exit 3
fi
if [[ "$HOST_PORT" =~ ^(8000|3000|3007|8004)$ ]]; then
  echo "ABORTED: Refusing to bind to production port '$HOST_PORT'." >&2
  exit 3
fi
if [[ ! -d "$REPO_DIR/.git" ]]; then
  echo "ERROR: Repository directory not found: $REPO_DIR" >&2
  exit 1
fi

LOCK_FILE="$LOCK_DIR/pbas-deploy-${SERVICE}.lock"
exec 9>"$LOCK_FILE"
if ! flock -w 300 9; then
  echo "ERROR: Timed out waiting for deploy lock $LOCK_FILE" >&2
  exit 1
fi

echo "============================================================"
echo "[$(date -Is)] Deploying PBAS TESTING '$SERVICE' ($CONTAINER_NAME :$HOST_PORT)"
echo "============================================================"

cd "$REPO_DIR"
git fetch origin "$BRANCH"
git checkout -B "$BRANCH" "origin/$BRANCH"
COMMIT_SHA="$(git rev-parse --short HEAD)"
echo "Checked out $BRANCH @ $COMMIT_SHA"

# Helper to read an optional key from .env.test without executing arbitrary shell
read_env_val() {
  local file="$1" key="$2"
  [[ -f "$file" ]] || return 0
  grep -E "^${key}=" "$file" | tail -n 1 | cut -d '=' -f2- | sed -e 's/^["'\'']//' -e 's/["'\'']$//' -e 's/\r$//' || true
}

# Preserve previous working test image for instant rollback
if $DOCKER image inspect "$IMAGE_NAME" >/dev/null 2>&1; then
  $DOCKER tag "$IMAGE_NAME" "$PREV_IMAGE"
fi

# 1. Build new image BEFORE stopping existing container
BUILD_ARGS=()
if [[ "$SERVICE" == "frontend" ]]; then
  VITE_API="$(read_env_val "$ENV_FILE" "VITE_API_BASE_URL")"
  if [[ -z "$VITE_API" ]]; then
    VITE_API="http://10.100.0.23:8002/api/v1"
  fi
  echo "Building frontend with VITE_API_BASE_URL=$VITE_API"
  BUILD_ARGS+=(--build-arg "VITE_API_BASE_URL=$VITE_API")
elif [[ "$SERVICE" == "analytics" ]]; then
  VITE_API="$(read_env_val "$ENV_FILE" "VITE_API_BASE_URL")"
  if [[ -n "$VITE_API" ]]; then
    echo "Building analytics with VITE_API_BASE_URL=$VITE_API"
    BUILD_ARGS+=(--build-arg "VITE_API_BASE_URL=$VITE_API")
  fi
fi

$DOCKER build "${BUILD_ARGS[@]}" -t "$IMAGE_NAME" .

start_container() {
  local img="$1"
  $DOCKER rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true

  case "$SERVICE" in
    backend)
      mkdir -p "$REPO_DIR/uploads_test"
      $DOCKER run -d \
        --restart unless-stopped \
        --name "$CONTAINER_NAME" \
        --add-host=host.docker.internal:host-gateway \
        -v "$REPO_DIR/uploads_test:/app/uploads_test" \
        --env-file "$ENV_FILE" \
        -p "${HOST_PORT}:${CONTAINER_PORT}" \
        "$img"
      ;;
    frontend)
      $DOCKER run -d \
        --restart unless-stopped \
        --name "$CONTAINER_NAME" \
        -p "${HOST_PORT}:${CONTAINER_PORT}" \
        "$img"
      ;;
    admin)
      $DOCKER run -d \
        --restart unless-stopped \
        --name "$CONTAINER_NAME" \
        --env-file "$ENV_FILE" \
        -p "${HOST_PORT}:${CONTAINER_PORT}" \
        "$img"
      ;;
    analytics)
      $DOCKER run -d \
        --restart unless-stopped \
        --name "$CONTAINER_NAME" \
        --add-host=host.docker.internal:host-gateway \
        --env-file "$ENV_FILE" \
        -p "${HOST_PORT}:${CONTAINER_PORT}" \
        "$img"
      ;;
  esac
}

# 2. Swap container & run health check (up to 25 seconds)
start_container "$IMAGE_NAME"

HEALTHY=0
for i in $(seq 1 25); do
  if curl -fsS --max-time 3 "$HEALTH_URL" >/dev/null 2>&1; then
    HEALTHY=1
    break
  fi
  sleep 1
done

if [[ "$HEALTHY" -ne 1 ]]; then
  echo "ERROR: Health check FAILED for $CONTAINER_NAME at $HEALTH_URL!" >&2
  echo "--- Last 60 lines of $CONTAINER_NAME logs ---" >&2
  $DOCKER logs --tail 60 "$CONTAINER_NAME" >&2 || true

  if $DOCKER image inspect "$PREV_IMAGE" >/dev/null 2>&1; then
    echo "ROLLING BACK $CONTAINER_NAME to previous working image ($PREV_IMAGE)..." >&2
    start_container "$PREV_IMAGE"
  fi
  exit 1
fi

echo "SUCCESS: $CONTAINER_NAME ($COMMIT_SHA) is healthy at $HEALTH_URL"

# 3. Safe background disk hygiene (remove dangling build layers older than 7 days)
$DOCKER image prune -f --filter "until=168h" >/dev/null 2>&1 || true
