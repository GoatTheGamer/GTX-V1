#!/usr/bin/env bash
# Start GoatTheBot in the background with python3 bot.py (no systemd).
set -Eeuo pipefail
DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

if [ -f data/bot.pid ]; then
  pid="$(cat data/bot.pid 2>/dev/null || true)"
  if [ -n "${pid}" ] && kill -0 "${pid}" 2>/dev/null; then
    echo "The bot already runs with PID ${pid}."
    exit 0
  fi
fi

mkdir -p logs data
nohup .venv/bin/python bot.py >> logs/bot.log 2>&1 &
echo $! > data/bot.pid
sleep 3
if kill -0 "$(cat data/bot.pid)" 2>/dev/null; then
  echo "Bot started: PID $(cat data/bot.pid)"
  echo "Log: tail -n 40 $DIR/logs/bot.log"
else
  echo "The bot stopped at once. Last log lines:"
  tail -n 25 logs/bot.log || true
  exit 1
fi
