#!/bin/sh
# Miracle VM1 - requirements + start, in one small script.
#
#   sudo ./scripts/reqs.sh                 # install everything, then start the bot
#   sudo ./scripts/reqs.sh --skip-images   # do not build the OS images now
#   sudo ./scripts/reqs.sh --no-start      # install only, do not start the bot
#   sudo ./scripts/reqs.sh --keep-env      # never ask questions, reuse .env
#
# It installs: python3 + venv + pip, docker (and starts it), the KVM module,
# every line of requirements.txt, the official OS images, and then runs the bot
# as a systemd service (or with nohup when there is no systemd).
#
# Non-interactive: export MIRACLE_YES=1 MIRACLE_TOKEN=... MIRACLE_OWNER=...

set -eu

SERVICE="miracle"
APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
ENV_FILE="$APP_DIR/.env"
VENV="$APP_DIR/.venv"
SERVICE_FILE="/etc/systemd/system/$SERVICE.service"
LOG="/tmp/miracle-reqs.log"
SKIP_IMAGES=0
NO_START=0
KEEP_ENV=0

: > "$LOG" 2>/dev/null || true

C_RESET=$(printf '\033[0m')
C_CYAN=$(printf '\033[1;36m')
C_GOLD=$(printf '\033[1;33m')
C_GREEN=$(printf '\033[1;32m')
C_RED=$(printf '\033[1;31m')
C_DIM=$(printf '\033[2m')

say()  { printf '%s==>%s %s\n' "$C_CYAN" "$C_RESET" "$1"; }
warn() { printf '%s[!]%s %s\n' "$C_GOLD" "$C_RESET" "$1"; }
ok()   { printf '%s[ok]%s %s\n' "$C_GREEN" "$C_RESET" "$1"; }
die()  { printf '%s[x]%s %s\n' "$C_RED" "$C_RESET" "$1" >&2; exit 1; }

banner() {
    printf '\n%s' "$C_CYAN"
    cat <<'BANNER'
   ███╗   ███╗██╗██████╗  █████╗  ██████╗██╗     ███████╗
   ████╗ ████║██║██╔══██╗██╔══██╗██╔════╝██║     ██╔════╝
   ██╔████╔██║██║██████╔╝███████║██║     ██║     █████╗
   ██║╚██╔╝██║██║██╔══██╗██╔══██║██║     ██║     ██╔══╝
   ██║ ╚═╝ ██║██║██║  ██║██║  ██║╚██████╗███████╗███████╗
   ╚═╝     ╚═╝╚═╝╚═╝  ╚═╝╚═╝  ╚═╝ ╚═════╝╚══════╝╚══════╝
BANNER
    printf '%s' "$C_RESET"
    printf '%s   ────────────────────────────────────────────────────────%s\n' "$C_DIM" "$C_RESET"
    printf '   %srequirements%s · python · docker · kvm · images · start\n' "$C_GOLD" "$C_RESET"
    printf '%s   one script, every dependency, then the bot runs%s\n' "$C_DIM" "$C_RESET"
    printf '%s   ────────────────────────────────────────────────────────%s\n\n' "$C_DIM" "$C_RESET"
}

spin() {
    label=$1
    shift
    if [ ! -t 1 ]; then
        say "$label"
        "$@" >>"$LOG" 2>&1
        return $?
    fi
    "$@" >>"$LOG" 2>&1 &
    child=$!
    set -- '⠋' '⠙' '⠹' '⠸' '⠼' '⠴' '⠦' '⠧' '⠇' '⠏'
    frame=1
    while kill -0 "$child" 2>/dev/null; do
        eval "glyph=\${$frame}"
        printf '\r%s%s%s %s%s\033[K' "$C_CYAN" "$glyph" "$C_RESET" "$label" "$C_DIM"
        frame=$((frame % 10 + 1))
        sleep 1
    done
    if wait "$child"; then
        printf '\r%s[ok]%s %s\033[K\n' "$C_GREEN" "$C_RESET" "$label"
        return 0
    fi
    printf '\r%s[x]%s %s\033[K\n' "$C_RED" "$C_RESET" "$label"
    return 1
}

