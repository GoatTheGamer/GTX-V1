# GoathTheBot - official OS image
#
# One container = one real virtual machine, booted from the *official*
# distribution cloud image (Debian / Ubuntu).  Built by scripts/build-images.sh:
#
#   docker build -f docker/Dockerfile \
#     --build-arg BASE_URL=https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2 \
#     -t miracle/official-debian13 .
#
FROM debian:13-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      qemu-system-x86 \
      qemu-utils \
      genisoimage \
      curl \
      ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# The official cloud image, converted to qcow2 so per-machine disks can use it
# as a read-only backing file (instant clones, no copying gigabytes).
ARG BASE_URL
ARG BASE_NAME=base.raw
RUN test -n "$BASE_URL" \
 && mkdir -p /opt/goath \
 && curl -fsSL --retry 3 --retry-delay 3 -o "/opt/goath/$BASE_NAME" "$BASE_URL" \
 && qemu-img convert -O qcow2 "/opt/goath/$BASE_NAME" /opt/goath/base.qcow2 \
 && rm -f "/opt/goath/$BASE_NAME" \
 && qemu-img info /opt/goath/base.qcow2

COPY docker/entrypoint.sh /usr/local/bin/goath-vm
RUN chmod 0755 /usr/local/bin/goath-vm

VOLUME ["/vm"]
EXPOSE 2222
ENTRYPOINT ["/usr/local/bin/goath-vm"]
