"""Runtime configuration for Miracle VM1.

Every value can be overridden from the environment (or a `.env` file next to
bot.py).  `scripts/setup-env.sh` asks for them one by one and writes that file.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from core.distros import DEFAULT_DISTRO, DISTROS, candidates_for

# The .env always lives next to bot.py, whatever directory the bot is started
# from (systemd, nohup, a shell in /).
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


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


def _data_dir(raw: str) -> Path:
    path = Path(raw).expanduser()
    return path if path.is_absolute() else (BASE_DIR / path)


def _env_color(name: str, default: int) -> int:
    """Read a `#RRGGBB` (or `RRGGBB`) colour, falling back to `default`."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    text = raw.strip().lstrip("#")
    try:
        return int(text, 16) & 0xFFFFFF
    except ValueError:
        return default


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
    """One host the bot can deploy on.

    `docker_host` empty means the local Docker socket.  Set it to
    `ssh://root@10.0.0.5` (or `tcp://10.0.0.5:2376`) to use a second machine:
    the bot drives that host's Docker daemon and reaches the guests over
    `connect_host`.
    """

    name: str
    label: str
    docker_host: str = ""
    connect_host: str = ""
    max_vps: int = 0  # 0 = no limit

    @property
    def remote(self) -> bool:
        return bool(self.docker_host)

    @property
    def host_for_guests(self) -> str:
        return self.connect_host or "127.0.0.1"


def _node_env(name: str, suffix: str) -> str:
    return os.getenv(f"NODE_{re.sub(r'[^A-Z0-9]', '_', name.upper())}_{suffix}", "").strip()


def _parse_nodes(raw: str) -> tuple[Node, ...]:
    nodes: list[Node] = []
    seen: set[str] = set()
    for chunk in re.split(r"[,;]", raw or ""):
        name = chunk.strip().split("=", 1)[0].strip().lower()
        if not name or name in seen:
            continue
        seen.add(name)
        nodes.append(
            Node(
                name=name,
                label=_node_env(name, "LABEL") or name.replace("-", " ").replace("_", " ").title(),
                docker_host=_node_env(name, "DOCKER_HOST"),
                connect_host=_node_env(name, "CONNECT_HOST"),
                max_vps=int(_node_env(name, "MAX") or 0),
            )
        )
    return tuple(nodes or [Node("main", "Main")])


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
    auto_recover: bool
    alert_channel: int | None
    guild_id: int | None
    nodes: tuple[Node, ...]
    default_distro: str
    restart_policy: str
    boot_timeout: int
    sshx_auto_install: bool
    sshx_max_sessions: int  # 0 = unlimited
    max_vps_per_user: int  # 0 = unlimited
    stats_refresh: int
    # Branding - every string below is yours to change in .env.
    bot_name: str
    footer_text: str
    brand_color: int
    images: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "Settings":
        token = _env("DISCORD_TOKEN")
        raw_owner = _env("BOT_OWNER_ID")
        try:
            owner_id = int(raw_owner)
        except ValueError as exc:
            raise RuntimeError(f"BOT_OWNER_ID must be a Discord user ID, got {raw_owner!r}") from exc

        images: dict[str, str] = {}
        for key in DISTROS:
            override = os.getenv(f"IMAGE_{key.upper()}")
            images[key] = candidates_for(key, override)[0]

        distro_key = (_env("DEFAULT_DISTRO", DEFAULT_DISTRO) or DEFAULT_DISTRO).lower()
        if distro_key not in DISTROS:
            distro_key = DEFAULT_DISTRO

        ram = _env_int("VPS_RAM", 8 * 1024)  # megabytes
        cores = _env_int("VPS_CPUS", 4)
        disk = _env_int("VPS_DISK", 150)  # gigabytes
        if min(ram, cores, disk) <= 0:
            raise RuntimeError("VPS_RAM, VPS_CPUS and VPS_DISK must be greater than zero.")

        return cls(
            token=token,
            owner_id=owner_id,
            prefix=_env("PREFIX", ">") or ">",
            public_host=_env("PUBLIC_HOST", ""),
            data_dir=_data_dir(_env("DATA_DIR", "data")),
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
            auto_recover=_env_bool("AUTO_RECOVER", True),
            alert_channel=_env_optional_int("ALERT_CHANNEL_ID"),
            guild_id=_env_optional_int("GUILD_ID"),
            nodes=_parse_nodes(_env("NODES", "main")),
            default_distro=distro_key,
            restart_policy=_env("RESTART_POLICY", "unless-stopped") or "unless-stopped",
            boot_timeout=max(120, _env_int("BOOT_TIMEOUT", 900)),
            sshx_auto_install=_env_bool("SSHX_AUTO_INSTALL", True),
            sshx_max_sessions=max(0, _env_int("SSHX_MAX_SESSIONS", 0)),
            max_vps_per_user=max(0, _env_int("MAX_VPS_PER_USER", 0)),
            stats_refresh=max(0, _env_int("STATS_REFRESH", 0)),
            bot_name=_env("BOT_NAME", "MIRACLE VM1") or "MIRACLE VM1",
            footer_text=_env("FOOTER_TEXT", "premium machines · Docker + KVM") or "",
            brand_color=_env_color("BRAND_COLOR", 0x8B5CF6),
            images=images,
        )

    # ------------------------------------------------------------- helpers
    @property
    def display_host(self) -> str:
        return self.public_host or "your-server-ip"

    @property
    def default_node(self) -> str:
        return self.nodes[0].name

    @property
    def multi_node(self) -> bool:
        return len(self.nodes) > 1

    def node(self, name: str | None) -> Node:
        return next((node for node in self.nodes if node.name == (name or "")), self.nodes[0])

    def candidate_images(self, distro: str) -> tuple[str, ...]:
        override = os.getenv(f"IMAGE_{distro.upper()}")
        return candidates_for(distro, override)

    def image_for(self, distro: str) -> str:
        return self.candidate_images(distro)[0]

    @property
    def spec_line(self) -> str:
        ram = f"{self.vps_ram / 1024:g} GB" if self.vps_ram >= 1024 else f"{self.vps_ram} MB"
        return f"{ram} RAM · {self.vps_cores} vCPU · {self.vps_disk} GB SSD"


__all__ = ["Node", "Settings"]
