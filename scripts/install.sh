#!/bin/sh
# Miracle VM1 - one-shot installer.
#
#   sudo ./scripts/install.sh              # everything: packages, venv, .env, service, logs
#   sudo ./scripts/install.sh --keep-env   # reuse the existing .env instead of asking
#   sudo ./scripts/install.sh --no-service # set everything up, don't touch systemd
#
# It installs Docker + Python, creates a virtualenv, asks for the Discord token
# and the rest of the settings (through scripts/setup-env.sh), registers the
# `miracle` systemd service, starts the bot and shows its live logs.
#
# Non-interactive: export MIRACLE_YES=1 MIRACLE_TOKEN=... MIRACLE_OWNER=...

set -eu

SERVICE="miracle"
APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
ENV_FILE="$APP_DIR/.env"
VENV="$APP_DIR/.venv"
SERVICE_FILE="/etc/systemd/system/$SERVICE.service"
KEEP_ENV=0
NO_SERVICE=0

say()  { printf '\033[1;36m==>\033[0m %s\n' "$1"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$1"; }
die()  { printf '\033[1;31m[x]\033[0m %s\n' "$1" >&2; exit 1; }

for arg in "$@"; do
    case "$arg" in
        --keep-env)   KEEP_ENV=1 ;;
        --no-service) NO_SERVICE=1 ;;
        -h|--help)
            printf 'Usage: sudo ./scripts/install.sh [--keep-env] [--no-service]\n'
            printf '  --keep-env     keep the current .env, do not ask questions\n'
            printf '  --no-service   do not register the systemd service\n'
            exit 0
            ;;
        *) die "Unknown option: $arg (try --help)" ;;
    esac
done

# ---------------------------------------------------------------------------
# 0. Sanity
# ---------------------------------------------------------------------------
[ "$(id -u)" -eq 0 ] || die "Run this as root:  sudo ./scripts/install.sh"
[ -f "$APP_DIR/bot.py" ] || die "bot.py not found in $APP_DIR - run this from the GTX-V1 folder."
[ -f "$APP_DIR/requirements.txt" ] || die "requirements.txt not found in $APP_DIR"

if [ ! -t 0 ] && [ -z "${MIRACLE_YES:-}" ]; then
    warn "stdin is not a terminal: the questions will use their defaults."
fi

say "Miracle VM1 installer"
printf '   folder %s\n\n' "$APP_DIR"

# ---------------------------------------------------------------------------
# 1. Packages
# ---------------------------------------------------------------------------
say "Installing packages (python, curl, certificates)"
if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq || warn "apt-get update reported a problem, continuing"
    apt-get install -y -qq python3 python3-venv python3-pip curl ca-certificates \
        >/dev/null || die "apt-get could not install python3 / python3-venv / curl"
elif command -v dnf >/dev/null 2>&1; then
    dnf install -y python3 python3-pip curl ca-certificates >/dev/null || die "dnf install failed"
elif command -v pacman >/dev/null 2>&1; then
    pacman -Sy --noconfirm python python-pip curl ca-certificates >/dev/null || die "pacman failed"
else
    warn "Unknown package manager - make sure python3, venv, pip and curl are installed"
fi

command -v python3 >/dev/null 2>&1 || die "python3 is still missing after the package step."
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
    || die "Python 3.10 or newer is required - found $(python3 -V 2>&1)"

# ---------------------------------------------------------------------------
# 2. Docker
# ---------------------------------------------------------------------------
if ! command -v docker >/dev/null 2>&1; then
    say "Installing Docker"
    if curl -fsSL https://get.docker.com -o /tmp/miracle-get-docker.sh 2>/dev/null; then
        sh /tmp/miracle-get-docker.sh >/dev/null 2>&1 || warn "Docker's install script failed"
        rm -f /tmp/miracle-get-docker.sh
    fi
    if ! command -v docker >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
        apt-get install -y -qq docker.io >/dev/null 2>&1 || true
    fi
fi
command -v docker >/dev/null 2>&1 || die "Docker is not installed. Install it, then run this again."

if command -v systemctl >/dev/null 2>&1; then
    systemctl enable --now docker >/dev/null 2>&1 || warn "Could not enable the Docker service"
fi

waited=0
while [ "$waited" -lt 15 ]; do
    if docker info >/dev/null 2>&1; then
        break
    fi
    sleep 2
    waited=$((waited + 2))
