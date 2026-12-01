#!/bin/sh
# ===========================================================================
#  Miracle VM1 - update.sh
#
#  Updates the bot in one command: newer files, fresh dependencies, restart.
#  Your .env, data/ (machine records + passwords) and every running machine
#  are kept, and everything is backed up first.
#
#    ./scripts/update.sh                     # files + deps + restart
#    ./scripts/update.sh --from GTX-V1.zip   # install a newer package first
#    ./scripts/update.sh --check             # show what it would do, no changes
#    ./scripts/update.sh --no-restart        # update files, do not restart
#    ./scripts/update.sh --no-backup
#
#  Works on Alpine (busybox ash), Debian/Ubuntu, Fedora and Arch.
# ===========================================================================
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
SERVICE=miracle-vm1
INIT=miracle

FROM=""
RESTART=1
BACKUP=1
CHECK=0

usage() {
    sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'
    exit "${1:-0}"
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        -h | --help) usage 0 ;;
        --from)
            shift
            FROM=${1:-}
            [ -n "$FROM" ] || { echo "error: --from needs a file or folder" >&2; exit 1; }
            ;;
        --from=*) FROM=${1#*=} ;;
        --no-restart) RESTART=0 ;;
        --no-backup) BACKUP=0 ;;
        --check | --dry-run) CHECK=1 ;;
        *) echo "unknown option: $1" >&2; usage 1 ;;
    esac
    shift
done

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

SUDO=""
if [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1; then
    SUDO="sudo"
fi

version() {
    if [ -f "$1/VERSION" ]; then tr -d '[:space:]' <"$1/VERSION"; else echo unknown; fi
}

STAGE=""
cleanup() { [ -n "${STAGE:-}" ] && [ -d "${STAGE:-}" ] && rm -rf "$STAGE"; return 0; }
trap cleanup EXIT HUP INT TERM

# ------------------------------------------------------------------- backup
backup_now() {
    ts=$(date +%Y%m%d-%H%M%S)
    mkdir -p "$ROOT/backups"
    out="$ROOT/backups/miracle-$ts.tar.gz"
    step "Backing up .env, data/ and the current code"
    list=""
    for item in .env data bot.py core cogs scripts requirements.txt README.md .env.example VERSION; do
        [ -e "$ROOT/$item" ] && list="$list $item"
    done
    if [ -z "$list" ]; then
        warn "nothing to back up yet"
        return 0
    fi
    # shellcheck disable=SC2086
    if tar czf "$out" -C "$ROOT" $list 2>/dev/null; then
        say "backup: $out"
    else
        warn "could not create $out - continuing without a backup"
    fi
}

# ------------------------------------------------------------------ package
staging_dir() {
    src=$1
    [ -e "$src" ] || die "$src does not exist"
    tmp=$(mktemp -d 2>/dev/null || mktemp -d -t miracle)
    case "$src" in
        *.zip)
            command -v unzip >/dev/null 2>&1 || die "unzip is missing (Alpine: apk add unzip)"
            unzip -q "$src" -d "$tmp" || die "could not unpack $src"
            ;;
        *.tar.gz | *.tgz) tar xzf "$src" -C "$tmp" || die "could not unpack $src" ;;
        *)
            if [ -d "$src" ]; then
                cp -a "$src/." "$tmp/" 2>/dev/null || die "could not read $src"
            else
                die "$src is not a .zip, .tar.gz or folder"
            fi
            ;;
    esac
    if [ -f "$tmp/bot.py" ]; then
        printf '%s\n' "$tmp"
        return 0
    fi
    found=$(find "$tmp" -maxdepth 3 -name bot.py -print 2>/dev/null | head -n 1)
    [ -n "$found" ] || die "$src does not look like a GTX-V1 package (no bot.py inside)"
    dirname "$found"
}

copy_package() {
    pkg=$1
    step "Installing files from $pkg"
    for item in bot.py core cogs scripts requirements.txt README.md .env.example VERSION; do
        [ -e "$pkg/$item" ] || continue
        rm -rf "$ROOT/$item"
        cp -a "$pkg/$item" "$ROOT/$item"
        say "  updated $item"
    done
    # Old Docker files are gone in 4.x - remove leftovers so nothing tries to
    # start a container build.
    rm -f "$ROOT/Dockerfile" "$ROOT/docker-compose.yml" "$ROOT/docker-compose.yml.new"
    rm -f "$ROOT/scripts/vnc-tunnel.sh" "$ROOT/core/docker_manager.py"
    [ -f "$ROOT/.env" ] || { cp "$ROOT/.env.example" "$ROOT/.env"; chmod 600 "$ROOT/.env"; }
    chmod +x "$ROOT/scripts/"*.sh 2>/dev/null || true
}

# ------------------------------------------------------------------- deploy
install_requirements() {
    step "Installing Python dependencies"
    [ -x "$ROOT/.venv/bin/python" ] || "$ROOT/scripts/install.sh" --no-deps --no-service
    "$ROOT/.venv/bin/python" -m pip install -q -r "$ROOT/requirements.txt"
    say "  dependencies up to date"
}

restart_service() {
    step "Restarting the bot"
    if [ -f "/etc/init.d/$INIT" ] && command -v rc-service >/dev/null 2>&1; then
        $SUDO rc-service "$INIT" restart
        say "state: $($SUDO rc-service "$INIT" status 2>&1 | head -n 1)"
    elif command -v systemctl >/dev/null 2>&1 && [ -f "/etc/systemd/system/$SERVICE.service" ]; then
        $SUDO systemctl restart "$SERVICE"
        say "state: $($SUDO systemctl is-active "$SERVICE" 2>/dev/null || true)"
    else
        warn "no service installed - start it with: cd $ROOT && ./.venv/bin/python bot.py"
        return 0
    fi
}

# ----------------------------------------------------------------------- main
say "Miracle VM1 updater"
say "folder : $ROOT"
say "version: $(version "$ROOT")"

if [ "$CHECK" -eq 1 ]; then
    step "Check only - nothing will change"
    [ -x "$ROOT/.venv/bin/python" ] && say "venv    : OK" || say "venv    : missing (install.sh)"
    command -v qemu-system-x86_64 >/dev/null 2>&1 && say "qemu    : OK" || say "qemu    : MISSING"
    [ -e /dev/kvm ] && say "/dev/kvm: present" || say "/dev/kvm: MISSING"
    [ -f "$ROOT/.env" ] && say ".env    : present" || say ".env    : MISSING"
    [ -d "$ROOT/data" ] && say "data    : present" || say "data    : will be created"
    [ -n "$FROM" ] && say "package : $FROM" || say "package : none"
    [ "$RESTART" -eq 1 ] && say "restart : yes" || say "restart : no"
    exit 0
fi

[ -f "$ROOT/bot.py" ] || die "bot.py not found in $ROOT - run this from the GTX-V1 folder"

[ "$BACKUP" -eq 1 ] && backup_now

if [ -n "$FROM" ]; then
    STAGE=$(staging_dir "$FROM")
    copy_package "$STAGE"
    say "new version: $(version "$ROOT")"
fi

install_requirements

if [ "$RESTART" -eq 1 ]; then
    restart_service
    step "Update finished"
    say "Miracle VM1 $(version "$ROOT") is installed."
    say "In Discord try >ping, then >manage."
else
    step "Files updated (no restart requested)"
fi