for arg in "$@"; do
    case "$arg" in
        --skip-images) SKIP_IMAGES=1 ;;
        --no-start)    NO_START=1 ;;
        --keep-env)    KEEP_ENV=1 ;;
        -h|--help)
            printf 'Usage: sudo ./scripts/reqs.sh [options]\n'
            printf '  --skip-images   do not build the official OS images\n'
            printf '  --no-start      install everything, do not start the bot\n'
            printf '  --keep-env      keep the current .env, do not ask questions\n'
            exit 0
            ;;
        *) die "Unknown option: $arg (try --help)" ;;
    esac
done

banner
[ "$(id -u)" -eq 0 ] || die "Run this as root:  sudo ./scripts/reqs.sh"
[ -f "$APP_DIR/bot.py" ] || die "bot.py not found in $APP_DIR - run this from the GTX-V1 folder."
[ -f "$APP_DIR/requirements.txt" ] || die "requirements.txt not found in $APP_DIR"
printf '   folder %s\n\n' "$APP_DIR"

# ---------------------------------------------------------------------------
# 1. System packages
# ---------------------------------------------------------------------------
say "1/6 · system packages"
pkg_install() {
    if command -v apt-get >/dev/null 2>&1; then
        DEBIAN_FRONTEND=noninteractive apt-get update -qq
        DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
            python3 python3-venv python3-pip curl ca-certificates tar gzip \
            xz-utils unzip procps
    elif command -v dnf >/dev/null 2>&1; then
        dnf install -y python3 python3-pip curl ca-certificates tar gzip xz unzip procps-ng
    elif command -v pacman >/dev/null 2>&1; then
        pacman -Sy --noconfirm python python-pip curl ca-certificates tar gzip xz unzip procps-ng
    else
        warn "Unknown package manager - make sure python3, venv, pip and curl exist"
    fi
}
spin "installing python, curl and the rest" pkg_install || \
    warn "The package step reported a problem - see $LOG"
command -v python3 >/dev/null 2>&1 || die "python3 is still missing."
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
    || die "Python 3.10 or newer is required - found $(python3 -V 2>&1)"
ok "python $(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])')"

# ---------------------------------------------------------------------------
# 2. Docker
# ---------------------------------------------------------------------------
say "2/6 · docker engine"
if ! command -v docker >/dev/null 2>&1; then
    docker_install() {
        curl -fsSL https://get.docker.com -o /tmp/miracle-get-docker.sh
        sh /tmp/miracle-get-docker.sh
        rm -f /tmp/miracle-get-docker.sh
    }
    spin "installing docker" docker_install || \
        warn "Docker's install script failed - trying the distribution package"
    if ! command -v docker >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
        spin "installing docker.io" env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io || true
    fi
fi
command -v docker >/dev/null 2>&1 || die "Docker is not installed."
if command -v systemctl >/dev/null 2>&1; then
    systemctl enable --now docker >>"$LOG" 2>&1 || warn "Could not enable the Docker service"
fi
waited=0
while [ "$waited" -lt 20 ]; do
    docker info >/dev/null 2>&1 && break
    sleep 2
    waited=$((waited + 2))
done
docker info >/dev/null 2>&1 || die "The Docker daemon is not answering. Start it: systemctl start docker"
ok "docker $(docker version --format '{{.Server.Version}}' 2>/dev/null || echo unknown)"

# ---------------------------------------------------------------------------
# 3. KVM
# ---------------------------------------------------------------------------
say "3/6 · hardware virtualisation"
if [ ! -e /dev/kvm ]; then
    modprobe kvm >>"$LOG" 2>&1 || true
    if grep -qE 'vmx|svm' /proc/cpuinfo 2>/dev/null; then
        modprobe kvm_intel >>"$LOG" 2>&1 || modprobe kvm_amd >>"$LOG" 2>&1 || true
    fi
fi
if [ -e /dev/kvm ]; then
    ok "/dev/kvm present - machines boot with hardware acceleration"
else
    warn "/dev/kvm is missing. Enable virtualisation (or nested KVM) on the host."
fi

# ---------------------------------------------------------------------------
# 4. Python environment + requirements
# ---------------------------------------------------------------------------
say "4/6 · python requirements"
if [ ! -x "$VENV/bin/python" ]; then
    rm -rf "$VENV"
    python3 -m venv "$VENV" || die "python3 -m venv failed (install python3-venv)"
fi
"$VENV/bin/python" -m pip install --quiet --upgrade pip >>"$LOG" 2>&1 || \
    warn "Could not upgrade pip, continuing with the bundled one"
