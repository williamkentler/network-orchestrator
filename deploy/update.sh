#!/usr/bin/env bash
# Health-checked auto-rollback updater for network-orchestrator (Raspberry Pi / Linux).
# Keeps host Tailscale + SSH completely independent so a bad release never locks you out.
set -euo pipefail

COMPOSE_DIR="${COMPOSE_DIR:-/opt/netorch}"
SITE_REPO_DIR="${SITE_REPO_DIR:-}"
IMAGE="${NETORCH_IMAGE:-ghcr.io/williamkentler/network-orchestrator:latest}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8080/healthz}"
HEALTH_TIMEOUT_SECONDS="${HEALTH_TIMEOUT_SECONDS:-30}"
CONTAINER_NAME="${CONTAINER_NAME:-network-orchestrator}"

cd "$COMPOSE_DIR"

echo "[netorch-update] Capturing current image as rollback anchor..."
PREV_IMAGE_ID=""
if docker inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
  PREV_IMAGE_ID="$(docker inspect --format='{{.Image}}' "$CONTAINER_NAME")"
  docker tag "$PREV_IMAGE_ID" "netorch:last-known-good"
  echo "[netorch-update] Tagged previous image: ${PREV_IMAGE_ID:0:19} -> netorch:last-known-good"
fi

if [[ -n "$SITE_REPO_DIR" && -d "$SITE_REPO_DIR/.git" ]]; then
  echo "[netorch-update] Updating private SITE_DIR repo (${SITE_REPO_DIR})..."
  git -C "$SITE_REPO_DIR" pull --ff-only || echo "[netorch-update] Warning: SITE_DIR git pull skipped/failed"
fi

echo "[netorch-update] Pulling ${IMAGE}..."
docker compose pull

echo "[netorch-update] Starting updated container..."
docker compose up -d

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
  echo "[netorch-update] SUCCESS: ${CONTAINER_NAME} is healthy."
  curl -fsS "$HEALTH_URL" && echo ""
  exit 0
fi

echo "[netorch-update] ERROR: Health check failed after ${HEALTH_TIMEOUT_SECONDS}s!"
echo "[netorch-update] --- Last 50 container log lines ---"
docker logs --tail 50 "$CONTAINER_NAME" || true
echo "[netorch-update] -----------------------------------"

if [[ -n "$PREV_IMAGE_ID" ]]; then
  echo "[netorch-update] Rolling back to netorch:last-known-good..."
  docker tag "netorch:last-known-good" "$IMAGE"
  docker compose up -d --no-pull
  echo "[netorch-update] Rollback complete. Verify with: curl -s ${HEALTH_URL}"
else
  echo "[netorch-update] No previous image to roll back to."
fi

exit 1
