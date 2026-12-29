#!/usr/bin/env bash
# Single-command installer + interactive .env wizard for network-orchestrator (Raspberry Pi / Linux).
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/williamkentler/network-orchestrator/main/deploy/install.sh | bash
set -euo pipefail

REPO_URL="${NETORCH_REPO_URL:-https://github.com/williamkentler/network-orchestrator.git}"
INSTALL_DIR="${INSTALL_DIR:-/opt/netorch}"
APP_REPO_DIR="${INSTALL_DIR}/app"
VENV_DIR="${INSTALL_DIR}/venv"
DATA_DIR="${INSTALL_DIR}/data"
ENV_FILE="${INSTALL_DIR}/site.env"
RUN_USER="$(id -un)"

# Read interactive prompts from /dev/tty so `curl ... | bash` works cleanly.
HAS_TTY=0
if [[ -r /dev/tty && -w /dev/tty ]]; then
  HAS_TTY=1
fi

prompt_val() {
  local label="$1"
  local default="$2"
  local out_var="$3"
  local input=""
  if [[ "$HAS_TTY" -eq 1 ]]; then
    if [[ -n "$default" ]]; then
      printf "%s [%s]: " "$label" "$default" >/dev/tty
    else
      printf "%s: " "$label" >/dev/tty
    fi
    IFS= read -r input </dev/tty || true
  fi
  if [[ -z "$input" ]]; then
    input="$default"
  fi
  printf -v "$out_var" '%s' "$input"
}

prompt_secret() {
  local label="$1"
  local existing="$2"
  local out_var="$3"
  local input=""
  if [[ "$HAS_TTY" -eq 1 ]]; then
    if [[ -n "$existing" ]]; then
      printf "%s [press Enter to keep existing]: " "$label" >/dev/tty
    else
      printf "%s (hidden): " "$label" >/dev/tty
    fi
    IFS= read -r -s input </dev/tty || true
    printf "\n" >/dev/tty
  fi
  if [[ -z "$input" ]]; then
    input="$existing"
  fi
  printf -v "$out_var" '%s' "$input"
}

prompt_yn() {
  local label="$1"
  local default="${2:-y}"
  local input=""
  if [[ "$HAS_TTY" -eq 1 ]]; then
    if [[ "$default" == "y" ]]; then
      printf "%s [Y/n]: " "$label" >/dev/tty
    else
      printf "%s [y/N]: " "$label" >/dev/tty
    fi
    IFS= read -r input </dev/tty || true
  fi
  input="${input:-$default}"
  [[ "${input,,}" == "y" || "${input,,}" == "yes" ]]
}

echo "============================================================"
echo "  network-orchestrator Installer (Native Python + systemd)"
echo "============================================================"

if [[ "$(id -u)" -eq 0 ]]; then
  echo "Please run as a normal user with sudo privileges (not as root)."
  exit 1
fi

echo "[1/6] Checking system prerequisites (python3, venv, git, curl)..."
MISSING_PKGS=()
command -v git >/dev/null 2>&1 || MISSING_PKGS+=(git)
command -v curl >/dev/null 2>&1 || MISSING_PKGS+=(curl)
command -v python3 >/dev/null 2>&1 || MISSING_PKGS+=(python3)
python3 -m venv --help >/dev/null 2>&1 || MISSING_PKGS+=(python3-venv)

if [[ "${#MISSING_PKGS[@]}" -gt 0 ]]; then
  echo "Installing missing packages via apt-get: ${MISSING_PKGS[*]}"
  sudo apt-get update
  sudo apt-get install -y "${MISSING_PKGS[@]}"
fi

python3 -c 'import sys; assert sys.version_info >= (3, 11), f"Need Python >=3.11, found {sys.version}"'

echo "[2/6] Preparing ${INSTALL_DIR} and fetching network-orchestrator..."
sudo mkdir -p "$INSTALL_DIR" "$DATA_DIR"
sudo chown -R "${RUN_USER}:${RUN_USER}" "$INSTALL_DIR"

if [[ -d "${APP_REPO_DIR}/.git" ]]; then
  echo "Existing checkout found at ${APP_REPO_DIR}; pulling latest..."
  git -C "$APP_REPO_DIR" pull --ff-only
else
  git clone "$REPO_URL" "$APP_REPO_DIR"
