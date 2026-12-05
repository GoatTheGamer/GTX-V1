#!/bin/sh
# Miracle VM1 - .env setup wizard.
#
#   ./scripts/setup-env.sh
#
# Asks for every setting one at a time, then writes .env (mode 600). It does
# NOT install anything: no Docker, no Python packages, no systemd service.
# Run it again any time to change a value; the current .env answers are offered
# as the defaults, so pressing Enter keeps them.
#
# Non-interactive: export MIRACLE_TOKEN and MIRACLE_OWNER first and the
# remaining questions take their defaults.

set -eu

APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
ENV_FILE="$APP_DIR/.env"

say()  { printf '\033[1;36m==>\033[0m %s\n' "$1"; }
die()  { printf '\033[1;31m[x]\033[0m %s\n' "$1" >&2; exit 1; }

[ -f "$APP_DIR/bot.py" ] || die "bot.py not found in $APP_DIR - run this from the GTX-V1 folder."

existing() {
    [ -f "$ENV_FILE" ] || return 0
    sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | tr -d '\r'
}

fallback() {
    _v=$(existing "$1")
    printf '%s' "${_v:-$2}"
}

detect_ip() {
    _ip=$(curl -fsS --max-time 6 https://api.ipify.org 2>/dev/null || true)
    [ -n "$_ip" ] || _ip=$(hostname -I 2>/dev/null | awk '{print $1}')
    [ -n "$_ip" ] || _ip="127.0.0.1"
    printf '%s' "$_ip"
}

ask() {
    # ask VAR "Question" "default"
    _name=$1
    _text=$2
    _def=${3:-}
    if [ -n "${MIRACLE_YES:-}" ]; then
        eval "$_name=\$_def"
        return
    fi
    printf '%s' "$_text"
    [ -n "$_def" ] && printf ' [%s]' "$_def"
    printf ': '
    _answer=""
    read -r _answer || _answer=""
    [ -n "$_answer" ] || _answer=$_def
    eval "$_name=\$_answer"
}

upper() { printf '%s' "$1" | tr '[:lower:]-' '[:upper:]_'; }

printf '\n'
say "Miracle VM1 - environment setup"
printf 'Answer each question, or press Enter to accept the value in [brackets].\n\n'

# ---------------------------------------------------------------------------
# Required: token + owner
# ---------------------------------------------------------------------------
DISCORD_TOKEN=${MIRACLE_TOKEN:-$(existing DISCORD_TOKEN)}
if [ -z "$DISCORD_TOKEN" ]; then
    ask DISCORD_TOKEN "Discord bot token"
    [ -n "$DISCORD_TOKEN" ] || die "A bot token is required (Developer Portal > Bot > Reset Token)."
fi
case "$DISCORD_TOKEN" in
    *" "*) die "That token contains a space - copy it again from the Developer Portal." ;;
esac

BOT_OWNER_ID=${MIRACLE_OWNER:-$(existing BOT_OWNER_ID)}
if [ -z "$BOT_OWNER_ID" ]; then
    ask BOT_OWNER_ID "Your Discord user ID (owner)"
    case "$BOT_OWNER_ID" in
        ''|*[!0-9]*) die "The owner ID must be numbers only (Developer Mode > right click yourself > Copy User ID)." ;;
    esac
fi

# ---------------------------------------------------------------------------
# Network / commands
# ---------------------------------------------------------------------------
ask PREFIX "Command prefix" "$(fallback PREFIX '>')"

DEFAULT_HOST=$(existing PUBLIC_HOST)
[ -n "$DEFAULT_HOST" ] || DEFAULT_HOST=$(detect_ip)
ask PUBLIC_HOST "Public IP or hostname members connect to" "$DEFAULT_HOST"

ask SSH_PORT_BASE "First published port" "$(fallback SSH_PORT_BASE 22000)"

