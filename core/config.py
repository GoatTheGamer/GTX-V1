"""Runtime configuration for Miracle VM1.

Every value can be overridden from the environment (or a .env file next to
bot.py).  See .env.example for a documented list.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from core.distros import DEFAULT_DISTRO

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
    """One physical host the bot deploys on.

    The bot manages the machine it runs on, so a node is only a label shown in
    the wizard (`main`, `node-2`, ...).
    """

    name: str

    @property
    def label(self) -> str:
        return self.name.replace("-", " ").replace("_", " ").title()


def _parse_nodes(raw: str) -> tuple[Node, ...]:
    nodes: list[Node] = []
    seen: set[str] = set()
    for chunk in re.split(r"[,;]", raw or ""):
        item = chunk.strip()
        if not item:
            continue
        name = item.split("=", 1)[0].strip().lower()
        if not name or name in seen:
            continue
        seen.add(name)
        nodes.append(Node(name=name))
    if not nodes:
        nodes.append(Node("main"))
    return tuple(nodes)


@dataclass(frozen=True)
class Settings:
    """Immutable snapshot of the bot configuration."""

    token: str
    owner_id: int
    prefix: str
    public_host: str
    data_dir: Path
    vm_dir: Path
    image_dir: Path
    qemu_bin: str
    qemu_img_bin: str
    qemu_accel: str
    log_level: str
    vps_ttl_days: int
    ram_min: int
    ram_max: int
    cpu_min: int
    cpu_max: int
    disk_min: int
    disk_max: int
    ssh_port_base: int
    port_span: int
    watch_interval: int
    suspend_on_exit: bool
    alert_channel: int | None
    guild_id: int | None
    nodes: tuple[Node, ...]
    default_distro: str

    @classmethod
    def from_env(cls) -> "Settings":
        token = _env("DISCORD_TOKEN")
        raw_owner = _env("BOT_OWNER_ID")
        try:
            owner_id = int(raw_owner)
        except ValueError as exc:
            raise RuntimeError(f"BOT_OWNER_ID must be a Discord user ID, got {raw_owner!r}") from exc

        # Sellable plans: 1 GB .. 128 GB RAM, 1 .. 16 cores, 8 .. 500 GB disk.
        ram_min = _env_int("RAM_MIN", 1024)
        ram_max = _env_int("RAM_MAX", 128 * 1024)
        cpu_min = _env_int("CPU_MIN", 1)
        cpu_max = _env_int("CPU_MAX", 16)
        disk_min = _env_int("DISK_MIN", 8)
        disk_max = _env_int("DISK_MAX", 500)
        if ram_min >= ram_max or cpu_min >= cpu_max or disk_min >= disk_max:
            raise RuntimeError("Resource MIN values must be smaller than MAX values.")

        return cls(
            token=token,
            owner_id=owner_id,
            prefix=_env("PREFIX", ">") or ">",
            public_host=_env("PUBLIC_HOST", ""),
            data_dir=Path(_env("DATA_DIR", "data")).expanduser(),
            vm_dir=Path(_env("VM_DIR", "/var/lib/miracle/vms")).expanduser(),
            image_dir=Path(_env("IMAGE_DIR", "/var/lib/miracle/images")).expanduser(),
            qemu_bin=_env("QEMU_BIN", "qemu-system-x86_64") or "qemu-system-x86_64",
            qemu_img_bin=_env("QEMU_IMG_BIN", "qemu-img") or "qemu-img",
            qemu_accel=_env("QEMU_ACCEL", "kvm") or "kvm",
            log_level=_env("LOG_LEVEL", "INFO").upper(),
            vps_ttl_days=max(1, _env_int("VPS_TTL_DAYS", 30)),
            ram_min=ram_min,
            ram_max=ram_max,
            cpu_min=cpu_min,
            cpu_max=cpu_max,
            disk_min=disk_min,
            disk_max=disk_max,
            ssh_port_base=_env_int("SSH_PORT_BASE", 22000),
            port_span=max(10, _env_int("PORT_SPAN", 1000)),
            watch_interval=max(5, _env_int("WATCH_INTERVAL", 20)),
            suspend_on_exit=_env_bool("SUSPEND_ON_EXIT", True),
            alert_channel=_env_optional_int("ALERT_CHANNEL_ID"),
            guild_id=_env_optional_int("GUILD_ID"),
            nodes=_parse_nodes(_env("NODES", "main")),
            default_distro=_env("DEFAULT_DISTRO", DEFAULT_DISTRO),
        )

    @property
    def display_host(self) -> str:
        return self.public_host or "your-server-ip"

    @property
    def default_node(self) -> str:
        return self.nodes[0].name

    def node(self, name: str) -> Node:
        for node in self.nodes:
            if node.name == name:
                return node
        return self.nodes[0]
