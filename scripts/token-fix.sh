#!/bin/sh
# Replace the Discord token in .env and restart the bot.
#   sudo ./scripts/token-fix.sh

set -eu

APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
ENV_FILE="$APP_DIR/.env"
SERVICE="miracle"

say() { printf '\033[1;36m==>\033[0m %s\n' "$1"; }
die() { printf '\033[1;31m[x]\033[0m %s\n' "$1" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Run this as root:  sudo ./scripts/token-fix.sh"
[ -f "$ENV_FILE" ] || die "No .env found - run sudo ./scripts/install.sh first"

printf 'New bot token (Discord Developer Portal > Bot > Reset Token): '
read -r token || token=""
[ -n "$token" ] || die "No token given."

say "Updating .env"
tmp=$(mktemp)
if grep -q '^DISCORD_TOKEN=' "$ENV_FILE"; then
    awk -v t="$token" 'BEGIN{done=0} /^DISCORD_TOKEN=/{print "DISCORD_TOKEN=" t; done=1; next} {print} END{if(!done) print "DISCORD_TOKEN=" t}' \
        "$ENV_FILE" > "$tmp"
else
    cp "$ENV_FILE" "$tmp"
    printf 'DISCORD_TOKEN=%s\n' "$token" >> "$tmp"
fi
chmod 600 "$tmp"
mv "$tmp" "$ENV_FILE"

say "Restarting $SERVICE"
systemctl restart "$SERVICE"
sleep 3
journalctl -u "$SERVICE" -n 20 --no-pager || true