pip_install() {
    "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check \
        -r "$APP_DIR/requirements.txt"
}
spin "installing discord.py, aiohttp, paramiko" pip_install || \
    die "pip could not install the requirements - see $LOG"
"$VENV/bin/python" -c 'import discord, aiohttp, dotenv, paramiko' \
    || die "The dependencies are installed but do not import - rerun this script"
ok "every python dependency imports"
mkdir -p "$APP_DIR/data"
chmod 700 "$APP_DIR/data" 2>/dev/null || true

# ---------------------------------------------------------------------------
# 5. Official OS images + settings
# ---------------------------------------------------------------------------
say "5/6 · images and settings"
if [ "$SKIP_IMAGES" -eq 1 ]; then
    warn "Skipped (--skip-images). Build them before deploying:  sudo ./scripts/build-images.sh"
elif docker image inspect miracle/official-debian13 >/dev/null 2>&1; then
    ok "miracle/official-debian13 is already built"
else
    printf '   %sThis downloads the official cloud images (a few GB).%s\n' "$C_DIM" "$C_RESET"
    if spin "building the official images" sh "$APP_DIR/scripts/build-images.sh"; then
        ok "official images ready"
    else
        warn "The image build failed - retry with:  sudo ./scripts/build-images.sh"
    fi
fi

if [ "$KEEP_ENV" -eq 1 ] && [ -f "$ENV_FILE" ]; then
    ok "keeping the existing $ENV_FILE"
elif [ -f "$ENV_FILE" ] && [ -n "${MIRACLE_YES:-}" ]; then
    ok "keeping the existing $ENV_FILE"
else
    sh "$APP_DIR/scripts/setup-env.sh" || die "The settings step failed - nothing was started."
fi
[ -s "$ENV_FILE" ] || die "$ENV_FILE is missing or empty."
chmod 600 "$ENV_FILE"
grep -q '^DISCORD_TOKEN=.\+' "$ENV_FILE" || die "DISCORD_TOKEN is empty in $ENV_FILE"
grep -q '^BOT_OWNER_ID=.\+' "$ENV_FILE" || die "BOT_OWNER_ID is empty in $ENV_FILE"

if [ "$NO_START" -eq 1 ]; then
    ok "every requirement is installed (--no-start)"
    printf '\nStart it with:\n   cd %s\n   .venv/bin/python bot.py\n\n' "$APP_DIR"
    exit 0
fi

# ---------------------------------------------------------------------------
# 6. Start the bot
# ---------------------------------------------------------------------------
say "6/6 · starting the bot"
HAS_SYSTEMD=0
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    HAS_SYSTEMD=1
fi

if [ "$HAS_SYSTEMD" -eq 0 ]; then
    warn "systemd is not available - starting with nohup instead"
    cd "$APP_DIR"
    if pgrep -f "$APP_DIR/bot.py" >/dev/null 2>&1; then
        pkill -f "$APP_DIR/bot.py" 2>/dev/null || true
        sleep 2
    fi
    nohup "$VENV/bin/python" "$APP_DIR/bot.py" >"$APP_DIR/miracle.log" 2>&1 &
    sleep 3
    if pgrep -f "$APP_DIR/bot.py" >/dev/null 2>&1; then
        ok "bot running in the background"
        printf '   logs   tail -f %s/miracle.log\n' "$APP_DIR"
    else
        die "The bot exited at once - see $APP_DIR/miracle.log"
    fi
    printf '\n'
    exit 0
fi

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
ok "service $SERVICE started"

tries=0
online=0
while [ "$tries" -lt 15 ]; do
    sleep 2
    tries=$((tries + 1))
    if journalctl -u "$SERVICE" --no-pager -n 80 2>/dev/null | grep -q "Miracle VM1 online"; then
        online=1
        break
    fi
    systemctl is-active --quiet "$SERVICE" || break
done

printf '\n'
if [ "$online" -eq 1 ]; then
    ok "bot is online in Discord - try >help and >create @user"
else
    warn "the service runs but has not printed 'online' yet - check the logs below"
fi
printf '   status   systemctl status %s\n' "$SERVICE"
printf '   logs     journalctl -u %s -f     (or >logs all in Discord)\n' "$SERVICE"
printf '   restart  systemctl restart %s      (after editing .env)\n\n' "$SERVICE"
journalctl -u "$SERVICE" -n 20 --no-pager || true
