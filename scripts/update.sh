#!/bin/sh
# ===========================================================================
#  Miracle VM1 - update.sh
#
#  Updates the whole bot in one command: newer files, rebuilt image, fresh
#  container. Your .env, data/ (VPS records + passwords) and docker-compose.yml
#  are kept, and everything is backed up first.
#
#  It always updates the folder this file sits in, so use the copy that
#  belongs to your install. Run it on the Docker HOST:
#
#    ./scripts/update.sh                     # rebuild + restart, keep data
#    ./scripts/update.sh --from GTX-V1.zip   # install a newer package first
#    ./scripts/update.sh --images            # also pre-build the 4 VPS images
#    ./scripts/update.sh --check             # show what it would do, no changes
#    ./scripts/update.sh --no-deploy         # copy files only, do not rebuild
#    ./scripts/update.sh --no-backup
#
#  Works on Alpine (busybox ash), Debian/Ubuntu, Fedora and Arch.
#  Alpine extras: apk add docker docker-cli-compose unzip
# ===========================================================================
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
COMPOSE_FILE="$ROOT/docker-compose.yml"
BOT_NAME="miracle-vm1"
DOCKERFILE="$ROOT/docker/vps-systemd.Dockerfile"

FROM=""
IMAGES=0
DEPLOY=1
BACKUP=1
CHECK=0

usage() {
    sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'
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
        --images) IMAGES=1 ;;
        --no-deploy) DEPLOY=0 ;;
        --no-backup) BACKUP=0 ;;
        --check | --dry-run) CHECK=1 ;;
        *)
            echo "unknown option: $1" >&2
            usage 1
            ;;
    esac
    shift
done

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# --------------------------------------------------------------- environment
compose() {
    if docker compose version >/dev/null 2>&1; then
        docker compose -f "$COMPOSE_FILE" "$@"
    elif command -v docker-compose >/dev/null 2>&1; then
        docker-compose -f "$COMPOSE_FILE" "$@"
    else
        die "docker compose is not installed (Alpine: apk add docker-cli-compose)"
    fi
}

have_docker() { command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; }

version() {
    if [ -f "$1/VERSION" ]; then
        tr -d '[:space:]' <"$1/VERSION"
    else
        echo "unknown"
    fi
}

# ------------------------------------------------------------------- backups
backup_now() {
    ts=$(date +%Y%m%d-%H%M%S)
    mkdir -p "$ROOT/backups"
    out="$ROOT/backups/miracle-$ts.tar.gz"
    step "Backing up .env, data/ and the current code"

    list=""
    for item in .env data bot.py core cogs scripts docker requirements.txt \
        Dockerfile docker-compose.yml README.md .env.example VERSION; do
        if [ -e "$ROOT/$item" ]; then
            list="$list $item"
        fi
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

cleanup() {
    if [ -n "${STAGE:-}" ] && [ -d "${STAGE:-}" ]; then
        rm -rf "$STAGE"
    fi
    return 0
}

# --------------------------------------------------------------- package copy
staging_dir() {
    src=$1
    [ -e "$src" ] || die "$src does not exist"
    tmp=$(mktemp -d 2>/dev/null || mktemp -d -t miracle)
    case "$src" in
        *.zip)
            command -v unzip >/dev/null 2>&1 || die "unzip is missing (Alpine: apk add unzip)"
            unzip -q "$src" -d "$tmp" || die "could not unpack $src"
            ;;
        *.tar.gz | *.tgz)
            tar xzf "$src" -C "$tmp" || die "could not unpack $src"
            ;;
        */)
            cp -a "$src." "$tmp/" 2>/dev/null || die "could not read $src"
            ;;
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
    for item in bot.py core cogs scripts docker requirements.txt Dockerfile README.md .env.example VERSION; do
        [ -e "$pkg/$item" ] || continue
        rm -rf "$ROOT/$item"
        cp -a "$pkg/$item" "$ROOT/$item"
        say "  updated $item"
    done

    if [ -f "$pkg/docker-compose.yml" ]; then
        if [ -f "$COMPOSE_FILE" ] && ! cmp -s "$pkg/docker-compose.yml" "$COMPOSE_FILE"; then
            cp -a "$pkg/docker-compose.yml" "$ROOT/docker-compose.yml.new"
            say "  your docker-compose.yml was kept; the new one is docker-compose.yml.new"
        else
            cp -a "$pkg/docker-compose.yml" "$COMPOSE_FILE"
            say "  updated docker-compose.yml"
        fi
    fi

    if [ ! -f "$ROOT/.env" ]; then
        if [ -f "$ROOT/.env.example" ]; then
            cp "$ROOT/.env.example" "$ROOT/.env"
            warn ".env was missing - created it from .env.example, fill in DISCORD_TOKEN and BOT_OWNER_ID"
        fi
    fi

    chmod +x "$ROOT/scripts/"*.sh 2>/dev/null || true
}

