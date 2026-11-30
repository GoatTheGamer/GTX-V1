#!/bin/sh
# ===========================================================================
#  Miracle VM1 - token-fix.sh
#
#  Fixes "discord.errors.LoginFailure: Improper token has been passed",
#  which is Discord rejecting the token in .env - not a code problem.
#
#  Run it in the folder with docker-compose.yml, on the Docker host:
#
#      ./scripts/token-fix.sh
#
#  It asks for a fresh token, checks it against Discord *before* touching
#  anything, then rewrites DISCORD_TOKEN in .env and recreates the bot.
#  Get the token from: Developer Portal -> your app -> Bot -> Reset Token.
# ===========================================================================
set -u

cd "$(dirname "$0")/.." 2>/dev/null || true

if [ -z "${TOKEN:-}" ]; then
    printf 'Paste your NEW bot token: '
    read -r TOKEN
fi

# Strip spaces, CRLF leftovers, an accidental "Bot " prefix or quotes.
TOKEN=$(printf '%s' "$TOKEN" | tr -d '[:space:]' | sed -e 's/^[Bb][Oo][Tt]//' -e "s/^[\"']//" -e "s/[\"']$//")

if [ -z "$TOKEN" ]; then
    echo "No token given. Nothing changed."
    exit 1
fi

code=$(curl -s -o /tmp/miracle_me.json -w '%{http_code}' \
    -H "Authorization: Bot $TOKEN" https://discord.com/api/v10/users/@me 2>/dev/null || echo 000)
echo "Discord said: HTTP $code"

if [ "$code" != "200" ]; then
    echo "==> That token is NOT valid. Nothing was written."
    cat /tmp/miracle_me.json 2>/dev/null
    echo
    echo "Check: you copied the TOKEN (not the Application ID or Client Secret),"
    echo "the app is the same bot you invited, and you pressed Reset Token just now."
    exit 1
fi

printf 'Logged in as: '
sed -n 's/.*"username": *"\([^"]*\)".*/\1/p' /tmp/miracle_me.json

touch .env
if grep -q '^DISCORD_TOKEN=' .env; then
    sed -i.bak "s|^DISCORD_TOKEN=.*|DISCORD_TOKEN=$TOKEN|" .env
    rm -f .env.bak
else
    printf 'DISCORD_TOKEN=%s\n' "$TOKEN" >>.env
fi
chmod 600 .env 2>/dev/null || true
echo "Saved to .env"

# env_file values only reach the container on recreate, not on restart.
if docker compose version >/dev/null 2>&1; then
    docker compose up -d --force-recreate
else
    docker-compose up -d --force-recreate
fi
sleep 6
docker logs --tail=25 miracle-vm1 2>&1 || true
