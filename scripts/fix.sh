#!/bin/sh
# ===========================================================================
#  Miracle VM1 - fix.sh
#
#  Host-side tool for the QEMU machines the bot manages.
#
#    ./scripts/fix.sh --list                 # every machine, pid and disk
#    ./scripts/fix.sh --console <name>       # last 40 lines of the guest console
#    ./scripts/fix.sh --stop <name>          # kill one machine's QEMU process
#    ./scripts/fix.sh --diagnose             # qemu / kvm / xorriso / folders
#    ./scripts/fix.sh --restart              # restart the bot service
#    ./scripts/fix.sh --rebuild              # reinstall deps, then restart
#
#  Works on Alpine (busybox ash), Debian/Ubuntu, Fedora and Arch - POSIX sh.
# ===========================================================================
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
SERVICE=miracle-vm1
INIT=miracle

VM_DIR=${VM_DIR:-}
if [ -z "$VM_DIR" ] && [ -f "$ROOT/.env" ]; then
    VM_DIR=$(sed -n 's/^VM_DIR=//p' "$ROOT/.env" | tail -n 1)
fi
VM_DIR=${VM_DIR:-/var/lib/miracle/vms}

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

usage() {
    sed -n '3,16p' "$0" | sed 's/^# \{0,1\}//'
    exit "${1:-0}"
}

restart_service() {
    if [ -f "/etc/init.d/$INIT" ] && command -v rc-service >/dev/null 2>&1; then
        $SUDO rc-service "$INIT" restart
    elif command -v systemctl >/dev/null 2>&1 && [ -f "/etc/systemd/system/$SERVICE.service" ]; then
        $SUDO systemctl restart "$SERVICE"
        $SUDO systemctl --no-pager --lines=15 status "$SERVICE" 2>&1 | sed -n '1,25p' || true
    else
        warn "no service installed - restart the bot by hand:"
        warn "  cd $ROOT && ./.venv/bin/python bot.py"
    fi
}

SUDO=""
if [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1; then
    SUDO="sudo"
fi

machine_state() {
    # machine_state <dir>
    pidfile="$1/qemu.pid"
    if [ ! -f "$pidfile" ]; then
        echo "off"
        return 0
    fi
    pid=$(cat "$pidfile" 2>/dev/null || true)
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        echo "running (pid $pid)"
    else
        echo "stopped (stale pid)"
    fi
}

list_machines() {
    step "Machines in $VM_DIR"
    found=0
    for dir in "$VM_DIR"/*/; do
        [ -d "$dir" ] || continue
        found=1
        name=$(basename "$dir")
        size=$(du -h "$dir/disk.qcow2" 2>/dev/null | cut -f1)
        say "  $name"
        say "    state : $(machine_state "$dir")"
        say "    disk  : ${size:-missing}"
    done
    [ "$found" -eq 1 ] || say "  (no machines deployed yet)"
}

diagnose() {
    step "Host check"
    for bin in qemu-system-x86_64 qemu-img xorriso cloud-init; do
        if command -v "$bin" >/dev/null 2>&1; then
            say "  $bin : OK"
        else
            say "  $bin : missing (cloud-init is optional)"
        fi
    done
    if [ -e /dev/kvm ]; then
        say "  /dev/kvm : present"
    else
        warn "  /dev/kvm : MISSING - KVM machines cannot boot"
    fi
    for dir in "$VM_DIR" "/var/lib/miracle/images"; do
        if [ -d "$dir" ] && [ -w "$dir" ]; then
            say "  $dir : writable"
        else
            warn "  $dir : missing or not writable"
        fi
    done
}

case "${1:-}" in
    "" | -h | --help) usage 0 ;;
    --list | list) list_machines ;;
    --console | console | --logs | logs)
        shift
        [ "$#" -ge 1 ] || die "usage: ./scripts/fix.sh --console <name>"
        [ -f "$VM_DIR/$1/console.log" ] || die "no console log for $1"
        say "==> console of $1 (last 40 lines)"
        tail -n 40 "$VM_DIR/$1/console.log"
        ;;
    --stop | stop)
        shift
        [ "$#" -ge 1 ] || die "usage: ./scripts/fix.sh --stop <name>"
        [ -f "$VM_DIR/$1/qemu.pid" ] || die "$1 not found"
        pid=$(cat "$VM_DIR/$1/qemu.pid")
        say "stopping $1 (pid $pid)"
        kill "$pid" 2>/dev/null || true
        sleep 1
        kill -9 "$pid" 2>/dev/null || true
        ;;
    --diagnose | diagnose | --check) diagnose ;;
    --restart | restart)
        step "Restarting the bot"
        restart_service
        ;;
    --rebuild | rebuild)
        step "Reinstalling dependencies"
        "$ROOT/scripts/install.sh" --no-service
        restart_service
        ;;
    *)
        die "unknown option: $1 (try --help)"
        ;;
esac
