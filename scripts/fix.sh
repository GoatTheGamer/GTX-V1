#!/usr/bin/env bash
# ===========================================================================
#  Miracle VM1 - fix.sh
#
#  One command that repairs sshx / tmate inside your VPS containers.
#  Run it on the Docker HOST (the machine running the bot), not inside a VPS.
#
#    ./scripts/fix.sh                  # install sshx + tmate in every VPS
#    ./scripts/fix.sh --live           # install, then start sshx + tmate and
#                                      # print their links
#    ./scripts/fix.sh --live gtx-abc-1234
#                                      # same, but only for named containers
#    ./scripts/fix.sh --rebuild        # rebuild + restart the bot container too
#    ./scripts/fix.sh --list           # show the VPS containers it can see
#
#  The heavy lifting is done by bootstrap-vps.sh, which is streamed into each
#  container, so nothing has to be installed on the host.
# ===========================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BOOTSTRAP="${SCRIPT_DIR}/bootstrap-vps.sh"
ACTION="install"
REBUILD=0
LIST_ONLY=0
TARGETS=()

usage() {
    sed -n '2,22p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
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
        *) TARGETS+=("$arg") ;;
    esac
done

if ! command -v docker >/dev/null 2>&1; then
    echo "error: the docker CLI is not installed on this machine." >&2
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

find_containers() {
    # Prefer the bot's label, fall back to anything named gtx-*.
    local labeled
    labeled="$(docker ps -a --filter "label=miracle.vps=1" --format '{{.Names}}' || true)"
    if [ -n "$labeled" ]; then
        printf '%s\n' "$labeled"
        return
    fi
    docker ps -a --format '{{.Names}}' | grep -E '^gtx-' || true
}

if [ "${#TARGETS[@]}" -gt 0 ]; then
    CONTAINERS=("${TARGETS[@]}")
else
    mapfile -t CONTAINERS < <(find_containers)
fi

if [ "${#CONTAINERS[@]}" -eq 0 ]; then
    echo "No VPS containers found. Deploy one with '>create' first."
    [ "$REBUILD" -eq 1 ] || exit 0
fi

if [ "$LIST_ONLY" -eq 1 ]; then
    printf 'VPS containers:\n'
    for name in "${CONTAINERS[@]}"; do
        state="$(docker inspect -f '{{.State.Status}}' "$name" 2>/dev/null || echo missing)"
        printf '  %-32s %s\n' "$name" "$state"
    done
    exit 0
fi

echo "Miracle VM1 repair - action: ${ACTION}"
echo "Using bootstrap: ${BOOTSTRAP}"
echo

FAILED=0
for name in "${CONTAINERS[@]}"; do
    state="$(docker inspect -f '{{.State.Status}}' "$name" 2>/dev/null || echo missing)"
    if [ "$state" != "running" ]; then
        echo "== ${name}: ${state}, starting it first"
        docker start "$name" >/dev/null 2>&1 || {
            echo "   could not start ${name}, skipping"
            FAILED=1
            continue
        }
        sleep 3
    fi

    echo "== ${name}"
    output="$(docker exec -i -e MIRACLE_ACTION="$ACTION" "$name" sh -s < "$BOOTSTRAP" 2>&1 || true)"
    printf '%s\n' "$output" | while IFS= read -r line; do
        case "$line" in
            MIRACLE_SSHX_URL=*) printf '   sshx  : %s\n' "${line#*=}" ;;
            MIRACLE_TMATE_SSH=*) printf '   tmate : %s\n' "${line#*=}" ;;
            MIRACLE_TMATE_WEB=*) printf '   web   : %s\n' "${line#*=}" ;;
            MIRACLE_TMATE_WEB_RO=*) printf '   read  : %s\n' "${line#*=}" ;;
            MIRACLE_SSHX_BIN=*) printf '   sshx binary : %s\n' "${line#*=}" ;;
            MIRACLE_SSHX_ERROR=*) printf '   sshx error  : %s\n' "${line#*=}" ;;
            MIRACLE_TMATE_ERROR=*) printf '   tmate error : %s\n' "${line#*=}" ;;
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
    (cd "${SCRIPT_DIR}/.." && docker compose up -d --build)
fi

if [ "$FAILED" -eq 1 ]; then
    echo "Finished with problems. Check the errors above."
    exit 1
fi

echo "All done. In Discord run '>sshx' or press the SSHX button to get a fresh link."
