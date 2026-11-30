#!/bin/sh
# ===========================================================================
#  Miracle VM1 - fix.sh
#
#  One command that repairs sshx inside your VPS containers.
#  Run it on the Docker HOST (the machine running the bot), not inside a VPS.
#  Works on Alpine (busybox ash), Debian/Ubuntu, Fedora and Arch.
#
#    ./scripts/fix.sh                  # install sshx in every VPS
#    ./scripts/fix.sh --live           # install, then start sshx + print links
#    ./scripts/fix.sh --live gtx-abc-1234
#                                      # same, but only for named containers
#    ./scripts/fix.sh --rebuild        # rebuild + restart the bot container too
#    ./scripts/fix.sh --list           # show the VPS containers it can see
#
#  Alpine prerequisites:
#    apk add docker docker-cli-compose
#    rc-update add docker default && rc-service docker start
# ===========================================================================
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BOOTSTRAP="${SCRIPT_DIR}/bootstrap-vps.sh"
ACTION="install"
REBUILD=0
LIST_ONLY=0
TARGETS=""

usage() {
    sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
    exit "${1:-0}"
}

for arg in "$@"; do
    case "$arg" in
        -h | --help) usage 0 ;;
        --live | --start) ACTION="all" ;;
        --install) ACTION="install" ;;
        --rebuild) REBUILD=1 ;;
        --list) LIST_ONLY=1 ;;
        -*) echo "unknown option: $arg" >&2; usage 1 ;;
        *) TARGETS="$TARGETS $arg" ;;
    esac
done

if ! command -v docker >/dev/null 2>&1; then
    echo "error: the docker CLI is not installed on this machine." >&2
    echo "       Alpine: apk add docker docker-cli-compose" >&2
    exit 1
fi

if ! docker info >/dev/null 2>&1; then
    echo "error: cannot talk to the Docker daemon (try: sudo ./scripts/fix.sh)" >&2
    exit 1
fi

if [ ! -f "$BOOTSTRAP" ]; then
    echo "error: ${BOOTSTRAP} is missing. Run this script from the GTX-V1 folder." >&2
    exit 1
fi

# Prefer the bot's label, fall back to anything named gtx-*.
find_containers() {
    labeled=$(docker ps -a --filter "label=miracle.vps=1" --format '{{.Names}}' 2>/dev/null || true)
    if [ -n "$labeled" ]; then
        printf '%s\n' "$labeled"
    else
        docker ps -a --format '{{.Names}}' 2>/dev/null | grep -E '^gtx-' || true
    fi
}

if [ -n "$TARGETS" ]; then
    CONTAINERS="$TARGETS"
else
    CONTAINERS=$(find_containers)
fi

if [ -z "$CONTAINERS" ]; then
    echo "No VPS containers found. Deploy one with '>create' first."
    [ "$REBUILD" -eq 1 ] || exit 0
fi

if [ "$LIST_ONLY" -eq 1 ]; then
    echo "VPS containers:"
    for name in $CONTAINERS; do
        state=$(docker inspect -f '{{.State.Status}}' "$name" 2>/dev/null || echo missing)
        printf '  %-32s %s\n' "$name" "$state"
    done
    exit 0
fi

echo "Miracle VM1 repair - action: ${ACTION}"
echo "Using bootstrap: ${BOOTSTRAP}"
echo

FAILED=0
for name in $CONTAINERS; do
    state=$(docker inspect -f '{{.State.Status}}' "$name" 2>/dev/null || echo missing)
    if [ "$state" != "running" ]; then
        echo "== ${name}: ${state}, starting it first"
        if ! docker start "$name" >/dev/null 2>&1; then
            echo "   could not start ${name}, skipping"
            FAILED=1
            continue
        fi
        sleep 3
    fi

    echo "== ${name}"
    output=$(docker exec -i -e MIRACLE_ACTION="$ACTION" "$name" sh -s <"$BOOTSTRAP" 2>&1 || true)
    printf '%s\n' "$output" | while IFS= read -r line; do
        case "$line" in
            MIRACLE_SSHX_URL=*) printf '   sshx       : %s\n' "${line#*=}" ;;
            MIRACLE_SSHX_BIN=*) printf '   sshx binary: %s\n' "${line#*=}" ;;
            MIRACLE_SSHX_ERROR=*) printf '   sshx error : %s\n' "${line#*=}" ;;
            MIRACLE_TIME=*) ;;
            *) ;;
        esac
    done

    if printf '%s' "$output" | grep -q 'MIRACLE_DONE=1'; then
        printf '   done\n\n'
    else
        printf '   FAILED (container shell did not run the bootstrap)\n\n'
        FAILED=1
    fi
done

if [ "$REBUILD" -eq 1 ]; then
    echo "== rebuilding the bot container"
    if docker compose version >/dev/null 2>&1; then
        (cd "${SCRIPT_DIR}/.." && docker compose up -d --build)
    else
        (cd "${SCRIPT_DIR}/.." && docker-compose up -d --build)
    fi
fi

if [ "$FAILED" -eq 1 ]; then
    echo "Finished with problems. Check the errors above."
    exit 1
fi

echo "All done. In Discord run '>sshx' or press the SSHX button to get a fresh link."
