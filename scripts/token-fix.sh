#!/bin/sh
# ===========================================================================
#  Miracle VM1 - token-fix.sh
#
#  Fixes "Improper token has been passed" / 401 Unauthorized.
#
#    ./scripts/token-fix.sh                 # clean up the token in .env
#    ./scripts/token-fix.sh --check         # only test it, change nothing
#    ./scripts/token-fix.sh --token XXXX    # set a token directly
#
#  A Discord bot token is three dot separated parts and contains no spaces,
#  quotes or newlines. Most broken tokens have a stray space, quotes, or the
#  word "Bot " in front of them.
# ===========================================================================
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$(dirname -- "$SCRIPT_DIR")" && pwd)
ENV_FILE="$ROOT/.env"

MODE=fix
NEW_TOKEN=""

while [ "$#" -gt 0 ]; do
    case "$1" in
        -h | --help)
            sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        --check) MODE=check ;;
        --token)
            shift
            NEW_TOKEN=${1:-}
            [ -n "$NEW_TOKEN" ] || { echo "error: --token needs a value" >&2; exit 1; }
            MODE=set
            ;;
        *) echo "unknown option: $1" >&2; exit 1 ;;
    esac
    shift
done

say() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[ -f "$ENV_FILE" ] || die ".env not found in $ROOT (cp .env.example .env)"

current=$(sed -n 's/^DISCORD_TOKEN=//p' "$ENV_FILE" | tail -n 1)

clean_token() {
    # strip whitespace, quotes, and an accidental "Bot " prefix
    printf '%s' "$1" |
        tr -d '\r\n\t ' |
        sed -e 's/^["'"'"']//' -e 's/["'"'"']$//' \
            -e 's/^[Bb][Oo][Tt]//' \
            -e 's/^["'"'"']//' -e 's/["'"'"']$//'
}

test_token() {
    token=$1
    command -v curl >/dev/null 2>&1 || { say "curl not installed - skipping the live test"; return 0; }
    code=$(curl -s -o /dev/null -w '%{http_code}' \
        -H "Authorization: Bot $token" \
        https://discord.com/api/v10/users/@me || echo 000)
    case "$code" in
        200) say "token test: OK (200)" ; return 0 ;;
        401) say "token test: REJECTED (401) - the token is wrong or was reset" ; return 1 ;;
        000) say "token test: could not reach discord.com" ; return 0 ;;
        *) say "token test: HTTP $code" ; return 0 ;;
    esac
}

case "$MODE" in
    check)
        say "token in .env: $(printf '%s' "$current" | wc -c | tr -d ' ') characters"
        test_token "$(clean_token "$current")" || true
        ;;
    set)
        cleaned=$(clean_token "$NEW_TOKEN")
        case "$cleaned" in
            *.*.*) ;;
            *) die "that does not look like a bot token (it has no dots)" ;;
        esac
        tmp="$ENV_FILE.tmp"
        sed "s|^DISCORD_TOKEN=.*|DISCORD_TOKEN=$cleaned|" "$ENV_FILE" >"$tmp"
        mv "$tmp" "$ENV_FILE"
        chmod 600 "$ENV_FILE"
        say "token written to $ENV_FILE"
        test_token "$cleaned" || true
        ;;
    *)
        cleaned=$(clean_token "$current")
        if [ "$cleaned" = "$current" ]; then
            say "the token looked fine already - testing it"
        else
            tmp="$ENV_FILE.tmp"
            sed "s|^DISCORD_TOKEN=.*|DISCORD_TOKEN=$cleaned|" "$ENV_FILE" >"$tmp"
            mv "$tmp" "$ENV_FILE"
            chmod 600 "$ENV_FILE"
            say "cleaned up a malformed DISCORD_TOKEN line in $ENV_FILE"
        fi
        test_token "$cleaned" || say "get a fresh token: Discord Developer Portal -> Bot -> Reset Token"
        ;;
esac

say ""
say "restart the bot afterwards:"
say "  sudo rc-service miracle restart    (Alpine)"
say "  sudo systemctl restart miracle-vm1 (systemd)"
