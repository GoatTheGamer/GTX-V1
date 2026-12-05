#!/bin/sh
# Miracle VM1 - build the official operating-system images.
#
# Every image is built from the distribution's own cloud image, so what a
# member boots is stock Debian / Ubuntu (with cloud-init setting the root
# password and enabling SSH password login on first boot).
#
#   sudo ./scripts/build-images.sh
#
# Images are built for amd64 hosts.  Add more OSes with the same two lines at
# the bottom of this file.
set -eu

APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$APP_DIR"

DOCKER=${DOCKER_BIN:-docker}

say() { printf '\033[1;36m[miracle]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[miracle]\033[0m %s\n' "$*" >&2; exit 1; }

command -v "$DOCKER" >/dev/null 2>&1 || die "docker is not installed"
[ -f docker/Dockerfile ] || die "docker/Dockerfile is missing"
[ -f docker/entrypoint.sh ] || die "docker/entrypoint.sh is missing"

case "$(uname -m)" in
  x86_64|amd64) ;;
  *) die "these official images are built for amd64 hosts (this host is $(uname -m))" ;;
esac

build() {
  key=$1
  url=$2
  say "building miracle/official-$key"
  "$DOCKER" build \
    -f docker/Dockerfile \
    --build-arg BASE_URL="$url" \
    -t "miracle/official-$key" . \
    || die "could not build miracle/official-$key"
}

# Official sources only.
build debian13 "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2"
build debian12 "https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-genericcloud-amd64.qcow2"
build ubuntu2204 "https://cloud-images.ubuntu.com/jammy/current/jammy-server-cloudimg-amd64.img"
build ubuntu2404 "https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img"

say "done - the bot uses these automatically:"
"$DOCKER" images --format '  {{.Repository}}:{{.Tag}}  {{.Size}}' | grep '^  miracle/official-' || true
