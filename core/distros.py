"""The operating systems the bot can deploy.

Images are built from the **official distribution cloud images**
(cloud.debian.org / cloud-images.ubuntu.com) by `scripts/build-images.sh`, and
carry the official QEMU guest agent + cloud-init setup so the container boots a
real, unmodified virtual machine.  Inside the guest `free -h`, `df -h` and
`neofetch` report the machine's own RAM, disk and CPU - never the host's.

Each distro carries a **list** of candidate tags.  The official image comes
first; if it has not been built yet the bot falls back to the older registry
images, so an existing install keeps working.  Override the first candidate
with `IMAGE_<DISTRO>=...` in `.env`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from core.emoji import icon


@dataclass(frozen=True)
class Distro:
    key: str
    label: str
    candidates: tuple[str, ...]
    brand_name: str
    brand_version: str
    release: str  # human text used in embeds
    emoji: str
    variant: str = "debian"  # debian | ubuntu, used for the guest OS check

    @property
    def image(self) -> str:
        return self.candidates[0]

    @property
    def short(self) -> str:
        return f"{self.brand_name} {self.brand_version}"


DISTROS: dict[str, Distro] = {
    "debian13": Distro(
        key="debian13",
        label="Debian 13",
        candidates=("miracle/official-debian13", "hopingboyz/debian13vm"),
        brand_name="Debian",
        brand_version="13",
        release="Trixie",
        emoji=icon("running"),
        variant="debian",
    ),
    "debian12": Distro(
        key="debian12",
        label="Debian 12",
        candidates=(
            "miracle/official-debian12",
            "hopingboyz/debain12",
            "hopingboyz/debian12vm",
            "hopingboyz/debian12",
        ),
        brand_name="Debian",
        brand_version="12",
        release="Bookworm",
        emoji=icon("off"),
        variant="debian",
    ),
    "ubuntu2204": Distro(
        key="ubuntu2204",
        label="Ubuntu 22.04 LTS",
        candidates=(
            "miracle/official-ubuntu2204",
            "hopingboyz/ubuntu22.04",
            "hopingboyz/ubuntuvm22.04",
            "hopingboyz/ubuntu22",
        ),
        brand_name="Ubuntu",
        brand_version="22.04",
        release="Jammy Jellyfish",
        emoji=icon("suspended"),
        variant="ubuntu",
    ),
    "ubuntu2404": Distro(
        key="ubuntu2404",
        label="Ubuntu 24.04 LTS",
        candidates=(
            "miracle/official-ubuntu2404",
            "hopingboyz/ubuntu",
            "hopingboyz/ubuntu24.04",
            "hopingboyz/ubuntuvm24.04",
            "hopingboyz/ubuntuvm",
        ),
        brand_name="Ubuntu",
        brand_version="24.04",
        release="Noble Numbat",
        emoji=icon("building"),
        variant="ubuntu",
    ),
}

DEFAULT_DISTRO = "debian13"
# Debian 13 first: it is the image that is verified to boot, so it is the default.
DISTRO_ORDER = ("debian13", "debian12", "ubuntu2204", "ubuntu2404")


def get_distro(key: str | None) -> Distro:
    return DISTROS.get((key or "").strip().lower(), DISTROS[DEFAULT_DISTRO])


def distro_label(key: str | None) -> str:
    return get_distro(key).label


def distro_choices() -> list[Distro]:
    return [DISTROS[key] for key in DISTRO_ORDER]


def candidates_for(key: str | None, override: str | None = None) -> tuple[str, ...]:
    """Candidate images for a distro, with an `.env` override in front."""
    distro = get_distro(key)
    ordered = ((override.strip(),) if override and override.strip() else ()) + distro.candidates
    seen: list[str] = []
    for image in ordered:
        if image not in seen:
            seen.append(image)
    return tuple(seen)


__all__ = [
    "DEFAULT_DISTRO",
    "DISTRO_ORDER",
    "DISTROS",
    "Distro",
    "candidates_for",
    "distro_choices",
    "distro_label",
    "get_distro",
]
