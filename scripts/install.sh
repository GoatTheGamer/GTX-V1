#!/usr/bin/env bash
set -Eeuo pipefail
APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
ENV_FILE="$APP_DIR/.env"
VENV="$APP_DIR/.venv"
KEEP_ENV=0
NO_SERVICE=0
for arg in "$@"; do case "$arg" in --keep-env) KEEP_ENV=1;; --no-service) NO_SERVICE=1;; --help) echo 'Usage: sudo ./scripts/install.sh [--keep-env] [--no-service]'; exit 0;; *) echo "Unknown option: $arg"; exit 2;; esac; done
[[ $EUID -eq 0 ]] || { echo 'Run with sudo.'; exit 1; }
. /etc/os-release
case "${ID:-}" in ubuntu|debian) ;; *) echo "Supported hosts: Ubuntu/Debian (detected ${ID:-unknown})."; exit 1;; esac
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3 python3-venv python3-pip python3-dev build-essential curl ca-certificates
# Install Incus without installing Docker or KVM. Prefer distro packages; use Snap if available.
if ! command -v incus >/dev/null 2>&1; then
  if apt-cache show incus >/dev/null 2>&1; then
    apt-get install -y incus incus-client
  else
    if ! command -v snap >/dev/null 2>&1; then
      apt-get install -y snapd
      systemctl enable --now snapd.socket 2>/dev/null || true
      sleep 3
    fi
    command -v snap >/dev/null 2>&1 || { echo 'Could not install Snap. Install Incus from the official Incus repository and rerun.'; exit 1; }
    snap install incus
  fi
fi
if ! command -v incus >/dev/null 2>&1; then echo 'Incus binary not found after install.'; exit 1; fi
systemctl enable --now incus 2>/dev/null || systemctl enable --now snap.incus.daemon 2>/dev/null || true
if ! incus info >/dev/null 2>&1; then
  echo 'Initializing Incus default storage and private bridge...'
  incus admin init --auto
fi
incus info >/dev/null
if [[ ! -f "$ENV_FILE" || $KEEP_ENV -eq 0 ]]; then
  if [[ -f "$ENV_FILE" && $KEEP_ENV -eq 0 ]]; then cp "$ENV_FILE" "$ENV_FILE.backup.$(date +%Y%m%d%H%M%S)"; fi
  cp "$APP_DIR/.env.example" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  if [[ -t 0 ]]; then
    read -rp 'Discord bot token: ' token
    read -rp 'Bot owner Discord user ID: ' owner
    [[ -n "$token" && -n "$owner" ]] || { echo 'Token and owner ID are required; edit .env manually.'; exit 1; }
    sed -i "s|^DISCORD_TOKEN=.*|DISCORD_TOKEN=$token|; s|^BOT_OWNER_ID=.*|BOT_OWNER_ID=$owner|" "$ENV_FILE"
  else
    echo 'Created .env.example copy. Set DISCORD_TOKEN and BOT_OWNER_ID in .env before starting.'
  fi
fi
chmod 600 "$ENV_FILE"
python3 -m venv "$VENV"
"$VENV/bin/pip" install --upgrade pip
"$VENV/bin/pip" install -r "$APP_DIR/requirements.txt"
mkdir -p "$APP_DIR/data"
if [[ $NO_SERVICE -eq 0 ]]; then
  cat >/etc/systemd/system/miracle.service <<EOF
[Unit]
Description=Miracle Cloud Incus VPS Discord Bot
After=network-online.target incus.service snap.incus.daemon.service
Wants=network-online.target
[Service]
Type=simple
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
ExecStart=$VENV/bin/python $APP_DIR/bot.py
Restart=on-failure
RestartSec=5
User=root
[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now miracle.service
  echo 'Service installed: systemctl status miracle; journalctl -u miracle -f'
else
  echo "Install complete. Start manually: $VENV/bin/python $APP_DIR/bot.py"
fi
echo 'Done. Review .env and confirm the Incus storage pool supports 80 GiB root-disk quotas.'
