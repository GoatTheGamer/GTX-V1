#!/bin/sh
# ===========================================================================
#  Miracle VM1 - in-VPS bootstrap
#
#  Installs and starts the two remote-access tools used by the Discord bot:
#    * sshx  - browser terminal  (curl -sSf https://sshx.io/get | sh)
#    * tmate - SSH relay session (ssh <token>@<region>.tmate.io)
#
#  It runs INSIDE a VPS container, as root, with a POSIX shell, and it always
#  exits 0: results are reported as MIRACLE_KEY=value lines that the bot reads.
#
#  Usage (inside the container):
#      sh bootstrap-vps.sh install    # install both tools, start nothing
#      sh bootstrap-vps.sh sshx       # make sure sshx is installed + running
#      sh bootstrap-vps.sh tmate      # make sure tmate is installed + running
#      sh bootstrap-vps.sh all        # install + start sshx + start tmate
#      sh bootstrap-vps.sh status     # human readable report
#
#  You can also run it from the Docker host:
#      ./scripts/fix.sh --live
# ===========================================================================
set -u

ACTION="${MIRACLE_ACTION:-${1:-all}}"
SSHX_LOG="${SSHX_LOG:-/tmp/sshx.log}"
TMATE_SOCK="${TMATE_SOCK:-/tmp/tmate.sock}"
TMATE_LOG="${TMATE_LOG:-/tmp/tmate.log}"
SSHX_INSTALL_URL="${SSHX_INSTALL_URL:-https://sshx.io/get}"
SSHX_WAIT="${SSHX_WAIT:-45}"
TMATE_WAIT="${TMATE_WAIT:-40}"
LOCAL_BIN="/usr/local/bin"

PATH="$PATH:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
PATH="$PATH:$HOME/.local/bin:$HOME/.sshx/bin:$HOME/.cargo/bin"
export PATH

mark() { printf 'MIRACLE_%s=%s\n' "$1" "$2"; }
note() { printf '[miracle] %s\n' "$*" >&2; }
have() { command -v "$1" >/dev/null 2>&1; }

as_root() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    elif have sudo; then
        sudo -n "$@" 2>/dev/null || sudo "$@"
    else
        return 1
    fi
}

# ---------------------------------------------------------------------------
# Package helpers: every image is a little different, so try the common
# package managers and never fail hard if one is missing.
# ---------------------------------------------------------------------------
pkg_install() {
    [ "$#" -gt 0 ] || return 0
    if have apt-get; then
        export DEBIAN_FRONTEND=noninteractive
        as_root apt-get -o DPkg::Lock::Timeout=180 update -qq >/dev/null 2>&1 || true
        as_root apt-get -o DPkg::Lock::Timeout=180 install -y -qq --no-install-recommends "$@" >/dev/null 2>&1 || true
    elif have apk; then
        as_root apk add --no-cache "$@" >/dev/null 2>&1 || true
    elif have dnf; then
        as_root dnf install -y -q "$@" >/dev/null 2>&1 || true
    elif have yum; then
        as_root yum install -y -q "$@" >/dev/null 2>&1 || true
    elif have zypper; then
        as_root zypper -q --non-interactive install "$@" >/dev/null 2>&1 || true
    elif have pacman; then
        as_root pacman -Sy --noconfirm --needed "$@" >/dev/null 2>&1 || true
    fi
    return 0
}

base_packages() {
    # Only what is genuinely missing, so this stays fast on repeat runs.
    missing=""
    have curl || missing="$missing curl"
    have tar || missing="$missing tar"
    have gzip || missing="$missing gzip"
    have ps || missing="$missing procps"
    if [ -n "$missing" ]; then
        note "installing base packages:$missing"
        pkg_install ca-certificates $missing
    fi
}

