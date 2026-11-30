"""The operating systems a customer can choose.

Each entry is built into a local image (`miracle-vps:<id>`) from the official
vendor base image plus systemd and OpenSSH, so every VPS boots a real init
system instead of a bare container.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Distro:
    id: str
    label: str
    base: str


DISTROS: tuple[Distro, ...] = (
    Distro("ubuntu-22.04", "Ubuntu 22.04", "ubuntu:22.04"),
    Distro("ubuntu-24.04", "Ubuntu 24.04", "ubuntu:24.04"),
    Distro("debian-12", "Debian 12", "debian:12"),
    Distro("debian-13", "Debian 13", "debian:13"),
)

BY_ID: dict[str, Distro] = {distro.id: distro for distro in DISTROS}
DEFAULT_DISTRO = "debian-13"


def get_distro(distro_id: str) -> Distro:
    return BY_ID.get(distro_id, BY_ID[DEFAULT_DISTRO])


def distro_label(distro_id: str) -> str:
    return get_distro(distro_id).label


def image_tag(distro_id: str) -> str:
    return f"miracle-vps:{get_distro(distro_id).id}"


__all__ = [
    "BY_ID",
    "DEFAULT_DISTRO",
    "DISTROS",
    "Distro",
    "distro_label",
    "get_distro",
    "image_tag",
]
