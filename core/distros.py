"""The operating systems the bot can deploy.

Every image is a *QEMU-in-Docker* image from the `hopingboyz` collection: the
container boots a real virtual machine, so inside the guest `free -h`, `df -h`
and `neofetch` report the machine's own RAM, disk and CPU — never the host's.

Image names are defaults only.  Set `IMAGE_UBUNTU2404=...` (and friends) in
`.env` to point at a different tag without touching the code.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Distro:
    key: str
    label: str
    image: str
    brand_name: str
    brand_version: str
    release: str  # human text used in embeds
    emoji: str

    @property
    def short(self) -> str:
        return f"{self.brand_name} {self.brand_version}"


DISTROS: dict[str, Distro] = {
    "ubuntu2204": Distro(
        key="ubuntu2204",
        label="Ubuntu 22.04 LTS",
        image="hopingboyz/ubuntu22.04",
        brand_name="Ubuntu",
        brand_version="22.04",
        release="Jammy Jellyfish",
        emoji="🟠",
    ),
    "ubuntu2404": Distro(
        key="ubuntu2404",
        label="Ubuntu 24.04 LTS",
        image="hopingboyz/ubuntu",
        brand_name="Ubuntu",
        brand_version="24.04",
        release="Noble Numbat",
        emoji="🟤",
    ),
    "debian12": Distro(
        key="debian12",
        label="Debian 12",
        image="hopingboyz/debain12",
        brand_name="Debian",
        brand_version="12",
        release="Bookworm",
        emoji="🔴",
    ),
    "debian13": Distro(
        key="debian13",
        label="Debian 13",
        image="hopingboyz/debian13vm",
        brand_name="Debian",
        brand_version="13",
        release="Trixie",
        emoji="🟥",
    ),
}

DEFAULT_DISTRO = "debian13"
DISTRO_ORDER = ("ubuntu2204", "ubuntu2404", "debian12", "debian13")


def get_distro(key: str | None) -> Distro:
    return DISTROS.get((key or "").strip().lower(), DISTROS[DEFAULT_DISTRO])


def distro_label(key: str | None) -> str:
    return get_distro(key).label


def distro_choices() -> list[Distro]:
    return [DISTROS[key] for key in DISTRO_ORDER]