done
if docker info >/dev/null 2>&1; then
    say "Docker is answering ($(docker version --format '{{.Server.Version}}' 2>/dev/null || echo unknown))"
else
    die "The Docker daemon is not answering. Start it with: systemctl start docker"
fi

if [ -e /dev/kvm ]; then
    say "Hardware virtualisation available (/dev/kvm)"
else
    warn "/dev/kvm is missing - the machines will not boot until nested KVM is enabled."
fi

# ---------------------------------------------------------------------------
# 3. Python environment
# ---------------------------------------------------------------------------
say "Creating the Python environment"
if [ ! -x "$VENV/bin/python" ]; then
    rm -rf "$VENV"
    python3 -m venv "$VENV" || die "python3 -m venv failed (install python3-venv)"
fi
"$VENV/bin/python" -m pip install --quiet --upgrade pip >/dev/null 2>&1 || \
    warn "Could not upgrade pip, continuing with the bundled one"
"$VENV/bin/python" -m pip install --quiet -r "$APP_DIR/requirements.txt" || \
    die "pip could not install the requirements (check the network, then rerun)"
"$VENV/bin/python" -c 'import discord, dotenv, paramiko' \
    || die "The dependencies are installed but do not import - rerun this script"
say "Dependencies ready"

mkdir -p "$APP_DIR/data"
chmod 700 "$APP_DIR/data" 2>/dev/null || true

# ---------------------------------------------------------------------------
# 4. Settings
# ---------------------------------------------------------------------------
if [ "$KEEP_ENV" -eq 1 ] && [ -f "$ENV_FILE" ]; then
    say "Keeping the existing $ENV_FILE"
else
    say "Asking for the settings"
    printf '\n'
    sh "$APP_DIR/scripts/setup-env.sh" || die "The settings step failed - nothing was started."
fi
[ -s "$ENV_FILE" ] || die "$ENV_FILE is missing or empty."
chmod 600 "$ENV_FILE"
grep -q '^DISCORD_TOKEN=.\+' "$ENV_FILE" || die "DISCORD_TOKEN is empty in $ENV_FILE"
grep -q '^BOT_OWNER_ID=.\+' "$ENV_FILE" || die "BOT_OWNER_ID is empty in $ENV_FILE"

# ---------------------------------------------------------------------------
# 5. Service
# ---------------------------------------------------------------------------
HAS_SYSTEMD=0
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    HAS_SYSTEMD=1
fi

if [ "$NO_SERVICE" -eq 1 ] || [ "$HAS_SYSTEMD" -eq 0 ]; then
    warn "systemd is not available (or --no-service was used): the bot will not restart by itself."
    printf '\nStart it with:\n   cd %s\n   nohup .venv/bin/python bot.py > miracle.log 2>&1 &\n' "$APP_DIR"
    printf '   tail -f miracle.log\n\n'
    exit 0
fi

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
Environment=PYTHONUNBUFFERED=1
ExecStart=$VENV/bin/python $APP_DIR/bot.py
Restart=always
RestartSec=5
LimitNOFILE=65535
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
UNITEOF

systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null 2>&1 || warn "Could not enable $SERVICE"
systemctl restart "$SERVICE" || die "The service failed to start - see: journalctl -u $SERVICE -n 50"

printf '\n'
say "Waiting for the bot to come online"
online=0
tries=0
while [ "$tries" -lt 15 ]; do
    sleep 2
    tries=$((tries + 1))
    if journalctl -u "$SERVICE" --no-pager -n 80 2>/dev/null | grep -q "Miracle VM1 online"; then
        online=1
        break
    fi
    if ! systemctl is-active --quiet "$SERVICE"; then
        break
    fi
done

printf '\n'
if systemctl is-active --quiet "$SERVICE"; then
    say "Service is running"
    if [ "$online" -eq 1 ]; then
        say "Bot is online in Discord"
    else
        warn "The service runs but has not printed 'online' yet - the logs below will show why"
    fi
else
    warn "The service is not running. Last lines:"
fi

printf '\n   systemctl status %s      # is it running?\n' "$SERVICE"
printf '   journalctl -u %s -f      # live logs\n' "$SERVICE"
printf '   systemctl restart %s     # after editing .env\n\n' "$SERVICE"

journalctl -u "$SERVICE" -n 40 --no-pager || true

if [ -t 0 ]; then
    printf '\n'
    say "Showing live logs (Ctrl+C leaves them; the bot keeps running)"
    exec journalctl -u "$SERVICE" -f
fi
