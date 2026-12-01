#!/bin/sh
# Miracle VM1 - one-shot installer.
#
#   sudo ./scripts/install.sh
#
# It installs Docker + Python, creates a virtualenv, asks for the Discord
# token / owner ID / host details, writes .env, registers a systemd service and
# then starts the bot and shows its live logs.
#
# Non-interactive use: set MIRACLE_YES=1 and export MIRACLE_TOKEN, MIRACLE_OWNER.

set -eu

SERVICE="miracle"
APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
ENV_FILE="$APP_DIR/.env"
VENV="$APP_DIR/.venv"
SERVICE_FILE="/etc/systemd/system/$SERVICE.service"

say()  { printf '\033[1;36m==>\033[0m %s\n' "$1"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$1"; }
die()  { printf '\033[1;31m[x]\033[0m %s\n' "$1" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Run this as root:  sudo ./scripts/install.sh"
[ -f "$APP_DIR/bot.py" ] || die "bot.py not found in $APP_DIR"

# ---------------------------------------------------------------------------
# 1. Questions
# ---------------------------------------------------------------------------
ask() {
    # ask VAR "Question" "default"
    _name=$1
    _text=$2
    _def=${3:-}
    if [ -n "${MIRACLE_YES:-}" ]; then
        eval "$_name=\$_def"
        return
    fi
    printf '%s' "$_text"
    [ -n "$_def" ] && printf ' [%s]' "$_def"
    printf ': '
    _answer=""
    read -r _answer || _answer=""
    [ -n "$_answer" ] || _answer=$_def
    eval "$_name=\$_answer"
}

detect_ip() {
    _ip=$(curl -fsS --max-time 6 https://api.ipify.org 2>/dev/null || true)
    [ -n "$_ip" ] || _ip=$(hostname -I 2>/dev/null | awk '{print $1}')
    [ -n "$_ip" ] || _ip="127.0.0.1"
    printf '%s' "$_ip"
}

say "Miracle VM1 installer"
printf '\nI need a few values. Press Enter to accept the value in [brackets].\n\n'

DISCORD_TOKEN=${MIRACLE_TOKEN:-}
BOT_OWNER_ID=${MIRACLE_OWNER:-}

if [ -z "$DISCORD_TOKEN" ]; then
    ask DISCORD_TOKEN "Discord bot token" ""
    [ -n "$DISCORD_TOKEN" ] || die "A bot token is required (Discord Developer Portal > Bot > Reset Token)."
fi
if [ -z "$BOT_OWNER_ID" ]; then
    ask BOT_OWNER_ID "Your Discord user ID (owner)" ""
    case "$BOT_OWNER_ID" in
        ''|*[!0-9]*) die "The owner ID must be a number (enable Developer Mode > right click yourself > Copy User ID)." ;;
    esac
fi

DEFAULT_IP=$(detect_ip)
ask PREFIX "Command prefix" ">"
ask PUBLIC_HOST "Public IP or hostname members connect to" "$DEFAULT_IP"
ask VPS_RAM "RAM per machine in MB (131072 = 128 GB)" "131072"
ask VPS_CPUS "CPU cores per machine" "4"
ask VPS_DISK "Disk per machine in GB" "150"
ask SSH_PORT_BASE "First SSH port" "22000"
ask ALERT_CHANNEL_ID "Alert channel ID (optional, Enter to skip)" ""
ask GUILD_ID "Restrict to one server ID (optional, Enter to skip)" ""

printf '\n'
say "Installing dependencies (this takes a few minutes)"

# ---------------------------------------------------------------------------
# 2. Packages
# ---------------------------------------------------------------------------
if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq || warn "apt-get update reported a problem, continuing"
    apt-get install -y -qq python3 python3-venv python3-pip curl ca-certificates >/dev/null || \
        die "Could not install python3 / curl with apt-get"
elif command -v dnf >/dev/null 2>&1; then
    dnf install -y python3 python3-pip curl ca-certificates >/dev/null || die "dnf install failed"
elif command -v pacman >/dev/null 2>&1; then
    pacman -Sy --noconfirm python python-pip curl ca-certificates >/dev/null || die "pacman failed"
else
    warn "Unknown package manager - make sure python3, pip and curl are installed"
fi

if ! command -v docker >/dev/null 2>&1; then
    say "Installing Docker"
    if curl -fsSL https://get.docker.com -o /tmp/miracle-get-docker.sh 2>/dev/null; then
        sh /tmp/miracle-get-docker.sh >/dev/null 2>&1 || warn "Docker install script failed"
    fi
    if ! command -v docker >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
        apt-get install -y -qq docker.io >/dev/null 2>&1 || true
    fi
fi
command -v docker >/dev/null 2>&1 || die "Docker is not installed. Install it, then run this script again."

systemctl enable --now docker >/dev/null 2>&1 || warn "Could not enable the Docker service"
if ! docker info >/dev/null 2>&1; then
    warn "The Docker daemon is not answering yet - it may need a few seconds."
fi

if [ -e /dev/kvm ]; then
    say "Hardware virtualisation detected (/dev/kvm)"
else
    warn "/dev/kvm is missing. Enable virtualisation (or nested KVM) or machines will be very slow."
fi

# ---------------------------------------------------------------------------
# 3. Python environment
# ---------------------------------------------------------------------------
say "Creating the Python environment"
[ -d "$VENV" ] || python3 -m venv "$VENV"
"$VENV/bin/pip" install --quiet --upgrade pip >/dev/null 2>&1 || true
"$VENV/bin/pip" install --quiet -r "$APP_DIR/requirements.txt" || die "pip install failed"

# ---------------------------------------------------------------------------
# 4. .env
# ---------------------------------------------------------------------------
say "Writing $ENV_FILE"
umask 077
cat > "$ENV_FILE" <<ENVEOF
# Miracle VM1 configuration - generated by scripts/install.sh
DISCORD_TOKEN=$DISCORD_TOKEN
BOT_OWNER_ID=$BOT_OWNER_ID
PREFIX=$PREFIX
PUBLIC_HOST=$PUBLIC_HOST

# One specification for every machine
VPS_RAM=$VPS_RAM
VPS_CPUS=$VPS_CPUS
VPS_DISK=$VPS_DISK

SSH_PORT_BASE=$SSH_PORT_BASE
PORT_SPAN=1000
BOOT_TIMEOUT=900
WATCH_INTERVAL=20
SUSPEND_ON_EXIT=true
SSHX_AUTO_INSTALL=true
CONTAINER_PREFIX=MIRACLE
RESTART_POLICY=unless-stopped
VPS_TTL_DAYS=30
DEFAULT_DISTRO=debian13
LOG_LEVEL=INFO
ENVEOF
[ -z "$ALERT_CHANNEL_ID" ] || printf 'ALERT_CHANNEL_ID=%s\n' "$ALERT_CHANNEL_ID" >> "$ENV_FILE"
[ -z "$GUILD_ID" ] || printf 'GUILD_ID=%s\n' "$GUILD_ID" >> "$ENV_FILE"
chmod 600 "$ENV_FILE"

# ---------------------------------------------------------------------------
# 5. systemd service
# ---------------------------------------------------------------------------
say "Registering the systemd service ($SERVICE)"
cat > "$SERVICE_FILE" <<UNITEOF
[Unit]
Description=Miracle VM1 - Discord virtual machine bot
After=network-online.target docker.service
Wants=network-online.target docker.service

[Service]
Type=simple
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
ExecStart=$VENV/bin/python $APP_DIR/bot.py
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
UNITEOF

systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null 2>&1 || true
systemctl restart "$SERVICE"
sleep 3

printf '\n'
say "Installed. Commands you will want:"
printf '   systemctl status %s      # is it running?\n' "$SERVICE"
printf '   journalctl -u %s -f      # live logs\n' "$SERVICE"
printf '   systemctl restart %s     # after editing .env\n\n' "$SERVICE"

if systemctl is-active --quiet "$SERVICE"; then
    say "Bot started - showing logs (Ctrl+C to leave, the bot keeps running)"
    exec journalctl -u "$SERVICE" -n 40 -f
else
    warn "The service is not running. Logs:"
    journalctl -u "$SERVICE" -n 40 --no-pager || true
    exit 1
fi