# ---------------------------------------------------------------------------
# sshx
# ---------------------------------------------------------------------------
find_sshx() {
    if have sshx; then
        command -v sshx
        return 0
    fi
    for candidate in \
        "$LOCAL_BIN/sshx" \
        "$HOME/.local/bin/sshx" \
        "$HOME/.sshx/bin/sshx" \
        "$HOME/.cargo/bin/sshx" \
        "/opt/sshx/sshx"; do
        if [ -x "$candidate" ]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

sshx_asset() {
    case "$(uname -m)" in
        x86_64 | amd64) printf '%s\n' "sshx-x86_64-unknown-linux-musl.tar.gz" ;;
        aarch64 | arm64) printf '%s\n' "sshx-aarch64-unknown-linux-musl.tar.gz" ;;
        armv7l | armv7*) printf '%s\n' "sshx-armv7-unknown-linux-musleabihf.tar.gz" ;;
        armv6l | armv6*) printf '%s\n' "sshx-arm-unknown-linux-musleabihf.tar.gz" ;;
        *) printf '%s\n' "" ;;
    esac
}

install_sshx() {
    bin=$(find_sshx || true)
    if [ -n "${bin:-}" ]; then
        mark SSHX_BIN "$bin"
        return 0
    fi

    note "installing sshx"
    base_packages

    # 1) The official installer, exactly as the sshx docs say.
    if have curl; then
        curl -fsSL --connect-timeout 15 "$SSHX_INSTALL_URL" 2>/dev/null | sh >/tmp/sshx-install.log 2>&1 || true
    elif have wget; then
        wget -qO- --timeout=15 "$SSHX_INSTALL_URL" 2>/dev/null | sh >/tmp/sshx-install.log 2>&1 || true
    fi

    bin=$(find_sshx || true)

    # 2) If the installer did not work (no /usr/bin/sh quirks, blocked host,
    #    arch detection failure), grab the static release tarball directly.
    if [ -z "${bin:-}" ]; then
        asset=$(sshx_asset)
        if [ -n "$asset" ]; then
            url="https://sshx.s3.amazonaws.com/$asset"
            note "sshx installer failed, falling back to $url"
            if have curl; then
                curl -fsSL --connect-timeout 15 "$url" 2>/dev/null | tar -xzf - -C "$LOCAL_BIN" 2>/dev/null || true
            elif have wget; then
                wget -qO- --timeout=15 "$url" 2>/dev/null | tar -xzf - -C "$LOCAL_BIN" 2>/dev/null || true
            fi
        fi
        bin=$(find_sshx || true)
    fi

    if [ -z "${bin:-}" ]; then
        mark SSHX_ERROR "could not install sshx (no working download; check internet access)"
        return 1
    fi

    chmod +x "$bin" 2>/dev/null || true
    if [ "$bin" != "$LOCAL_BIN/sshx" ]; then
        as_root ln -sf "$bin" "$LOCAL_BIN/sshx" >/dev/null 2>&1 || true
    fi
    mark SSHX_BIN "$bin"
    mark SSHX_VERSION "$(sshx --version 2>/dev/null | head -n 1)"
    note "sshx installed at $bin"
    return 0
}

# sshx prints its link WITHOUT the scheme, e.g.
#     sshx v0.2.5
#     > Link: sshx.io/s/bRPTeBxXiY#YKcwyLj03r0tik
# so match that shape and normalise it to a full https URL.
sshx_link_from_log() {
    # Delimiter is | on purpose: the pattern itself contains # characters.
    sed -n 's|.*\(sshx\.io/s/[A-Za-z0-9][A-Za-z0-9]*\(#[A-Za-z0-9][A-Za-z0-9]*\)\{0,1\}\).*|\1|p' "$1" 2>/dev/null | head -n 1
}

stop_sshx() {
    # -x matches the process name only. A pattern match would also hit this
    # very script, whose command line contains the word "sshx".
    pkill -x sshx >/dev/null 2>&1 || true
    sleep 1
}

start_sshx() {
    if ! install_sshx; then
        return 1
    fi
    stop_sshx
    : >"$SSHX_LOG"
    if have setsid; then
        setsid sh -c 'exec sshx' </dev/null >>"$SSHX_LOG" 2>&1 &
    else
        nohup sh -c 'exec sshx' </dev/null >>"$SSHX_LOG" 2>&1 &
    fi

    i=0
    link=""
    while [ "$i" -lt "$SSHX_WAIT" ]; do
        link=$(sshx_link_from_log "$SSHX_LOG")
        [ -n "$link" ] && break
        i=$((i + 1))
        sleep 1
    done

    if [ -z "$link" ]; then
        mark SSHX_ERROR "no link yet: $(tail -c 300 "$SSHX_LOG" 2>/dev/null | tr '\n' ' ' | tr -s ' ')"
        return 1
    fi

    case "$link" in
        https://*) url="$link" ;;
        *) url="https://$link" ;;
    esac
    mark SSHX_URL "$url"
    note "sshx link ready"
    return 0
}

