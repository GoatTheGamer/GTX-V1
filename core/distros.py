"""The one machine type Miracle VM1 deploys: Debian 13 on QEMU/KVM.

It is a real virtual machine booted by `qemu-system-x86_64` with hardware
virtualisation (`/dev/kvm`), built as a qcow2 overlay on the official Debian 13
cloud image.  Nothing about it comes from a third-party container recipe.

    qemu-system-x86_64 -machine q35,accel=kvm -cpu host -smp 4 -m 8192 \\
      -drive file=disk.qcow2,if=virtio -drive file=seed.iso,media=cdrom \\
      -netdev user,hostfwd=tcp::22001-:22 -device virtio-net-pci \\
      -display none -qmp unix:qmp.sock -no-shutdown -daemonize
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Distro:
    id: str
    label: str
    brand_name: str
    brand_version: str
    image_name: str
    mirrors: tuple[str, ...]
    guest_ssh_port: int = 22  # sshd inside the guest


DEBIAN13 = Distro(
    id="debian-13",
    label="Debian 13 (KVM)",
    brand_name="Debian",
    brand_version="13",
    image_name="debian-13-genericcloud-amd64.qcow2",
    mirrors=(
        "https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2",
        "https://cdimage.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2",
        "https://cloud.debian.org/images/cloud/trixie/daily/latest/debian-13-genericcloud-amd64-daily.qcow2",
    ),
)

DISTROS: tuple[Distro, ...] = (DEBIAN13,)

BY_ID: dict[str, Distro] = {distro.id: distro for distro in DISTROS}
DEFAULT_DISTRO = DEBIAN13.id


def get_distro(distro_id: str) -> Distro:
    return BY_ID.get(distro_id, DEBIAN13)


def distro_label(distro_id: str) -> str:
    return get_distro(distro_id).label


def image_name(distro_id: str) -> str:
    """File name of the cloud image this machine boots from."""
    return get_distro(distro_id).image_name


__all__ = [
    "BY_ID",
    "DEBIAN13",
    "DEFAULT_DISTRO",
    "DISTROS",
    "Distro",
    "distro_label",
    "get_distro",
    "image_name",
]