# ------------------------------------------------------------------ VPS images
build_image() {
    base=$1
    tag=$2
    say "  building miracle-vps:$tag from $base"
    if ! docker build -q -f "$DOCKERFILE" --build-arg "BASE_IMAGE=$base" -t "miracle-vps:$tag" "$ROOT/docker" >/dev/null; then
        warn "could not build miracle-vps:$tag"
        return 1
    fi
}

build_images() {
    [ -f "$DOCKERFILE" ] || { warn "docker/vps-systemd.Dockerfile is missing, skipping images"; return 0; }
    step "Pre-building the four VPS images (slow the first time)"
    build_image ubuntu:22.04 ubuntu-22.04 || true
    build_image ubuntu:24.04 ubuntu-24.04 || true
    build_image debian:12 debian-12 || true
    build_image debian:13 debian-13 || true
    say "  done (the bot also builds these on demand at the first deploy)"
}

# --------------------------------------------------------------------- deploy
deploy() {
    step "Rebuilding the bot image and recreating the container"
    compose up -d --build --remove-orphans

    step "Waiting for $BOT_NAME to come up"
    i=0
    state="unknown"
    while [ "$i" -lt 45 ]; do
        state=$(docker inspect -f '{{.State.Status}}' "$BOT_NAME" 2>/dev/null || echo missing)
        case "$state" in
            running) break ;;
        esac
        i=$((i + 1))
        sleep 2
    done

    say "state: $state"
    say ""
    docker logs --tail=30 "$BOT_NAME" 2>&1 || true

    case "$state" in
        running)
            step "Update finished"
            say "Miracle VM1 $(version "$ROOT") is running."
            say "In Discord try >ping, then >create @user."
            ;;
        *)
            printf '\n' >&2
            warn "$BOT_NAME is $state, not running. Check the log above."
            warn "Common causes: bad DISCORD_TOKEN (./scripts/token-fix.sh), missing .env, Docker socket not mounted."
            exit 1
            ;;
    esac
}

# ----------------------------------------------------------------------- main
STAGE=""
trap cleanup EXIT HUP INT TERM

say "Miracle VM1 updater"
say "folder : $ROOT"
say "version: $(version "$ROOT")"

if [ "$CHECK" -eq 1 ]; then
    step "Check only - nothing will change"
    have_docker && say "docker : OK" || say "docker : NOT reachable"
    if [ -f "$COMPOSE_FILE" ]; then say "compose: $COMPOSE_FILE"; else say "compose: MISSING"; fi
    if [ -f "$ROOT/.env" ]; then say ".env   : present"; else say ".env   : MISSING"; fi
    if [ -d "$ROOT/data" ]; then say "data   : present"; else say "data   : will be created"; fi
    [ -f "$DOCKERFILE" ] && say "images : $DOCKERFILE" || say "images : MISSING"
    [ -n "$FROM" ] && say "package: $FROM" || say "package: none (in-place rebuild)"
    [ "$DEPLOY" -eq 1 ] && say "deploy : yes" || say "deploy : no"
    [ "$BACKUP" -eq 1 ] && say "backup : yes" || say "backup : no"
    exit 0
fi

[ -f "$COMPOSE_FILE" ] || die "docker-compose.yml not found in $ROOT - run this from the GTX-V1 folder"
if [ "$DEPLOY" -eq 1 ] || [ "$IMAGES" -eq 1 ]; then
    have_docker || die "cannot talk to Docker (is the daemon running? try: sudo ./scripts/update.sh)"
else
    have_docker || warn "Docker is not reachable - copying files only"
fi

if [ "$BACKUP" -eq 1 ]; then
    backup_now
fi

if [ -n "$FROM" ]; then
    STAGE=$(staging_dir "$FROM")
    copy_package "$STAGE"
    say "new version: $(version "$ROOT")"
fi

if [ "$IMAGES" -eq 1 ]; then
    build_images
fi

if [ "$DEPLOY" -eq 1 ]; then
    deploy
else
    step "Files updated (no deploy requested)"
    say "Run ./scripts/update.sh again without --no-deploy to rebuild and restart."
fi
