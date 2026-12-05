#!/bin/sh
# Miracle VM1 - boot one official cloud image as a real virtual machine.
#
# Environment (set by the bot when it creates the container):
#   RAM        megabytes of memory            (default 8192)
#   CPU        virtual cores                  (default 4)
#   DISK       gigabytes of disk              (default 150)
#   ROOT_PASS  root password for SSH          (required)
#   HOSTNAME   guest hostname                 (default miracle)
#
# The disk lives on the mounted volume (/vm/disk.qcow2) so it survives every
# container rebuild, just like a real server's disk survives a reboot.
set -eu

RAM="${RAM:-8192}"
CPU="${CPU:-4}"
DISK="${DISK:-150}"
ROOT_PASS="${ROOT_PASS:-${ROOT_PASSWORD:-}}"
GUEST_NAME="${HOSTNAME:-${MIRACLE_HOSTNAME:-miracle}}"
BASE="/opt/miracle/base.qcow2"
DISK_IMAGE="/vm/disk.qcow2"

if [ -z "$ROOT_PASS" ]; then
  echo "[miracle] ROOT_PASS is required" >&2
  exit 1
fi
if [ ! -f "$BASE" ]; then
  echo "[miracle] the official base image is missing from this build" >&2
  exit 1
fi

mkdir -p /vm

if [ ! -f "$DISK_IMAGE" ]; then
  echo "[miracle] creating a ${DISK} GB disk from the official image"
  qemu-img create -f qcow2 -b "$BASE" -F qcow2 "$DISK_IMAGE" "${DISK}G" >/dev/null
else
  echo "[miracle] reusing the existing disk"
  qemu-img resize "$DISK_IMAGE" "${DISK}G" >/dev/null 2>&1 || true
fi

# ---- cloud-init seed: root password, ssh password auth, hostname -----------
SEED_DIR="/tmp/miracle-seed"
rm -rf "$SEED_DIR"
mkdir -p "$SEED_DIR"

cat > "$SEED_DIR/meta-data" <<EOF
instance-id: miracle-${GUEST_NAME}
local-hostname: ${GUEST_NAME}
EOF

cat > "$SEED_DIR/user-data" <<EOF
#cloud-config
hostname: ${GUEST_NAME}
fqdn: ${GUEST_NAME}
preserve_hostname: false
manage_etc_hosts: true
ssh_pwauth: true
disable_root: false
users:
  - name: root
    lock_passwd: false
chpasswd:
  expire: false
  list: |
    root:${ROOT_PASS}
runcmd:
  - [ sh, -c, "sed -i 's/^#*PermitRootLogin.*/PermitRootLogin yes/' /etc/ssh/sshd_config; sed -i 's/^#*PasswordAuthentication.*/PasswordAuthentication yes/' /etc/ssh/sshd_config; systemctl restart ssh 2>/dev/null || systemctl restart sshd 2>/dev/null || true" ]
EOF

genisoimage -quiet -output /tmp/miracle-seed.iso -volid cidata -joliet -rock \
  "$SEED_DIR/user-data" "$SEED_DIR/meta-data"

# ---- boot -----------------------------------------------------------------
ACCEL=""
if [ -w /dev/kvm ]; then
  ACCEL="-enable-kvm -cpu host"
else
  echo "[miracle] /dev/kvm is not available - running without hardware acceleration"
fi

echo "[miracle] booting ${GUEST_NAME}: ${CPU} vCPU · ${RAM} MB RAM · ${DISK} GB disk"

exec qemu-system-x86_64 \
  $ACCEL \
  -m "$RAM" \
  -smp "$CPU" \
  -name "$GUEST_NAME" \
  -drive file="$DISK_IMAGE",if=virtio,format=qcow2,cache=writeback,discard=unmap \
  -drive file=/tmp/miracle-seed.iso,media=cdrom,readonly=on \
  -nic user,model=virtio-net-pci,hostfwd=tcp::2222-:22 \
  -display none -monitor none -serial stdio
