#!/usr/bin/env bash
# =====================================================================
#  NovaVPS installer
#  Installs python3, pip, Docker, the Python requirements, asks for the
#  bot token and owner ID, writes .env and installs a systemd service.
#  Run:  bash auto.sh     (root or sudo)
# =====================================================================
set -Eeuo pipefail

DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'
BLUE='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'

say()  { printf '%b\n' "${GREEN}[+]${NC} $*"; }
info() { printf '%b\n' "${BLUE}[i]${NC} $*"; }
warn() { printf '%b\n' "${YELLOW}[!]${NC} $*"; }
die()  { printf '%b\n' "${RED}[x]${NC} $*"; exit 1; }
step() { printf '\n%b\n' "${BOLD}${GREEN}==>${NC} ${BOLD}$*${NC}"; }

ask() {
  local prompt="$1" default="${2:-}" answer
  if [ -n "$default" ]; then
    read -rp "  ${prompt} [${default}]: " answer || true
    printf '%s' "${answer:-$default}"
  else
    read -rp "  ${prompt}: " answer || true
    printf '%s' "$answer"
  fi
}

confirm() {
  local prompt="$1" answer
  read -rp "  ${prompt} [Y/n]: " answer || true
  case "${answer:-y}" in
    [yY]*) return 0 ;;
    *) return 1 ;;
  esac
}

