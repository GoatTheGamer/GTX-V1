#!/usr/bin/env bash
set -Eeuo pipefail
# Install and initialize the Incus system-container runtime. This does not install Docker or KVM.
if [[ ${EUID} -ne 0 ]]; then echo 'Run with sudo: sudo ./scripts/install-incus.sh'; exit 1; fi
. /etc/os-release
case "${ID:-}" in ubuntu|debian) ;; *) echo "Supported hosts: Ubuntu or Debian (detected ${ID:-unknown})."; exit 1;; esac
export DEBIAN_FRONTEND=noninteractive
apt-get update
# Incus is packaged on current Ubuntu releases; Debian may need the Incus package source.
if apt-cache show incus >/dev/null 2>&1; then
  apt-get install -y incus incus-client
elif command -v snap >/dev/null 2>&1; then
  snap install incus
else
  echo 'Incus package not found. Install Incus from its official repository for this OS, then rerun.'; exit 1
fi
if ! command -v incus >/dev/null 2>&1; then echo 'Incus executable is still unavailable after installation.'; exit 1; fi
systemctl enable --now incus 2>/dev/null || systemctl enable --now snap.incus.daemon 2>/dev/null || true
if ! incus info >/dev/null 2>&1; then
  echo 'Initializing Incus with its automatic local storage pool and private bridge...'
  incus admin init --auto
fi
incus info >/dev/null
echo 'Incus is installed. Verify `incus storage list` and `incus network list` before launching VPS instances.'
echo 'Disk quotas depend on the storage driver; ZFS/Btrfs/LVM support quotas better than a plain directory pool.'
