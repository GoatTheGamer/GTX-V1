#!/bin/sh
# GoathTheBot - one command: install everything, configure, then start.
#
#   sudo ./auto.sh                          # fully automatic
#   sudo ./auto.sh --skip-images            # skip the OS image build for now
#   sudo ./auto.sh --no-start               # install only
#   sudo ./auto.sh --token XXX --owner 123  # no questions at all
#   sudo ./auto.sh --host 1.2.3.4           # set the public IP as well
#
# Nothing else is needed.  On a fresh server this script installs Python,
# Docker and the KVM module, creates the virtual environment, installs every
# requirement, builds the OS images, writes `.env` and starts the bot as a
# service (or in the background when there is no systemd).
#
# It reuses an existing `.env`, so running it again is safe.

set -eu

APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ENV_FILE="$APP_DIR/.env"
EXAMPLE_FILE="$APP_DIR/.env.example"

C_RESET=$(printf '\033[0m')
C_CYAN=$(printf '\033[1;36m')
C_GOLD=$(printf '\033[1;33m')
C_GREEN=$(printf '\033[1;32m')
C_RED=$(printf '\033[1;31m')
C_DIM=$(printf '\033[2m')

say()  { printf '%s==>%s %s\n' "$C_CYAN" "$C_RESET" "$1"; }
ok()   { printf '%s[ok]%s %s\n' "$C_GREEN" "$C_RESET" "$1"; }
warn() { printf '%s[!]%s %s\n' "$C_GOLD" "$C_RESET" "$1"; }
die()  { printf '%s[x]%s %s\n' "$C_RED" "$C_RESET" "$1" >&2; exit 1; }

TOKEN="${GOATH_TOKEN:-}"
OWNER="${GOATH_OWNER:-}"
HOST="${GOATH_HOST:-}"
PASS_ARGS=""

# Root, unless the user only wants the help text.  sudo is used when it exists,
# so the same line works on a fresh server.
WANT_HELP=0
for arg in "$@"; do
    if [ "$arg" = "--help" ] || [ "$arg" = "-h" ]; then WANT_HELP=1; fi
done
if [ "$WANT_HELP" -eq 0 ] && [ "$(id -u)" -ne 0 ]; then
    if command -v sudo >/dev/null 2>&1; then
        say "asking for root with sudo - the install needs it"
        exec sudo -- "$0" "$@"
    fi
    die "Run this as root:  sudo ./auto.sh"
fi

while [ "$#" -gt 0 ]; do
    case "$1" in
        --token)  TOKEN=${2:-}; shift 2 ;;
        --owner)  OWNER=${2:-}; shift 2 ;;
        --host)   HOST=${2:-};  shift 2 ;;
        --help|-h)
            printf 'Usage: sudo ./auto.sh [options]\n'
            printf '  --token <discord bot token>   no question, write it to .env\n'
            printf '  --owner <discord user id>     no question, write it to .env\n'
            printf '  --host <ip or name>           public address of this server\n'
            printf '  --skip-images                 do not build the OS images now\n'
            printf '  --no-start                    install only, do not start the bot\n'
            printf '  --keep-env                    keep .env exactly as it is\n'
            exit 0
            ;;
        --skip-images|--no-start|--keep-env) PASS_ARGS="$PASS_ARGS $1"; shift ;;
        *) die "Unknown option: $1 (try --help)" ;;
    esac
done

# ---------------------------------------------------------------------------
# 0. A friendly banner
# ---------------------------------------------------------------------------
printf '\n%s' "$C_CYAN"
cat <<'BANNER'
    ██████╗  ██████╗  █████╗ ████████╗██╗  ██╗
   ██╔════╝ ██╔═══██╗██╔══██╗╚══██╔══╝██║  ██║
   ██║  ███╗██║   ██║███████║   ██║   ███████║
   ██║   ██║██║   ██║██╔══██║   ██║   ██╔══██║
   ╚██████╔╝╚██████╔╝██║  ██║   ██║   ██║  ██║
    ╚═════╝  ╚═════╝ ╚═╝  ╚═╝   ╚═╝   ╚═╝  ╚═╝
BANNER
printf '%s' "$C_RESET"
printf '%s   ────────────────────────────────────────────────────%s\n' "$C_DIM" "$C_RESET"
printf '   %sauto install%s · python · docker · kvm · images · bot\n' "$C_GOLD" "$C_RESET"
printf '%s   one command, start to finish%s\n' "$C_DIM" "$C_RESET"
printf '%s   ────────────────────────────────────────────────────%s\n\n' "$C_DIM" "$C_RESET"

[ -f "$APP_DIR/bot.py" ] || die "bot.py is not in $APP_DIR - keep auto.sh inside the GoathTheBot folder."
[ -f "$APP_DIR/requirements.txt" ] || die "requirements.txt is not in $APP_DIR"
[ -f "$APP_DIR/scripts/reqs.sh" ] || die "scripts/reqs.sh is missing - unzip the folder again."
printf '   folder %s\n\n' "$APP_DIR"

# ---------------------------------------------------------------------------
# 1. Settings.  An existing .env is kept; otherwise write one now, so the
#    long installer never has to ask a question.
# ---------------------------------------------------------------------------
set_value() {
    key=$1
    value=$2
    file=$3
    awk -v k="$key" -v v="$value" '
        BEGIN { done = 0 }
        index($0, k "=") == 1 { print k "=" v; done = 1; next }
        { print }
        END { if (!done) print k "=" v }
    ' "$file" > "$file.tmp"
    mv "$file.tmp" "$file"
}

have_value() {
    key=$1
    file=$2
    [ -f "$file" ] && grep -q "^$key=." "$file"
}

if [ -f "$ENV_FILE" ] && have_value DISCORD_TOKEN "$ENV_FILE" && have_value BOT_OWNER_ID "$ENV_FILE"; then
    ok "using the existing .env"
else
    say "writing .env"
    if [ ! -f "$ENV_FILE" ]; then
        cp "$EXAMPLE_FILE" "$ENV_FILE" || die "Could not create .env from .env.example"
    fi

    if [ -z "$TOKEN" ]; then
        printf '   Discord bot token (Developer Portal > Bot > Reset Token): '
        read -r TOKEN || true
    fi
    if [ -z "$OWNER" ]; then
        printf '   Your Discord user ID (right click yourself > Copy User ID): '
        read -r OWNER || true
    fi
    [ -n "$TOKEN" ] || die "A Discord bot token is required."
    [ -n "$OWNER" ] || die "Your Discord user ID is required."

    set_value DISCORD_TOKEN "$TOKEN" "$ENV_FILE"
    set_value BOT_OWNER_ID "$OWNER" "$ENV_FILE"
    if [ -n "$HOST" ]; then
        set_value PUBLIC_HOST "$HOST" "$ENV_FILE"
    fi
    ok "settings saved to $ENV_FILE"
fi
chmod 600 "$ENV_FILE" 2>/dev/null || true

# ---------------------------------------------------------------------------
# 2. Everything else: hand over to the requirements script, which installs
#    the packages, Docker, KVM, the venv, the requirements, the images and
#    then starts the bot.
# ---------------------------------------------------------------------------
say "installing and starting - this takes a few minutes"
# shellcheck disable=SC2086
exec sh "$APP_DIR/scripts/reqs.sh" --keep-env $PASS_ARGS