banner() {
  printf '%b\n' "${BLUE}"
  cat <<'EOF'
   _  _ _____ _   _  ___  _   _ ___ ___
  | \| | ____| | | |/ _ \| | | | _ \ __|
  | .` |  _| | |_| | (_) | |_| |  _/\ \_
  |_|\_|____|  \___/ \___/ \___/|_|  |___|
        premium discord vps manager
EOF
  printf '%b\n' "${NC}"
}

# --------------------------------------------------------------- root
if [ "${EUID}" -ne 0 ]; then
  if command -v sudo >/dev/null 2>&1; then
    warn "Root is needed for packages and the service. Asking sudo..."
    exec sudo -E bash "$0" "$@"
  fi
  warn "Not root. Package and service steps may fail."
fi

banner

# ------------------------------------------------------- package manager
install_pkgs() {
  local pkgs=("$@")
  if command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get update -y -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${pkgs[@]}"
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y -q "${pkgs[@]}"
  elif command -v yum >/dev/null 2>&1; then
    yum install -y -q "${pkgs[@]}"
  elif command -v apk >/dev/null 2>&1; then
    apk add --no-cache "${pkgs[@]}"
  elif command -v pacman >/dev/null 2>&1; then
    pacman -Sy --noconfirm "${pkgs[@]}"
  else
    warn "Unknown package manager. Install these by hand: ${pkgs[*]}"
    return 1
  fi
}

step "Python 3 and pip"
if ! command -v python3 >/dev/null 2>&1; then
  install_pkgs python3 || die "python3 is required."
fi
if ! python3 -c 'import venv' >/dev/null 2>&1; then
  install_pkgs python3-venv || true
fi
if ! command -v curl >/dev/null 2>&1; then
  install_pkgs curl || true
fi
say "Python: $(python3 --version 2>&1)"

# -------------------------------------------------------------- docker
step "Docker"
if command -v docker >/dev/null 2>&1; then
  say "Docker is already installed: $(docker --version 2>/dev/null || echo unknown)"
else
  warn "Docker is missing. The bot needs it to build VPS containers."
  if confirm "Install Docker now?"; then
    if command -v curl >/dev/null 2>&1; then
      curl -fsSL https://get.docker.com | sh
    else
      install_pkgs docker.io || die "Could not install Docker."
    fi
  else
    warn "You can install Docker later. Creating VPS will fail until then."
  fi
fi
if command -v systemctl >/dev/null 2>&1 && command -v docker >/dev/null 2>&1; then
  systemctl enable --now docker >/dev/null 2>&1 || true
fi

# ----------------------------------------------------------- virtualenv
step "Python packages"
if [ ! -d .venv ]; then
  python3 -m venv .venv || die "Could not create .venv. Install python3-venv."
fi
.venv/bin/python -m pip install --upgrade pip wheel >/dev/null 2>&1 || true
.venv/bin/pip install -q -r requirements.txt || die "pip install failed."
say "Installed: $(.venv/bin/pip list 2>/dev/null | grep -Ei 'discord|psutil|dotenv' | tr '\n' ' ')"
mkdir -p data

# ---------------------------------------------------------------- .env
step "Bot settings"
write_env=1
if [ -f .env ]; then
  info "A .env file already exists."
  if ! confirm "Change the settings?"; then write_env=0; fi
fi

if [ "$write_env" -eq 1 ]; then
  if [ -f .env ]; then cp .env .env.bak; fi

  while :; do
    TOKEN="$(ask 'Bot token (Bot tab -> Reset Token -> Copy)')"
    [ -n "$TOKEN" ] && break
    warn "The token cannot be empty."
  done
  while :; do
    OWNER_ID="$(ask 'Your Discord user ID (right click -> Copy User ID)')"
    case "$OWNER_ID" in
      ''|*[!0-9]*) warn "Use numbers only." ;;
      *) break ;;
    esac
  done
  BOT_NAME="$(ask 'Bot name' 'NovaVPS')"
  PREFIX="$(ask 'Command prefix' '<')"
  PUBLIC_IP="$(ask 'Public IP of this node (empty = auto detect)' '')"
  LOG_CHANNEL_ID="$(ask 'Log channel ID (0 = off)' '0')"
  SUPPORT_URL="$(ask 'Support server invite (empty = none)' '')"
  DEFAULT_RAM="$(ask 'Default RAM in MB' '1024')"
  DEFAULT_CORES="$(ask 'Default vCPU' '1')"
  DEFAULT_DISK="$(ask 'Default disk in GB' '10')"
  MAX_VPS_PER_USER="$(ask 'Max VPS per user' '1')"

  cat > .env <<EOF
# Created by auto.sh on $(date -u '+%Y-%m-%d %H:%M UTC')
TOKEN=${TOKEN}
OWNER_ID=${OWNER_ID}
BOT_NAME=${BOT_NAME}
PREFIX=${PREFIX}
EMBED_COLOR=0x5865F2
FOOTER_TEXT=${BOT_NAME} | Premium VPS Hosting
PUBLIC_IP=${PUBLIC_IP}
LOG_CHANNEL_ID=${LOG_CHANNEL_ID}
SUPPORT_URL=${SUPPORT_URL}

DEFAULT_RAM=${DEFAULT_RAM}
DEFAULT_CORES=${DEFAULT_CORES}
DEFAULT_DISK=${DEFAULT_DISK}
DEFAULT_USER=root
MAX_VPS_PER_USER=${MAX_VPS_PER_USER}
MIN_RAM=256
MAX_RAM=32768
MIN_CORES=1
MAX_CORES=16
MIN_DISK=1
MAX_DISK=200

PORT_RANGE_LOW=21000
PORT_RANGE_HIGH=29999
SSH_CONTAINER_PORT=2222

VPS_TTL_DAYS=30
RENEW_DAYS=30
DOCKER_IMAGE=lscr.io/linuxserver/openssh-server:latest
EOF
  chmod 600 .env
  say ".env written."
fi

# ------------------------------------------------------------- service
setup_service() {
  local unit=/etc/systemd/system/novavps.service
  cat > "$unit" <<EOF
[Unit]
Description=NovaVPS Discord bot
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${DIR}
ExecStart=${DIR}/.venv/bin/python ${DIR}/bot.py
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1
NoNewPrivileges=false

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable novavps >/dev/null 2>&1 || true
  systemctl restart novavps
}

step "Service"
if command -v systemctl >/dev/null 2>&1 && [ "${EUID}" -eq 0 ]; then
  if confirm "Install and start the systemd service (recommended)?"; then
    setup_service
    say "Service 'novavps' started."
    info "Logs:      journalctl -u novavps -f"
    info "Restart:   systemctl restart novavps"
    info "Stop:      systemctl stop novavps"
  else
    info "Start by hand with:  .venv/bin/python bot.py"
  fi
else
  info "systemd is not available. Start by hand:  .venv/bin/python bot.py"
fi

# -------------------------------------------------------------- summary
step "Done"
cat <<EOF

  ${BOLD}NovaVPS is installed in:${NC} ${DIR}
  ${BOLD}Prefix:${NC} ${PREFIX}
  ${BOLD}Database:${NC} ${DIR}/data/novavps.db

  ${BOLD}Next steps${NC}
  1. In the Discord developer portal open Bot -> Privileged Gateway Intents
     and turn ON:  MESSAGE CONTENT INTENT  and  SERVER MEMBERS INTENT.
  2. Invite the bot with the 'bot' + 'applications.commands' scopes.
  3. In Discord type:  ${PREFIX}help

  Check status:  systemctl status novavps --no-pager
EOF
