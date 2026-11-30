FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/app/data

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates tini \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY bot.py ./
COPY core ./core
COPY cogs ./cogs
# scripts/bootstrap-vps.sh is streamed into each VPS to install sshx.
COPY scripts ./scripts
# docker/vps-systemd.Dockerfile is the build recipe for the customer images
# (Ubuntu 22.04 / 24.04, Debian 12 / 13 with systemd + OpenSSH).
COPY docker ./docker

RUN mkdir -p /app/data && chmod +x /app/scripts/*.sh

# No systemd, no supervisord: the bot is PID 1 under tini and Docker keeps it
# alive with the restart policy.
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-u", "bot.py"]
