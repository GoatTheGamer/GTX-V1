#!/bin/sh
# Refresh dependencies and restart the bot.
#   sudo ./scripts/update.sh

set -eu

SERVICE="miracle"
APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
VENV="$APP_DIR/.venv"

say() { printf '\033[1;36m==>\033[0m %s\n' "$1"; }
die() { printf '\033[1;31m[x]\033[0m %s\n' "$1" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Run this as root:  sudo ./scripts/update.sh"
[ -d "$VENV" ] || die "No virtualenv found - run sudo ./scripts/install.sh first"

say "Updating Python dependencies"
"$VENV/bin/pip" install --quiet --upgrade pip >/dev/null 2>&1 || true
"$VENV/bin/pip" install --quiet -r "$APP_DIR/requirements.txt" || die "pip install failed"

# 4.x used QEMU directly; 5.x runs containers.  Old leftovers are harmless but
# this makes sure one stale module cannot shadow the new engine.
if [ -f "$APP_DIR/core/qemu_manager.py" ]; then
    say "Removing the old QEMU-only engine"
    rm -f "$APP_DIR/core/qemu_manager.py"
fi
rm -rf "$APP_DIR/core/__pycache__" "$APP_DIR/cogs/__pycache__" "$APP_DIR/__pycache__"

say "Checking Docker and KVM"
if ! docker info >/dev/null 2>&1; then
    die "The Docker daemon is not running. Try: systemctl start docker"
fi
[ -e /dev/kvm ] || printf '\033[1;33m[!]\033[0m /dev/kvm is missing - machines will be slow\n'

say "Restarting $SERVICE"
systemctl restart "$SERVICE"
sleep 3

if systemctl is-active --quiet "$SERVICE"; then
    say "Updated. Live logs (Ctrl+C to leave):"
    exec journalctl -u "$SERVICE" -n 25 -f
fi

printf '\033[1;31m[x]\033[0m The service failed to start:\n'
journalctl -u "$SERVICE" -n 40 --no-pager || true
exit 1
