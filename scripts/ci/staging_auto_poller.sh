#!/usr/bin/env bash
# ==============================================================================
# PBAS Intranet Staging Auto-Poller (Zero-Runner Fallback)
# ==============================================================================
# Optional lightweight alternative to a GitHub Self-Hosted Runner.
# Designed for campus VMs with NO public IP (outbound HTTPS only):
#   - Polls `origin/staging` commit SHA for all 4 repos via `git ls-remote`.
#   - Whenever a new commit lands on `staging`, invokes `deploy_test.sh <service>`.
#   - Production containers (`main`) are NEVER touched.
#
# Run via a 2-minute systemd timer (see Docs/CICD_TESTING_PIPELINE_GUIDE.md).
# ==============================================================================
set -euo pipefail

BASE_DIR="${PBAS_BASE_DIR:-/home/dypiu}"
CI_DIR="${PBAS_CI_DIR:-/home/dypiu/pbas_ci}"
STATE_DIR="$CI_DIR/state"
LOG_DIR="$CI_DIR/logs"
DEPLOY_SCRIPT="$CI_DIR/deploy_test.sh"

mkdir -p "$STATE_DIR" "$LOG_DIR"

# Prevent overlapping poller runs
exec 8>"/tmp/pbas-staging-poller.lock"
flock -n 8 || exit 0

check_and_deploy() {
  local service="$1"
  local repo_dir="$2"
  local state_file="$STATE_DIR/${service}.sha"

  [[ -d "$repo_dir/.git" ]] || return 0

  local remote_sha
  remote_sha="$(git -C "$repo_dir" ls-remote --heads origin staging 2>/dev/null | awk '{print $1}' | head -n 1 || true)"
  [[ -n "$remote_sha" ]] || return 0

  local last_sha=""
  [[ -f "$state_file" ]] && last_sha="$(cat "$state_file" 2>/dev/null || true)"

  if [[ "$remote_sha" != "$last_sha" ]]; then
    echo "[$(date -Is)] Detected new staging commit for $service: ${last_sha:-none} -> $remote_sha"
    if "$DEPLOY_SCRIPT" "$service" >> "$LOG_DIR/${service}.log" 2>&1; then
      echo "$remote_sha" > "$state_file"
      echo "[$(date -Is)] Deployed $service @ $remote_sha successfully."
    else
      echo "[$(date -Is)] ERROR: Deploy failed for $service @ $remote_sha (see $LOG_DIR/${service}.log)" >&2
    fi
  fi
}

check_and_deploy "backend"   "$BASE_DIR/Faculty_appraisal"
check_and_deploy "frontend"  "$BASE_DIR/Appraisal-form-2.0"
check_and_deploy "admin"     "$BASE_DIR/pbas_admin"
check_and_deploy "analytics" "$BASE_DIR/Faculty_appraisal_Analytics"