fi
chmod +x "${APP_REPO_DIR}"/deploy/*.sh

echo "[3/6] Creating Python virtualenv and installing network-orchestrator[mcp]..."
if [[ ! -d "$VENV_DIR" ]]; then
  python3 -m venv "$VENV_DIR"
fi
"${VENV_DIR}/bin/pip" install --upgrade pip >/dev/null
"${VENV_DIR}/bin/pip" install -e "${APP_REPO_DIR}[mcp]"

echo "[4/6] Configuring site directory and ${ENV_FILE}..."
# Load previous values as defaults safely without failing on unquoted values with spaces
read_env_key() {
  local key="$1"
  [[ -f "$ENV_FILE" ]] || return 0
  grep -E "^${key}=" "$ENV_FILE" | tail -n1 | cut -d'=' -f2- | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}

TS_IP="$(tailscale ip -4 2>/dev/null | head -n1 || true)"
DEFAULT_SITE_REPO_DIR="$(read_env_key SITE_REPO_DIR)"
DEFAULT_SITE_REPO_DIR="${DEFAULT_SITE_REPO_DIR:-/opt/netorch/site-repo}"
DEFAULT_SITE_DIR="$(read_env_key NETORCH_SITE_DIR)"
DEFAULT_SITE_DIR="${DEFAULT_SITE_DIR:-${APP_REPO_DIR}/examples/campus-site}"
DEFAULT_PORT="$(read_env_key NETORCH_PORT)"
DEFAULT_PORT="${DEFAULT_PORT:-8080}"
DEFAULT_OMADA_URL="$(read_env_key OMADA_BASE_URL)"
DEFAULT_OMADA_URL="${DEFAULT_OMADA_URL:-https://127.0.0.1:8043}"
DEFAULT_OMADA_ID="$(read_env_key OMADA_OMADAC_ID)"
DEFAULT_OMADA_SITE_NAME="$(read_env_key OMADA_SITE_NAME)"
DEFAULT_OMADA_SITE_NAME="${DEFAULT_OMADA_SITE_NAME:-Default}"
DEFAULT_OMADA_CLIENT_ID="$(read_env_key OMADA_CLIENT_ID)"
DEFAULT_OMADA_CLIENT_SECRET="$(read_env_key OMADA_CLIENT_SECRET)"
DEFAULT_HEARTBEAT_URL="$(read_env_key NETORCH_HEARTBEAT_URL)"
DEFAULT_MCP_HOST="$(read_env_key NETORCH_MCP_BIND_HOST)"
DEFAULT_MCP_HOST="${DEFAULT_MCP_HOST:-${TS_IP:-127.0.0.1}}"
DEFAULT_MCP_TOKEN="$(read_env_key NETORCH_MCP_BEARER_TOKEN)"
DEFAULT_MCP_TOKEN="${DEFAULT_MCP_TOKEN:-$(python3 -c 'import secrets; print(secrets.token_hex(24))')}"

SITE_REPO_DIR_VAL="$(read_env_key SITE_REPO_DIR)"
SITE_DIR_VAL="$DEFAULT_SITE_DIR"

if [[ "$HAS_TTY" -eq 1 ]]; then
  echo ""
  echo "--- Site Configuration Wizard ---"
  if prompt_yn "Do you have a separate private Git repo for your site config (SITE_DIR)?" "y"; then
    prompt_val "Private site Git repo URL (leave blank if already cloned locally)" "" SITE_REPO_URL
    prompt_val "Local path for site repo" "$DEFAULT_SITE_REPO_DIR" SITE_REPO_DIR_VAL
    if [[ -n "$SITE_REPO_URL" ]]; then
      if [[ -d "${SITE_REPO_DIR_VAL}/.git" ]]; then
        git -C "$SITE_REPO_DIR_VAL" pull --ff-only || true
      else
        sudo mkdir -p "$(dirname "$SITE_REPO_DIR_VAL")"
        sudo chown "${RUN_USER}:${RUN_USER}" "$(dirname "$SITE_REPO_DIR_VAL")" || true
        git clone "$SITE_REPO_URL" "$SITE_REPO_DIR_VAL"
      fi
    fi
    prompt_val "Subdirectory inside site repo containing site.yaml (or '.' for root)" "site-config" SITE_SUBDIR
    if [[ "$SITE_SUBDIR" == "." || -z "$SITE_SUBDIR" ]]; then
      SITE_DIR_VAL="$SITE_REPO_DIR_VAL"
    else
      SITE_DIR_VAL="${SITE_REPO_DIR_VAL}/${SITE_SUBDIR}"
    fi
  else
    prompt_val "Path to SITE_DIR containing site.yaml" "$DEFAULT_SITE_DIR" SITE_DIR_VAL
  fi

  prompt_val "Dashboard HTTP port" "$DEFAULT_PORT" PORT_VAL

  echo ""
  echo "--- TP-Link Omada Open API (Optional — press Enter to skip) ---"
  prompt_val "Omada Controller URL" "$DEFAULT_OMADA_URL" OMADA_URL_VAL
  prompt_val "Omada ID (omadacId)" "$DEFAULT_OMADA_ID" OMADA_ID_VAL
  OMADA_SITE_NAME_VAL="$DEFAULT_OMADA_SITE_NAME"
  OMADA_CLIENT_ID_VAL="$DEFAULT_OMADA_CLIENT_ID"
  OMADA_CLIENT_SECRET_VAL="$DEFAULT_OMADA_CLIENT_SECRET"
  if [[ -n "$OMADA_ID_VAL" ]]; then
    prompt_val "Omada Site Name (for auto-discovering siteId)" "$DEFAULT_OMADA_SITE_NAME" OMADA_SITE_NAME_VAL
    prompt_val "Omada Open API Client ID" "$DEFAULT_OMADA_CLIENT_ID" OMADA_CLIENT_ID_VAL
    prompt_secret "Omada Open API Client Secret" "$DEFAULT_OMADA_CLIENT_SECRET" OMADA_CLIENT_SECRET_VAL
  fi

  echo ""
  echo "--- Diagnostics & AI MCP (Optional) ---"
  prompt_val "External heartbeat URL (e.g. Healthchecks.io, blank to skip)" "$DEFAULT_HEARTBEAT_URL" HEARTBEAT_VAL
  prompt_val "MCP bind host (Tailscale 100.x IP or 127.0.0.1)" "$DEFAULT_MCP_HOST" MCP_HOST_VAL
else
  PORT_VAL="$DEFAULT_PORT"
  OMADA_URL_VAL="$DEFAULT_OMADA_URL"
  OMADA_ID_VAL="$DEFAULT_OMADA_ID"
  OMADA_SITE_NAME_VAL="$DEFAULT_OMADA_SITE_NAME"
  OMADA_CLIENT_ID_VAL="$DEFAULT_OMADA_CLIENT_ID"
  OMADA_CLIENT_SECRET_VAL="$DEFAULT_OMADA_CLIENT_SECRET"
  HEARTBEAT_VAL="$DEFAULT_HEARTBEAT_URL"
  MCP_HOST_VAL="$DEFAULT_MCP_HOST"
fi

cat > "$ENV_FILE" <<EOF
# Managed by network-orchestrator installer — keep permissions 600 (NEVER commit!)
SITE_REPO_DIR=${SITE_REPO_DIR_VAL}
NETORCH_SITE_DIR=${SITE_DIR_VAL}
NETORCH_DATA_DIR=${DATA_DIR}
NETORCH_BIND_HOST=0.0.0.0
NETORCH_PORT=${PORT_VAL}
NETORCH_READ_ONLY=true

OMADA_BASE_URL=${OMADA_URL_VAL}
OMADA_OMADAC_ID=${OMADA_ID_VAL}
OMADA_SITE_ID=
OMADA_SITE_NAME=${OMADA_SITE_NAME_VAL}
OMADA_CLIENT_ID=${OMADA_CLIENT_ID_VAL}
OMADA_CLIENT_SECRET=${OMADA_CLIENT_SECRET_VAL}
OMADA_API_KEY=

NETORCH_HEARTBEAT_URL=${HEARTBEAT_VAL}
NETORCH_MCP_BIND_HOST=${MCP_HOST_VAL}
NETORCH_MCP_BEARER_TOKEN=${DEFAULT_MCP_TOKEN}
EOF
chmod 600 "$ENV_FILE"

echo "[5/6] Validating SITE_DIR and testing Omada connection (if configured)..."
"${VENV_DIR}/bin/netorch" check-site --site-dir "$SITE_DIR_VAL"

if [[ -n "$OMADA_ID_VAL" && -n "$OMADA_CLIENT_ID_VAL" && -n "$OMADA_CLIENT_SECRET_VAL" ]]; then
  echo "Testing Omada Open API credentials..."
  if "${VENV_DIR}/bin/netorch" omada-probe --env-file "$ENV_FILE" >/dev/null; then
    echo "  OK: Omada Open API connected and discovered site '${OMADA_SITE_NAME_VAL}'!"
  else
    echo "  WARNING: Omada probe failed (you can re-edit ${ENV_FILE} and restart later)."
  fi
fi

echo "[6/6] Installing and starting systemd service (MemoryMax=256M)..."
sed "s|NETORCH_USER|${RUN_USER}|g" "${APP_REPO_DIR}/deploy/systemd/netorch.service" \
  | sudo tee /etc/systemd/system/netorch.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable netorch.service
sudo systemctl restart netorch.service

HEALTH_URL="http://127.0.0.1:${PORT_VAL}/healthz"
HEALTHY=0
for _ in $(seq 1 30); do
  if curl -fsS --max-time 2 "$HEALTH_URL" >/dev/null 2>&1; then
    HEALTHY=1
    break
  fi
  sleep 1
done

echo ""
echo "============================================================"
if [[ "$HEALTHY" -eq 1 ]]; then
  echo "  SUCCESS! network-orchestrator is live."
  echo "============================================================"
  echo "  Local URL:     http://127.0.0.1:${PORT_VAL}"
  if [[ -n "$TS_IP" ]]; then
    echo "  Tailscale URL: http://${TS_IP}:${PORT_VAL}"
  fi
  echo "  Env file:      ${ENV_FILE} (chmod 600)"
  echo "  Future update: ${APP_REPO_DIR}/deploy/update-systemd.sh"
  echo "  Live logs:     sudo journalctl -u netorch -f"
else
  echo "  WARNING: Service started but ${HEALTH_URL} did not respond in 30s."
  echo "============================================================"
  sudo journalctl -u netorch -n 30 --no-pager || true
  exit 1
fi
