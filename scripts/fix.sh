#!/bin/sh
# ===========================================================================
#  Miracle VM1 - fix.sh
#
#  Host-side repair tool for the VMs the bot manages.
#
#    ./scripts/fix.sh --list              # every VM, its ports and its state
#    ./scripts/fix.sh --tunnel            # rebuild every console tunnel
#    ./scripts/fix.sh --tunnel <name>     # rebuild one console tunnel
#    ./scripts/fix.sh --logs <name>       # last 40 lines of the container log
#    ./scripts/fix.sh --rebuild           # rebuild + restart the bot itself
#
#  Works on Alpine (busybox ash), Debian/Ubuntu, Fedora and Arch - POSIX sh.
# ===========================================================================
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
BOT_NAME="miracle-vm1"
TUNNEL_SCRIPT="$SCRIPT_DIR/vnc-tunnel.sh"

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

usage() {
    sed -n '3,15p' "$0" | sed 's/^# \{0,1\}//'
    exit "${1:-0}"
}

[ -f "$TUNNEL_SCRIPT" ] || die "scripts/vnc-tunnel.sh is missing next to this script"

compose() {
    if docker compose version >/dev/null 2>&1; then
        docker compose -f "$ROOT/docker-compose.yml" "$@"
    elif command -v docker-compose >/dev/null 2>&1; then
        docker-compose -f "$ROOT/docker-compose.yml" "$@"
    else
        die "docker compose is not installed (Alpine: apk add docker-cli-compose)"
    fi
}

vms() {
    docker ps -a --filter 'label=miracle.vps=1' --format '{{.Names}}'
}

state_of() {
    docker inspect -f '{{.State.Status}}' "$1" 2>/dev/null || echo missing
}

port_of() {
    # port_of <container> <container-port>
    docker inspect -f "{{with index .NetworkSettings.Ports \"$2/tcp\"}}{{(index . 0).HostPort}}{{end}}" \
        "$1" 2>/dev/null || true
}

list_vms() {
    step "Managed VMs"
    found=0
    for name in $(vms); do
        found=1
        state=$(state_of "$name")
        ssh=$(port_of "$name" 2222)
        vnc=$(port_of "$name" 6080)
        web=$(port_of "$name" 8006)
        say "  $name"
        say "    state : $state"
        say "    ports : ssh ${ssh:-?} / vnc ${vnc:-?} / web ${web:-?}"
    done
    [ "$found" -eq 1 ] || say "  (no VMs deployed yet)"
}

tunnel_one() {
    name=$1
    [ "$(state_of "$name")" = "running" ] || { warn "$name is not running, skipped"; return 0; }
    step "Console tunnel for $name"
    docker exec "$name" /bin/sh -c "$(cat "$TUNNEL_SCRIPT")" miracle-vnc 6080 2>/dev/null \
        | grep 'MIRACLE_VNC_URL=' \
        || warn "no link came back from $name"
}

tunnel_all() {
    if [ "$#" -gt 0 ]; then
        tunnel_one "$1"
        return 0
    fi
    for name in $(vms); do
        tunnel_one "$name"
    done
}

case "${1:-}" in
    "" | -h | --help) usage 0 ;;
    --list | list) list_vms ;;
    --tunnel | tunnel)
        shift
        tunnel_all "$@"
        ;;
    --logs | logs)
        shift
        [ "$#" -ge 1 ] || die "usage: ./scripts/fix.sh --logs <name>"
        docker logs --tail=40 "$1" 2>&1
        ;;
    --rebuild | rebuild)
        step "Rebuilding $BOT_NAME"
        compose up -d --build
        ;;
    *)
        die "unknown option: $1 (try --help)"
        ;;
esac
