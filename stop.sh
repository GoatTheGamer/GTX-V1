#!/usr/bin/env bash
# Stop GoatTheBot (the background python3 bot.py process).
set -Eeuo pipefail
DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

if [ ! -f data/bot.pid ]; then
  echo "No PID file. The bot is not running from start.sh."
  exit 0
fi

pid="$(cat data/bot.pid 2>/dev/null || true)"
if [ -n "${pid}" ] && kill -0 "${pid}" 2>/dev/null; then
  kill "${pid}"
  sleep 2
  echo "Bot stopped (PID ${pid})."
else
  echo "The bot was not running."
fi
rm -f data/bot.pid

# A second copy started by hand answers every command twice. Stop it too.
for other in $(pgrep -f 'python3?.*bot\.py' 2>/dev/null || true); do
  [ "${other}" = "$$" ] && continue
  if [ "$(readlink -f "/proc/${other}/cwd" 2>/dev/null || true)" = "${DIR}" ]; then
    kill "${other}" 2>/dev/null || true
    echo "Stopped an extra bot copy (PID ${other})."
  fi
done
