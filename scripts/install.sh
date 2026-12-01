#!/bin/sh
# ===========================================================================
#  Miracle VM1 - install.sh
#
#  One-shot host setup: QEMU/KVM, Python, the bot's dependencies, storage
#  folders and a background service (OpenRC on Alpine, systemd elsewhere).
#
#    sudo ./scripts/install.sh
#    sudo ./scripts/install.sh --no-service    # dependencies only
#    sudo ./scripts/install.sh --no-deps       # venv + service only
#
#  POSIX sh, works on Alpine (busybox ash), Debian/Ubuntu, Fedora and Arch.
# ===========================================================================
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
SERVICE=miracle-vm1
INIT=miracle
VM_DIR_DEFAULT=/var/lib/miracle/vms
IMAGE_DIR_DEFAULT=/var/lib/miracle/images

DEPS=1
SERVICE_ON=1

while [ "$#" -gt 0 ]; do
    case "$1" in
        -h | --help)
            sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        --no-service) SERVICE_ON=0 ;;
        --no-deps) DEPS=0 ;;
        *) printf 'unknown option: %s\n' "$1" >&2; exit 1 ;;
    esac
    shift
done

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[ -f "$ROOT/bot.py" ] || die "bot.py not found - run this from the GTX-V1 folder"

SUDO=""
if [ "$(id -u)" -ne 0 ]; then
    if command -v sudo >/dev/null 2>&1; then
        SUDO="sudo"
    else
        warn "not root and no sudo: system packages and the service will be skipped"
    fi
fi

# --------------------------------------------------------------- dependencies
install_deps() {
    if [ "$(id -u)" -ne 0 ] && [ -z "$SUDO" ]; then
        warn "skipping system packages: run this script as root (sudo)"
        return 0
    fi
    step "Installing QEMU, xorriso and Python"
    if command -v apk >/dev/null 2>&1; then
        $SUDO apk add --no-cache python3 py3-pip py3-virtualenv \
            qemu-system-x86_64 qemu-img xorriso ca-certificates
    elif command -v apt-get >/dev/null 2>&1; then
        $SUDO apt-get update
        $SUDO apt-get install -y python3 python3-venv python3-pip \
            qemu-system-x86 qemu-utils xorriso ca-certificates
    elif command -v dnf >/dev/null 2>&1; then
        $SUDO dnf install -y python3 python3-pip qemu-kvm qemu-img xorriso ca-certificates
    elif command -v pacman >/dev/null 2>&1; then
        $SUDO pacman -Sy --noconfirm python python-pip qemu-base xorriso ca-certificates
    else
        die "unknown package manager - install python3, qemu-system-x86_64, qemu-img and xorriso yourself"
    fi
}

# ------------------------------------------------------------------ python env
setup_venv() {
    step "Creating the Python environment"
    command -v python3 >/dev/null 2>&1 || die "python3 is missing"
    if [ ! -x "$ROOT/.venv/bin/python" ]; then
        python3 -m venv "$ROOT/.venv"
    fi
    "$ROOT/.venv/bin/python" -m pip install --upgrade pip >/dev/null 2>&1 || true
    "$ROOT/.venv/bin/python" -m pip install -r "$ROOT/requirements.txt"
    say "  venv: $ROOT/.venv"
}

# -------------------------------------------------------------------- storage
setup_dirs() {
    step "Preparing machine storage"
    VM_DIR=$(sed -n 's/^VM_DIR=//p' "$ROOT/.env" 2>/dev/null | tail -n 1)
    IMAGE_DIR=$(sed -n 's/^IMAGE_DIR=//p' "$ROOT/.env" 2>/dev/null | tail -n 1)
    VM_DIR=${VM_DIR:-$VM_DIR_DEFAULT}
    IMAGE_DIR=${IMAGE_DIR:-$IMAGE_DIR_DEFAULT}
    $SUDO mkdir -p "$VM_DIR" "$IMAGE_DIR"
    say "  disks : $VM_DIR"
    say "  images: $IMAGE_DIR"
}

# -------------------------------------------------------------------- service
install_service() {
    step "Installing the background service"
    if command -v rc-service >/dev/null 2>&1 || [ -d /run/openrc ]; then
        cat > /tmp/$INIT.initd <<EOF
#!/sbin/openrc-run
name="$SERVICE"
description="Miracle VM1 Discord bot (QEMU/KVM)"
command="$ROOT/.venv/bin/python"
command_args="$ROOT/bot.py"
command_background=true
directory="$ROOT"
pidfile="/run/\${RC_SVCNAME}.pid"
output_log="/var/log/$SERVICE.log"
error_log="/var/log/$SERVICE.log"
depend() {
    need net
    after firewall
}
EOF
        $SUDO install -m 0755 /tmp/$INIT.initd "/etc/init.d/$INIT"
        $SUDO rc-update add "$INIT" default >/dev/null 2>&1 || true
        $SUDO rc-service "$INIT" restart >/dev/null 2>&1 || $SUDO rc-service "$INIT" start || true
        say "  OpenRC service: /etc/init.d/$INIT"
    elif command -v systemctl >/dev/null 2>&1; then
        cat > /tmp/$SERVICE.service <<EOF
[Unit]
Description=Miracle VM1 Discord bot (QEMU/KVM)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$ROOT
ExecStart=$ROOT/.venv/bin/python $ROOT/bot.py
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF
        $SUDO install -m 0644 /tmp/$SERVICE.service "/etc/systemd/system/$SERVICE.service"
        $SUDO systemctl daemon-reload
        $SUDO systemctl enable --now "$SERVICE" >/dev/null 2>&1 || true
        $SUDO systemctl restart "$SERVICE" || true
        say "  systemd service: $SERVICE"
    else
        warn "no OpenRC or systemd here. Start the bot with:"
        warn "  cd $ROOT && ./.venv/bin/python bot.py"
    fi
}

# ----------------------------------------------------------------------- main
say "Miracle VM1 installer"
say "folder: $ROOT"

[ "$DEPS" -eq 1 ] && install_deps
setup_venv

if [ ! -f "$ROOT/.env" ]; then
    cp "$ROOT/.env.example" "$ROOT/.env"
    chmod 600 "$ROOT/.env"
    warn ".env created from .env.example - set DISCORD_TOKEN, BOT_OWNER_ID and PUBLIC_HOST"
fi
setup_dirs

step "Checking the host"
if [ -e /dev/kvm ]; then
    say "  /dev/kvm       : present (hardware virtualisation available)"
else
    warn "/dev/kvm is missing - machines cannot boot with accel=kvm."
    warn "Enable VT-x/AMD-V (or nested virtualisation) and reload kvm_intel/kvm_amd."
fi
for bin in qemu-system-x86_64 qemu-img xorriso; do
    if command -v "$bin" >/dev/null 2>&1; then say "  $bin : OK"; else warn "  $bin : MISSING"; fi
done

[ "$SERVICE_ON" -eq 1 ] && install_service

step "Done"
say "1. edit  $ROOT/.env"
say "2. start: sudo rc-service $INIT restart   (Alpine)"
say "         sudo systemctl restart $SERVICE  (systemd)"
say "3. in Discord: >ping, then >create @user"