# ---------------------------------------------------------------------------
# tmate
# ---------------------------------------------------------------------------
install_tmate() {
    if have tmate; then
        mark TMATE_BIN "$(command -v tmate)"
        return 0
    fi
    note "installing tmate"
    pkg_install ca-certificates tmate
    if have tmate; then
        mark TMATE_BIN "$(command -v tmate)"
        return 0
    fi
    mark TMATE_ERROR "tmate is not available for this image (no package for it)"
    return 1
}

start_tmate() {
    if ! install_tmate; then
        return 1
    fi

    if [ -S "$TMATE_SOCK" ]; then
        tmate -S "$TMATE_SOCK" kill-server >/dev/null 2>&1 || true
    fi
    rm -f "$TMATE_SOCK"
    : >"$TMATE_LOG"

    if ! tmate -S "$TMATE_SOCK" new-session -d >>"$TMATE_LOG" 2>&1; then
        mark TMATE_ERROR "tmate could not start: $(tail -c 300 "$TMATE_LOG" 2>/dev/null | tr '\n' ' ')"
        return 1
    fi

    i=0
    while [ "$i" -lt "$TMATE_WAIT" ]; do
        ready=$(tmate -S "$TMATE_SOCK" display -p '#{tmate_ready}' 2>/dev/null || true)
        [ "$ready" = "1" ] && break
        i=$((i + 1))
        sleep 1
    done

    ssh_line=$(tmate -S "$TMATE_SOCK" display -p '#{tmate_ssh}' 2>/dev/null || true)
    web_line=$(tmate -S "$TMATE_SOCK" display -p '#{tmate_web}' 2>/dev/null || true)
    ro_line=$(tmate -S "$TMATE_SOCK" display -p '#{tmate_web_ro}' 2>/dev/null || true)

    if [ -z "$ssh_line" ]; then
        mark TMATE_ERROR "tmate did not publish a session: $(tail -c 300 "$TMATE_LOG" 2>/dev/null | tr '\n' ' ')"
        return 1
    fi

    mark TMATE_SSH "$ssh_line"
    mark TMATE_WEB "$web_line"
    mark TMATE_WEB_RO "$ro_line"
    note "tmate session ready"
    return 0
}

# ---------------------------------------------------------------------------
status() {
    bin=$(find_sshx || true)
    if [ -n "${bin:-}" ]; then
        mark SSHX_BIN "$bin"
        if pgrep -x sshx >/dev/null 2>&1; then
            mark SSHX_RUNNING "1"
            link=$(sshx_link_from_log "$SSHX_LOG")
            [ -n "$link" ] && mark SSHX_URL "https://$link"
        else
            mark SSHX_RUNNING "0"
        fi
    else
        mark SSHX_BIN ""
    fi

    if have tmate; then
        mark TMATE_BIN "$(command -v tmate)"
        if [ -S "$TMATE_SOCK" ]; then
            mark TMATE_RUNNING "1"
            mark TMATE_SSH "$(tmate -S "$TMATE_SOCK" display -p '#{tmate_ssh}' 2>/dev/null || true)"
        else
            mark TMATE_RUNNING "0"
        fi
    else
        mark TMATE_BIN ""
    fi
    return 0
}

# ---------------------------------------------------------------------------
case "$ACTION" in
    install)
        install_sshx || true
        install_tmate || true
        ;;
    sshx)
        start_sshx || true
        ;;
    tmate)
        start_tmate || true
        ;;
    all)
        start_sshx || true
        start_tmate || true
        ;;
    status)
        status
        ;;
    *)
        note "unknown action '$ACTION' (use install, sshx, tmate, all or status)"
        mark ERROR "unknown action"
        ;;
esac

mark DONE 1
exit 0
