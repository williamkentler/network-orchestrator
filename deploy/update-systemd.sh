#!/usr/bin/env bash
# Health-checked auto-rollback updater for native systemd deployments on Raspberry Pi.
set -euo pipefail

INSTALL_DIR="${INSTALL_DIR:-/opt/netorch}"
APP_REPO_DIR="${APP_REPO_DIR:-${INSTALL_DIR}/app}"
ENV_FILE="${ENV_FILE:-${INSTALL_DIR}/site.env}"
VENV_DIR="${VENV_DIR:-${INSTALL_DIR}/venv}"

# Safely read specific keys from site.env without `source`ing unquoted values with spaces
read_env_key() {
  local key="$1"
  [[ -f "$ENV_FILE" ]] || return 0
  grep -E "^${key}=" "$ENV_FILE" | tail -n1 | cut -d'=' -f2- | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}

SITE_REPO_DIR="${SITE_REPO_DIR:-$(read_env_key SITE_REPO_DIR)}"
NETORCH_PORT_VAL="${NETORCH_PORT:-$(read_env_key NETORCH_PORT)}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:${NETORCH_PORT_VAL:-8080}/healthz}"
HEALTH_TIMEOUT_SECONDS="${HEALTH_TIMEOUT_SECONDS:-30}"

git -C "$APP_REPO_DIR" config core.fileMode false
PREV_SHA="$(git -C "$APP_REPO_DIR" rev-parse HEAD)"
echo "[netorch-update] Current app commit: ${PREV_SHA:0:8}"

if [[ -n "$SITE_REPO_DIR" && -d "$SITE_REPO_DIR/.git" ]]; then
  echo "[netorch-update] Updating SITE_DIR repo (${SITE_REPO_DIR})..."
  git -C "$SITE_REPO_DIR" pull --ff-only || echo "[netorch-update] Warning: SITE_DIR pull skipped/failed"
fi

echo "[netorch-update] Pulling latest network-orchestrator..."
git -C "$APP_REPO_DIR" pull --ff-only

NEW_SHA="$(git -C "$APP_REPO_DIR" rev-parse HEAD)"
if git -C "$APP_REPO_DIR" diff --name-only "$PREV_SHA" "$NEW_SHA" | grep -q '^pyproject\.toml$'; then
  echo "[netorch-update] pyproject.toml changed — refreshing dependencies..."
  "${VENV_DIR}/bin/pip" install -e "${APP_REPO_DIR}[mcp]"
fi

echo "[netorch-update] Restarting netorch.service..."
sudo systemctl restart netorch.service

echo "[netorch-update] Waiting up to ${HEALTH_TIMEOUT_SECONDS}s for ${HEALTH_URL}..."
HEALTHY=0
for _ in $(seq 1 "$HEALTH_TIMEOUT_SECONDS"); do
  if curl -fsS --max-time 2 "$HEALTH_URL" >/dev/null 2>&1; then
    HEALTHY=1
    break
  fi
  sleep 1
done

if [[ "$HEALTHY" -eq 1 ]]; then
  echo "[netorch-update] SUCCESS (${NEW_SHA:0:8}):"
  curl -fsS "$HEALTH_URL" && echo ""
  exit 0
fi

echo "[netorch-update] ERROR: Health check failed after ${HEALTH_TIMEOUT_SECONDS}s!"
echo "[netorch-update] --- Last 50 systemd journal lines ---"
sudo journalctl -u netorch.service -n 50 --no-pager || true
echo "[netorch-update] -------------------------------------"
echo "[netorch-update] Rolling back to ${PREV_SHA:0:8}..."
git -C "$APP_REPO_DIR" reset --hard "$PREV_SHA"
sudo systemctl restart netorch.service
echo "[netorch-update] Rollback complete. Check: curl -s ${HEALTH_URL}"
exit 1
