#!/usr/bin/env bash
# First-time Raspberry Pi / Linux host bootstrap helper for network-orchestrator.
# Leaves Tailscale and SSH managed strictly at the host OS level as an independent rescue plane.
set -euo pipefail

INSTALL_DIR="${INSTALL_DIR:-/opt/netorch}"

echo "[netorch-bootstrap] Checking prerequisites..."
for bin in docker curl git; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    echo "Missing required tool: $bin"
    exit 1
  fi
done

if ! docker compose version >/dev/null 2>&1; then
  echo "Docker Compose v2 plugin ('docker compose') is required."
  exit 1
fi

sudo mkdir -p "$INSTALL_DIR"
sudo chown "$(id -u):$(id -g)" "$INSTALL_DIR"

echo "[netorch-bootstrap] Directory ready: $INSTALL_DIR"
cat <<'EOF'

Next steps:
  1. Copy docker-compose.yml and deploy/update.sh into /opt/netorch/
  2. Clone your private SITE_DIR repository (e.g., /opt/site-config) — never commit secrets!
  3. Create /opt/netorch/.env (chmod 600) with SITE_DIR, SITE_ENV_FILE, and OMADA_* / NETORCH_* values.
  4. Ensure Tailscale is installed at the host OS level (outside Docker) for independent rescue access.
  5. Run: chmod +x /opt/netorch/update.sh && /opt/netorch/update.sh

EOF
