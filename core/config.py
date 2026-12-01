"""Runtime configuration for Miracle VM1.

Every value can be overridden from the environment (or a .env file next to
bot.py).  `scripts/install.sh` writes that file for you and asks for the values
it cannot guess.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from core.distros import DEFAULT_DISTRO, DISTROS

load_dotenv()


def _env(name: str, default: str | None = None) -> str:
    value = os.getenv(name, default)
    if value is None:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value.strip()


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_optional_int(name: str) -> int | None:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from exc


@dataclass(frozen=True)
class Node:
    """One physical host the bot deploys on (a label only)."""

    name: str

    @property
    def label(self) -> str:
        return self.name.replace("-", " ").replace("_", " ").title()


def _parse_nodes(raw: str) -> tuple[Node, ...]:
    nodes: list[Node] = []
    seen: set[str] = set()
    for chunk in re.split(r"[,;]", raw or ""):
        name = chunk.strip().split("=", 1)[0].strip().lower()
        if not name or name in seen:
            continue
        seen.add(name)
        nodes.append(Node(name=name))
    return tuple(nodes or [Node("main")])


@dataclass(frozen=True)
class Settings:
    """Immutable snapshot of the bot configuration."""

    token: str
    owner_id: int
    prefix: str
    public_host: str
    data_dir: Path
    docker_bin: str
    container_prefix: str
    log_level: str
    vps_ttl_days: int
    # One specification for every machine.
    vps_ram: int
    vps_cores: int
    vps_disk: int
    ssh_port_base: int
    port_span: int
    watch_interval: int
    suspend_on_exit: bool
    alert_channel: int | None
    guild_id: int | None
    nodes: tuple[Node, ...]
    default_distro: str
    restart_policy: str
    boot_timeout: int
    sshx_auto_install: bool
    images: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "Settings":
        token = _env("DISCORD_TOKEN")
        raw_owner = _env("BOT_OWNER_ID")
        try:
            owner_id = int(raw_owner)
        except ValueError as exc:
            raise RuntimeError(f"BOT_OWNER_ID must be a Discord user ID, got {raw_owner!r}") from exc

        images = {key: distro.image for key, distro in DISTROS.items()}
        for key in DISTROS:
            override = os.getenv(f"IMAGE_{key.upper()}")
            if override and override.strip():
                images[key] = override.strip()

        distro_key = (_env("DEFAULT_DISTRO", DEFAULT_DISTRO) or DEFAULT_DISTRO).lower()
        if distro_key not in DISTROS:
            distro_key = DEFAULT_DISTRO

        ram = _env_int("VPS_RAM", 128 * 1024)  # megabytes
        cores = _env_int("VPS_CPUS", 4)
        disk = _env_int("VPS_DISK", 150)  # gigabytes
        if min(ram, cores, disk) <= 0:
            raise RuntimeError("VPS_RAM, VPS_CPUS and VPS_DISK must be greater than zero.")

        return cls(
            token=token,
            owner_id=owner_id,
            prefix=_env("PREFIX", ">") or ">",
            public_host=_env("PUBLIC_HOST", ""),
            data_dir=Path(_env("DATA_DIR", "data")).expanduser(),
            docker_bin=_env("DOCKER_BIN", "docker") or "docker",
            container_prefix=(_env("CONTAINER_PREFIX", "MIRACLE") or "MIRACLE").upper(),
            log_level=_env("LOG_LEVEL", "INFO").upper(),
            vps_ttl_days=max(1, _env_int("VPS_TTL_DAYS", 30)),
            vps_ram=ram,
            vps_cores=cores,
            vps_disk=disk,
            ssh_port_base=_env_int("SSH_PORT_BASE", 22000),
            port_span=max(16, _env_int("PORT_SPAN", 1000)),
            watch_interval=max(5, _env_int("WATCH_INTERVAL", 20)),
            suspend_on_exit=_env_bool("SUSPEND_ON_EXIT", True),
            alert_channel=_env_optional_int("ALERT_CHANNEL_ID"),
            guild_id=_env_optional_int("GUILD_ID"),
            nodes=_parse_nodes(_env("NODES", "main")),
            default_distro=distro_key,
            restart_policy=_env("RESTART_POLICY", "unless-stopped") or "unless-stopped",
            boot_timeout=max(120, _env_int("BOOT_TIMEOUT", 900)),
            sshx_auto_install=_env_bool("SSHX_AUTO_INSTALL", True),
            images=images,
        )

    # ------------------------------------------------------------- helpers
    @property
    def display_host(self) -> str:
        return self.public_host or "your-server-ip"

    @property
    def default_node(self) -> str:
        return self.nodes[0].name

    def node(self, name: str) -> Node:
        return next((node for node in self.nodes if node.name == name), self.nodes[0])

    def image_for(self, distro: str) -> str:
        return self.images.get(distro, DISTROS[DEFAULT_DISTRO].image)

    @property
    def spec_line(self) -> str:
        return f"{self.vps_ram // 1024} GB RAM · {self.vps_cores} vCPU · {self.vps_disk} GB disk"
