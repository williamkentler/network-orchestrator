#!/usr/bin/env bash
# Native Python venv + systemd installer for Raspberry Pi / Debian hosts without Docker.
# Saves ~150-250 MB RAM vs Docker daemon when co-hosted with an Omada Software Controller.
set -euo pipefail

INSTALL_DIR="${INSTALL_DIR:-/opt/netorch}"
APP_REPO_DIR="${APP_REPO_DIR:-${INSTALL_DIR}/app}"
VENV_DIR="${VENV_DIR:-${INSTALL_DIR}/venv}"
DATA_DIR="${DATA_DIR:-${INSTALL_DIR}/data}"
RUN_USER="${RUN_USER:-$(whoami)}"

echo "[netorch-install] Checking Python 3.11+..."
PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "ERROR: $PYTHON_BIN not found. Install python3 and python3-venv."
  exit 1
fi

"$PYTHON_BIN" -c 'import sys; assert sys.version_info >= (3, 11), f"Need Python >=3.11, got {sys.version}"'

if [[ ! -d "$APP_REPO_DIR" ]]; then
  echo "ERROR: Expected network-orchestrator checkout at ${APP_REPO_DIR}."
  echo "Clone it first: git clone https://github.com/williamkentler/network-orchestrator.git ${APP_REPO_DIR}"
  exit 1
fi

sudo mkdir -p "$INSTALL_DIR" "$DATA_DIR"
sudo chown -R "${RUN_USER}:${RUN_USER}" "$INSTALL_DIR"

echo "[netorch-install] Creating virtualenv at ${VENV_DIR}..."
"$PYTHON_BIN" -m venv "$VENV_DIR"
"${VENV_DIR}/bin/pip" install --upgrade pip
"${VENV_DIR}/bin/pip" install -e "${APP_REPO_DIR}[mcp]"

echo "[netorch-install] Installing systemd unit (/etc/systemd/system/netorch.service)..."
sed "s|NETORCH_USER|${RUN_USER}|g" "${APP_REPO_DIR}/deploy/systemd/netorch.service" \
  | sudo tee /etc/systemd/system/netorch.service >/dev/null

sudo systemctl daemon-reload
sudo systemctl enable netorch.service

echo ""
echo "[netorch-install] Done!"
echo "Next steps:"
echo "  1. Create ${INSTALL_DIR}/site.env (chmod 600) with NETORCH_SITE_DIR, NETORCH_DATA_DIR=${DATA_DIR}, and OMADA_* vars."
echo "  2. Start the service: sudo systemctl start netorch"
echo "  3. Verify health:     curl -s http://127.0.0.1:8080/healthz"
echo "  4. Future updates:    ${APP_REPO_DIR}/deploy/update-systemd.sh"
