#!/usr/bin/env bash
# =====================================================================
#  GoatTheBot installer
#  Installs python3, pip, KVM/QEMU, Docker, the Python requirements,
#  asks for the bot token and owner ID, writes .env and starts the bot
#  with `python3 bot.py`. No systemd is used.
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
   ____              _____ _          ____        _
  / ___| ___   __ _ |_   _| |__   ___| __ )  ___ | |_
 | |  _ / _ \ / _` |  | | | '_ \ / _ \  _ \ / _ \| __|
 | |_| | (_) | (_| |  | | | | | |  __/ |_) | (_) | |_
  \____|\___/ \__,_|  |_| |_| |_|\___|____/ \___/ \__|
        premium discord vps manager  |  python3 bot.py
EOF
  printf '%b\n' "${NC}"
}

# --------------------------------------------------------------- root
if [ "${EUID}" -ne 0 ]; then
  if command -v sudo >/dev/null 2>&1; then
    warn "Root is needed for packages. Asking sudo..."
    exec sudo -E bash "$0" "$@"
  fi
  warn "Not root. Package steps may fail."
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
  install_pkgs curl ca-certificates || true
fi
say "Python: $(python3 --version 2>&1)"

# ------------------------------------------------------------------ sshx
# sshx is installed here AND inside every VPS. The bot installs it again
# inside a VPS when it is missing, but a local copy makes that faster.
step "sshx (the only way into a VPS)"
if command -v sshx >/dev/null 2>&1; then
  say "sshx is already installed: $(command -v sshx)"
else
  info "Downloading sshx from https://sshx.io/get ..."
  if (curl -fsSL https://sshx.io/get || wget -qO- https://sshx.io/get) | sh >/dev/null 2>&1; then
    if command -v sshx >/dev/null 2>&1; then
      say "sshx installed: $(command -v sshx)"
    else
      warn "sshx did not land in PATH. The bot still installs it inside each VPS."
    fi
  else
    warn "Could not install sshx now. The bot retries inside each VPS."
  fi
fi

# ------------------------------------------------------------ KVM / QEMU
step "KVM and QEMU"
if command -v qemu-system-x86_64 >/dev/null 2>&1 && command -v qemu-img >/dev/null 2>&1; then
  say "QEMU is already installed: $(qemu-system-x86_64 --version | head -n1)"
else
  info "QEMU makes a full virtual machine for each VPS."
  if confirm "Install QEMU and the ISO tools now?"; then
    if command -v apt-get >/dev/null 2>&1; then
      install_pkgs qemu-system-x86 qemu-utils cloud-image-utils genisoimage \
        openssh-client || warn "Some QEMU packages failed."
    elif command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1; then
      install_pkgs qemu-kvm qemu-img cloud-utils genisoimage openssh-clients \
        || warn "Some QEMU packages failed."
    elif command -v apk >/dev/null 2>&1; then
      install_pkgs qemu-system-x86_64 qemu-img qemu-img-tools openssh-client \
        || warn "Some QEMU packages failed."
    elif command -v pacman >/dev/null 2>&1; then
      install_pkgs qemu-desktop qemu-img cdrtools openssh \
        || warn "Some QEMU packages failed."
    else
      warn "Install QEMU by hand: qemu-system-x86_64, qemu-img, an ISO tool."
    fi
  else
    warn "Skipped. VPS creation falls back to Docker without QEMU."
  fi
fi

if [ -e /dev/kvm ]; then
  say "KVM is present: /dev/kvm"
  if [ ! -r /dev/kvm ] || [ ! -w /dev/kvm ]; then
    warn "/dev/kvm is not readable for this user. Run as root or add the user to group kvm."
  fi
else
  warn "/dev/kvm is missing. The bot falls back to Docker containers."
  warn "Most cheap VPS do not offer KVM. That is fine: Docker still works."
fi

# -------------------------------------------------------------- docker
step "Docker (the VPS image)"
if command -v docker >/dev/null 2>&1; then
  say "Docker is already installed: $(docker --version 2>/dev/null || echo unknown)"
else
  warn "Every VPS is a Docker container, so Docker is required."
  if confirm "Install Docker now?"; then
    if command -v curl >/dev/null 2>&1; then
      curl -fsSL https://get.docker.com | sh
    else
      install_pkgs docker.io || die "Could not install Docker."
    fi
  else
    warn "You can install Docker later. The Docker backend will not work."
  fi
fi
if command -v systemctl >/dev/null 2>&1 && command -v docker >/dev/null 2>&1; then
  # Start the Docker engine only. The bot itself does not use systemd.
  systemctl enable --now docker >/dev/null 2>&1 || true
fi

VPS_IMAGE="hopingboyz/debian13vm"
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  info "Pulling the VPS image ${VPS_IMAGE} (first time only, it is large)..."
  docker pull "${VPS_IMAGE}" >/dev/null 2>&1 \
    && say "VPS image is ready: ${VPS_IMAGE}" \
    || warn "Could not pull ${VPS_IMAGE} now. The bot pulls it at the first <create."
else
  warn "Docker is not running yet. Start it, then pull ${VPS_IMAGE}."
fi

# ----------------------------------------------------------- virtualenv
step "Python packages"
if [ ! -d .venv ]; then
  python3 -m venv .venv || die "Could not create .venv. Install python3-venv."
fi
.venv/bin/python -m pip install --upgrade pip wheel >/dev/null 2>&1 || true
.venv/bin/pip install -q -r requirements.txt || die "pip install failed."
say "Installed: $(.venv/bin/pip list 2>/dev/null | grep -Ei 'discord|psutil|dotenv' | tr '\n' ' ')"
mkdir -p data data/keys data/qemu logs

# ---------------------------------------------------------------- check
step "Self test (offline)"
if .venv/bin/python selftest.py >/tmp/goatthebot-selftest.log 2>&1; then
  say "Self test passed: database, random IPv4, create, sshx, control."
else
  warn "Self test found a problem. Output:"
  tail -n 30 /tmp/goatthebot-selftest.log || true
fi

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
  BOT_NAME="$(ask 'Bot name' 'GoatTheBot')"
  PREFIX="$(ask 'Command prefix' '<')"
  VPS_BACKEND="$(ask 'VPS backend: docker, qemu or auto' 'docker')"
  NET_SUBNET="$(ask 'IPv4 network for the VPS (random last part)' '78.23.0.0/24')"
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

# auto, qemu or docker
VPS_BACKEND=${VPS_BACKEND}

# every VPS gets one random IPv4 inside this network: 78.23.0.<random>
NET_SUBNET=${NET_SUBNET}
IP_RANGE_LOW=4
IP_RANGE_HIGH=239
DOCKER_NETWORK=goatthebot-net

# every VPS is one container of this image (KVM inside the container)
DOCKER_IMAGE=hopingboyz/debian13vm
DOCKER_BRAND_NAME=Debian
DOCKER_BRAND_VERSION=13
DOCKER_VNC_PORT=6080
DOCKER_SSH_PORT=2222
DOCKER_WEB_PORT=8006
DOCKER_VOLUME_DIR=/vm

# KVM / QEMU
QEMU_BINARY=qemu-system-x86_64
QEMU_IMG=qemu-img
QEMU_CPU_MODE=host
QEMU_BOOT_TIMEOUT=120
QEMU_IMAGE_URL=https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-genericcloud-amd64.qcow2

# sshx.io is the only way in
SSHX_WAIT_SECONDS=60
SSHX_VERIFY_LINK=1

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
SINGLE_INSTANCE=1
EOF
  chmod 600 .env
  say ".env written."
fi

# --------------------------------------------------------------- start
step "Start the bot"
stop_running() {
  if [ -f data/bot.pid ]; then
    local pid
    pid="$(cat data/bot.pid 2>/dev/null || true)"
    if [ -n "${pid}" ] && kill -0 "${pid}" 2>/dev/null; then
      info "Stopping the old bot process ${pid}..."
      kill "${pid}" 2>/dev/null || true
      sleep 2
    fi
    rm -f data/bot.pid
  fi
}

stop_running

# A second copy started by hand would answer every command twice.
for other in $(pgrep -f 'python3?.*bot\.py' 2>/dev/null || true); do
  [ "${other}" = "$$" ] && continue
  if [ "$(readlink -f "/proc/${other}/cwd" 2>/dev/null || true)" = "${DIR}" ]; then
    info "Stopping an extra bot copy (PID ${other})..."
    kill "${other}" 2>/dev/null || true
  fi
done
sleep 1

nohup .venv/bin/python bot.py >> logs/bot.log 2>&1 &
echo $! > data/bot.pid
sleep 4

if kill -0 "$(cat data/bot.pid)" 2>/dev/null; then
  say "Bot started with python3 bot.py (PID $(cat data/bot.pid))."
  info "Log:      tail -n 40 ${DIR}/logs/bot.log"
  info "Stop:     bash stop.sh"
  info "Start:    bash start.sh"
else
  warn "The bot stopped at once. Last log lines:"
  tail -n 25 logs/bot.log || true
fi

# -------------------------------------------------------------- summary
step "Done"
cat <<EOF

  ${BOLD}GoatTheBot v1 is installed in:${NC} ${DIR}
  ${BOLD}Prefix:${NC} ${PREFIX}
  ${BOLD}Database:${NC} ${DIR}/data/goatthebot.db
  ${BOLD}Run command:${NC} ${DIR}/.venv/bin/python bot.py
  ${BOLD}Background:${NC} bash start.sh   (stop: bash stop.sh)

  ${BOLD}Next steps${NC}
  1. In the Discord developer portal open Bot -> Privileged Gateway Intents
     and turn ON:  MESSAGE CONTENT INTENT  and  SERVER MEMBERS INTENT.
  2. Invite the bot with the 'bot' + 'applications.commands' scopes.
  3. In Discord type:  ${PREFIX}help   and   ${PREFIX}bio

  ${BOLD}Access${NC}
  Users open their VPS with ${PREFIX}sshx, which gives an sshx.io link.
  There is no SSH command and no port to open.
EOF
