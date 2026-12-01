"""The software a customer can deploy.

There is exactly one: **Debian 13 (KVM)**.  It is a real hardware-virtualised
machine, not a container pretending to be one — the image boots QEMU with
`/dev/kvm`, gives it its own disk, and exposes the console through noVNC on
port 6080.

The image is the public one from the deployment recipe:

    docker run -d --device /dev/kvm -p 6080:6080 -p 2026:2222 -p 8006:8006 \\
      -v debian13_data:/vm -e RAM=8192 -e CPU=4 -e DISK=64 \\
      -e ROOT_PASS=... -e VNC_PASS=... \\
      -e BRAND_NAME="Debian" -e BRAND_VERSION="13" hopingboyz/debian13vm
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Distro:
    id: str
    label: str
    image: str
    brand_name: str
    brand_version: str
    ssh_port: int = 2222  # the VM's sshd, as published inside the container
    vnc_port: int = 6080  # noVNC console inside the container
    web_port: int = 8006  # the image's own web panel


DEBIAN13 = Distro(
    id="debian-13",
    label="Debian 13 (KVM)",
    image="hopingboyz/debian13vm",
    brand_name="Debian",
    brand_version="13",
)

DISTROS: tuple[Distro, ...] = (DEBIAN13,)

BY_ID: dict[str, Distro] = {distro.id: distro for distro in DISTROS}
DEFAULT_DISTRO = DEBIAN13.id


def get_distro(distro_id: str) -> Distro:
    return BY_ID.get(distro_id, DEBIAN13)


def distro_label(distro_id: str) -> str:
    return get_distro(distro_id).label


def image_ref(distro_id: str) -> str:
    """The Docker image a VPS of this software runs."""
    return get_distro(distro_id).image


# Kept for older callers/bookmarks: the image is no longer built locally.
image_tag = image_ref


__all__ = [
    "BY_ID",
    "DEBIAN13",
    "DEFAULT_DISTRO",
    "DISTROS",
    "Distro",
    "distro_label",
    "get_distro",
    "image_ref",
    "image_tag",
]
