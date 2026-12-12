# GoatTheBot bot image. The bot talks to Docker and QEMU on the host.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DB_PATH=/app/data/goatthebot.db

# docker CLI + QEMU/KVM tools + ssh client (used to start sshx in a VM)
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      docker.io ca-certificates curl openssh-client \
      qemu-system-x86 qemu-utils genisoimage \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
RUN mkdir -p /app/data /app/logs

CMD ["python3", "bot.py"]