# ---------------------------------------------------------------------------
# Default machine specification (staff can pass a different size to `create`
# and change it later with `spec`)
# ---------------------------------------------------------------------------
ask VPS_RAM "Default RAM per machine in MB (8192 = 8 GB)" "$(fallback VPS_RAM 8192)"
ask VPS_CPUS "Default CPU cores per machine" "$(fallback VPS_CPUS 4)"
ask VPS_DISK "Default disk per machine in GB" "$(fallback VPS_DISK 150)"
ask MAX_VPS_PER_USER "Machines one member may own (0 = no limit)" \
    "$(fallback MAX_VPS_PER_USER 0)"

DEFAULT_OS=$(fallback DEFAULT_DISTRO debian13)
ask DEFAULT_DISTRO "Default OS (debian13 / debian12 / ubuntu2204 / ubuntu2404)" "$DEFAULT_OS"
case "$DEFAULT_DISTRO" in
    debian13|debian12|ubuntu2204|ubuntu2404) ;;
    *) die "Unknown OS '$DEFAULT_DISTRO' - use debian13, debian12, ubuntu2204 or ubuntu2404." ;;
esac

# ---------------------------------------------------------------------------
# Nodes: the local Docker socket, plus any extra hosts (optional)
# ---------------------------------------------------------------------------
ask NODES "Nodes, comma separated, first is the default" "$(fallback NODES main)"
NODE_ENV=""
OLD_IFS=$IFS
IFS=','
for node in $NODES; do
    name=$(printf '%s' "$node" | tr -d ' ')
    [ -n "$name" ] || continue
    key=$(upper "$name")
    if [ "$name" = "main" ]; then
        continue
    fi
    printf '\n'
    printf 'Node %s\n' "$name"
    host_var="NODE_${key}_DOCKER_HOST"
    ask "$host_var" "  Docker endpoint (ssh://root@host)" "$(existing "$host_var")"
    connect_var="NODE_${key}_CONNECT_HOST"
    ask "$connect_var" "  address members reach its guests on" "$(existing "$connect_var")"
    label_var="NODE_${key}_LABEL"
    ask "$label_var" "  label shown in the bot" "$(fallback "$label_var" "$name")"
    eval "host_value=\$$host_var"
    eval "connect_value=\$$connect_var"
    eval "label_value=\$$label_var"
    NODE_ENV="${NODE_ENV}${host_var}=${host_value}
${connect_var}=${connect_value}
${label_var}=${label_value}
"
done
IFS=$OLD_IFS

# ---------------------------------------------------------------------------
# Terminals
# ---------------------------------------------------------------------------
ask SSHX_MAX_SESSIONS "Max sshx terminals per machine (0 = unlimited)" \
    "$(fallback SSHX_MAX_SESSIONS 0)"

# ---------------------------------------------------------------------------
# Web panel: browser dashboard + live console.  Turn it off with PANEL_ENABLED.
# ---------------------------------------------------------------------------
generate_password() {
    LC_ALL=C tr -dc 'A-Za-z0-9' < /dev/urandom 2>/dev/null | head -c 18 || true
}

ask PANEL_ENABLED "Start the web panel (true/false)" "$(fallback PANEL_ENABLED true)"
ask PANEL_PORT "Web panel port" "$(fallback PANEL_PORT 8080)"
ask PANEL_USERNAME "Web panel staff username" "$(fallback PANEL_USERNAME admin)"
PANEL_PASSWORD=$(existing PANEL_PASSWORD)
if [ -z "$PANEL_PASSWORD" ]; then
    ask PANEL_PASSWORD "Web panel staff password (Enter = generate one)" ""
    [ -n "$PANEL_PASSWORD" ] || PANEL_PASSWORD=$(generate_password)
fi
ask PANEL_URL "Public panel URL (optional, Enter = http://PUBLIC_HOST:PANEL_PORT)" \
    "$(existing PANEL_URL)"

# ---------------------------------------------------------------------------
# Optional extras
# ---------------------------------------------------------------------------
ask ALERT_CHANNEL_ID "Alert channel ID (optional, Enter to skip)" "$(existing ALERT_CHANNEL_ID)"
ask GUILD_ID "Restrict to one server ID (optional, Enter to skip)" "$(existing GUILD_ID)"

# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------
[ -f "$ENV_FILE" ] && cp "$ENV_FILE" "$ENV_FILE.bak"

umask 077
cat > "$ENV_FILE" <<ENVEOF
# Miracle VM1 configuration - generated by scripts/setup-env.sh
DISCORD_TOKEN=$DISCORD_TOKEN
BOT_OWNER_ID=$BOT_OWNER_ID
PREFIX=$PREFIX
PUBLIC_HOST=$PUBLIC_HOST

# Default specification (a different size can be given to create/spec)
VPS_RAM=$VPS_RAM
VPS_CPUS=$VPS_CPUS
VPS_DISK=$VPS_DISK
MAX_VPS_PER_USER=$MAX_VPS_PER_USER

SSH_PORT_BASE=$SSH_PORT_BASE
PORT_SPAN=1000
BOOT_TIMEOUT=900
WATCH_INTERVAL=20
SUSPEND_ON_EXIT=true
SSHX_AUTO_INSTALL=true
SSHX_MAX_SESSIONS=$SSHX_MAX_SESSIONS

# Web panel (browser dashboard + live console). Log in with root and a
# machine's password, or with this staff account.
PANEL_ENABLED=$PANEL_ENABLED
PANEL_HOST=0.0.0.0
PANEL_PORT=$PANEL_PORT
PANEL_USERNAME=$PANEL_USERNAME
PANEL_PASSWORD=$PANEL_PASSWORD
PANEL_URL=$PANEL_URL

CONTAINER_PREFIX=MIRACLE
RESTART_POLICY=unless-stopped
VPS_TTL_DAYS=30
DEFAULT_DISTRO=$DEFAULT_DISTRO
LOG_LEVEL=INFO

# Nodes: the first one is the default. Extra nodes are configured below it.
NODES=$NODES
ENVEOF
[ -z "$NODE_ENV" ] || printf '%s' "$NODE_ENV" >> "$ENV_FILE"
[ -z "$ALERT_CHANNEL_ID" ] || printf 'ALERT_CHANNEL_ID=%s\n' "$ALERT_CHANNEL_ID" >> "$ENV_FILE"
[ -z "$GUILD_ID" ] || printf 'GUILD_ID=%s\n' "$GUILD_ID" >> "$ENV_FILE"
chmod 600 "$ENV_FILE"

MASKED=$(printf '%s' "$DISCORD_TOKEN" | cut -c1-6)
printf '\n'
say "Wrote $ENV_FILE"
printf '   token      %s...  (hidden)\n' "$MASKED"
printf '   owner      %s\n' "$BOT_OWNER_ID"
printf '   prefix     %s\n' "$PREFIX"
printf '   public     %s\n' "$PUBLIC_HOST"
printf '   machines   %s MB RAM / %s vCPU / %s GB disk (limit per member: %s)\n' \
    "$VPS_RAM" "$VPS_CPUS" "$VPS_DISK" "$MAX_VPS_PER_USER"
printf '   default OS %s\n' "$DEFAULT_DISTRO"
printf '   nodes      %s\n' "$NODES"
printf '   panel      %s (port %s, user %s)\n' "$PANEL_ENABLED" "$PANEL_PORT" "$PANEL_USERNAME"
printf '   panel pass %s\n\n' "$PANEL_PASSWORD"
printf '   panel url  http://%s:%s\n\n' "$PUBLIC_HOST" "$PANEL_PORT"

if systemctl is-active --quiet miracle 2>/dev/null; then
    say "The miracle service is running - restarting it to load the new values"
    systemctl restart miracle
elif [ -x "$APP_DIR/.venv/bin/python" ]; then
    say "Start the bot with:"
    printf '   nohup .venv/bin/python bot.py > miracle.log 2>&1 &\n'
else
    say "Next: install the dependencies and start the bot"
    printf '   sudo ./scripts/install.sh      # does everything, including this file\n'
fi
