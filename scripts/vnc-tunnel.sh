#!/bin/sh
# ===========================================================================
#  Miracle VM1 - VNC tunnel
#
#  Installs cloudflared inside the VM container and opens a Cloudflare quick
#  tunnel to the machine's own noVNC console, so the owner gets a public
#  https link for the screen without opening anything on the host firewall.
#
#  The bot streams this file into the container with:
#
#      docker exec <vps> /bin/sh -c "$(cat scripts/vnc-tunnel.sh)" miracle-vnc 6080
#
#  It always exits 0 and reports results as MIRACLE_KEY=value lines:
#
#      MIRACLE_VNC_URL=https://random-words.trycloudflare.com
#
#  POSIX sh only - the Alpine/Debian host shells both understand this.
# ===========================================================================
set -u

PORT="${MIRACLE_VNC_PORT:-${1:-6080}}"
URL="http://127.0.0.1:${PORT}"
LOG="${MIRACLE_VNC_LOG:-/tmp/miracle-vnc-tunnel.log}"
BIN="/usr/local/bin/cloudflared"
WAIT="${MIRACLE_TUNNEL_WAIT:-60}"

PATH="$PATH:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export PATH

mark() { printf 'MIRACLE_%s=%s\n' "$1" "$2"; }
note() { printf '[miracle] %s\n' "$*" >&2; }
have() { command -v "$1" >/dev/null 2>&1; }

# ---------------------------------------------------------------------------
# Downloading
# ---------------------------------------------------------------------------
fetch() {
    # fetch <url> <destination>
    if have curl; then
        curl -fsSL --connect-timeout 20 --retry 2 -o "$2" "$1" 2>/dev/null
    elif have wget; then
        wget -q -T 30 -O "$2" "$1" 2>/dev/null
    else
        return 1
    fi
}

ensure_downloader() {
    have curl && return 0
    have wget && return 0
    note "installing a downloader"
    if have apt-get; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get -o DPkg::Lock::Timeout=120 update -qq >/dev/null 2>&1 || true
        apt-get -o DPkg::Lock::Timeout=120 install -y -qq --no-install-recommends ca-certificates curl \
            >/dev/null 2>&1 || true
    elif have apk; then
        apk add --no-cache curl ca-certificates >/dev/null 2>&1 || true
    fi
    have curl || have wget
}

arch() {
    case "$(uname -m)" in
        x86_64 | amd64) printf 'amd64' ;;
        aarch64 | arm64) printf 'arm64' ;;
        armv7l | armv7*) printf 'arm' ;;
        *) printf 'amd64' ;;
    esac
}

install_cloudflared() {
    if [ -x "$BIN" ]; then
        return 0
    fi
    if have cloudflared; then
        BIN=$(command -v cloudflared)
        return 0
    fi
    ensure_downloader || {
        mark VNC_ERROR "no curl or wget inside the machine to download cloudflared"
        return 1
    }

    variant=$(arch)
    tmp="/tmp/cloudflared.$$"
    for url in \
        "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${variant}" \
        "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-static-${variant}"; do
        note "downloading $url"
        if fetch "$url" "$tmp" && [ -s "$tmp" ]; then
            chmod +x "$tmp" 2>/dev/null || true
            if mv "$tmp" "$BIN" 2>/dev/null || cp "$tmp" "$BIN" 2>/dev/null; then
                chmod +x "$BIN" 2>/dev/null || true
                note "installed cloudflared at $BIN"
                return 0
            fi
        fi
        rm -f "$tmp" 2>/dev/null || true
    done
    mark VNC_ERROR "could not download cloudflared (no internet, or GitHub is blocked)"
    return 1
}

# ---------------------------------------------------------------------------
# Tunnel
# ---------------------------------------------------------------------------
find_url() {
    # The first trycloudflare URL cloudflared prints.
    for file in "$LOG" /tmp/*cloudflared*.log; do
        [ -f "$file" ] || continue
        url=$(grep -o 'https://[a-zA-Z0-9][a-zA-Z0-9.-]*\.trycloudflare\.com' "$file" 2>/dev/null | head -n 1)
        if [ -n "$url" ]; then
            printf '%s\n' "$url"
            return 0
        fi
    done
    return 1
}

start_tunnel() {
    # start_tunnel <extra flags...>
    protocol=""
    if [ "$#" -gt 0 ]; then
        protocol="$*"
    fi
    : >"$LOG" 2>/dev/null || true
    # shellcheck disable=SC2086
    if have setsid; then
        setsid "$BIN" tunnel --no-autoupdate $protocol --url "$URL" >>"$LOG" 2>&1 &
    else
        "$BIN" tunnel --no-autoupdate $protocol --url "$URL" >>"$LOG" 2>&1 &
    fi

    i=0
    while [ "$i" -lt "$WAIT" ]; do
        url=$(find_url || true)
        if [ -n "${url:-}" ]; then
            printf '%s\n' "$url"
            return 0
        fi
        i=$((i + 1))
        sleep 2
    done
    return 1
}

stop_old() {
    # Stop only the tunnels started for this machine.
    if have pkill; then
        pkill -f 'cloudflared.*tunnel' >/dev/null 2>&1 || true
    fi
    sleep 1
}

main() {
    if ! [ -x "$BIN" ] && ! have cloudflared; then
        install_cloudflared || return 0
    fi

    stop_old

    note "opening a quick tunnel to $URL"
    url=$(start_tunnel || true)
    if [ -z "${url:-}" ]; then
        note "retrying over http2"
        stop_old
        url=$(start_tunnel --protocol http2 || true)
    fi

    if [ -n "${url:-}" ]; then
        mark VNC_URL "$url"
        mark VNC_BIN "$BIN"
        return 0
    fi

    tail_out=$(tail -n 5 "$LOG" 2>/dev/null | tr '\n' ' ')
    mark VNC_ERROR "cloudflared did not publish a link: ${tail_out:-no output}"
    return 0
}

main
exit 0
