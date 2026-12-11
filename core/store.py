"""Tiny JSON store for VM records and the staff list.

The bot is a single process, so an in-memory dict guarded by an asyncio lock
plus an atomic JSON file is plenty (and survives restarts).  Secrets stay in
this file, so it must never be committed or published.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from core.distros import DEFAULT_DISTRO
from core.utils import parse_dt, utcnow

log = logging.getLogger("miracle.store")

SCHEMA_VERSION = 9

STATE_RUNNING = "running"
STATE_SUSPENDED = "suspended"
STATE_OFF = "off"
STATE_INSTALLING = "installing"


@dataclass
class Session:
    """One live sshx terminal inside a machine.

    Machines accept as many as you start - the old code killed the previous
    session on every press, which is why only one ever worked.
    """

    id: str
    url: str
    started_at: str = ""
    opened_by: int = 0
    pid: int = 0

    def started_dt(self):
        return parse_dt(self.started_at)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Session":
        return cls(
            id=str(data.get("id") or ""),
            url=str(data.get("url") or ""),
            started_at=str(data.get("started_at") or ""),
            opened_by=int(data.get("opened_by") or 0),
            pid=int(data.get("pid") or 0),
        )


@dataclass
class VPS:
    """One deployed virtual machine (one Docker container)."""

    name: str
    owner_id: int
    ram: int  # megabytes handed to the VM
    cores: int
    disk: int  # gigabytes
    renew: bool
    root_pass: str
    ssh_port: int = 0
    alt_port: int = 0  # second published port, for images whose sshd is on 22
    distro: str = DEFAULT_DISTRO
    node: str = "main"
    container: str = ""
    volume: str = ""
    image: str = ""
    hostname: str = ""
    created_at: str = ""
    expires_at: str | None = None
    state: str = STATE_INSTALLING
    last_state: str = "unknown"
    suspended_at: str | None = None
    suspend_reason: str = ""
    exit_events: int = 0
    restarts_seen: int = 0
    sshx_installed: bool = False
    sessions: list[Session] = field(default_factory=list)
    guest_os: str = ""
    runner_up: str = ""  # next image to try when the current one will not boot

    # ------------------------------------------------------------ timestamps
    def created_dt(self):
        return parse_dt(self.created_at)

    def expires_dt(self):
        return parse_dt(self.expires_at)

    def suspended_dt(self):
        return parse_dt(self.suspended_at)

    def is_expired(self) -> bool:
        expires = self.expires_dt()
        return bool(expires and expires <= utcnow())

    @property
    def is_suspended(self) -> bool:
        return self.state == STATE_SUSPENDED

    @property
    def prompt(self) -> str:
        return f"root@{self.hostname or self.name.lower()}:~#"

    @property
    def live_sessions(self) -> list[Session]:
        return [session for session in self.sessions if session.url]

    def to_dict(self) -> dict[str, Any]:
        data = {key: getattr(self, key) for key in self.__dataclass_fields__}
        data["sessions"] = [asdict(session) for session in self.sessions]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VPS":
        known = set(cls.__dataclass_fields__)
        payload = {key: value for key, value in data.items() if key in known and key != "sessions"}
        payload.setdefault("state", STATE_RUNNING)
        if not payload.get("state"):
            payload["state"] = STATE_RUNNING
        payload.setdefault("root_pass", "")
        if not payload.get("container"):
            payload["container"] = payload.get("name", "")

        sessions: list[Session] = []
        for raw in data.get("sessions") or []:
            try:
                sessions.append(Session.from_dict(raw))
            except (TypeError, ValueError):
                log.warning("Skipping malformed sshx session on %s", payload.get("name"))
        # Older records kept a single link - keep it as the first session.
        legacy = data.get("sshx_url")
        if legacy and not any(session.url == legacy for session in sessions):
            sessions.insert(
                0,
                Session(
                    id="legacy",
                    url=str(legacy),
                    started_at=str(data.get("sshx_url_at") or ""),
                ),
            )
        payload["sessions"] = sessions
        return cls(**payload)


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()
        self._vps: dict[str, VPS] = {}
        self._admins: set[int] = set()
        self._meta: dict[str, Any] = {}

    # ------------------------------------------------------------------ load
    async def load(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            await self.save()
            return

        def _read() -> dict[str, Any]:
            try:
                return json.loads(self.path.read_text("utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                log.error("Could not read %s: %s", self.path, exc)
                return {}

        data = await asyncio.to_thread(_read)
        self._vps = {}
        for raw in data.get("vps", []) or []:
            try:
                vps = VPS.from_dict(raw)
            except TypeError:
                log.warning("Skipping malformed VPS record: %s", raw)
                continue
            self._vps[vps.name] = vps
        self._admins = {int(value) for value in data.get("admins", []) or [] if str(value).isdigit()}
        meta = data.get("meta") or {}
        self._meta = {str(key): value for key, value in meta.items()} if isinstance(meta, dict) else {}
        log.info("Loaded %d VM record(s) and %d admin(s)", len(self._vps), len(self._admins))

    async def save(self) -> None:
        async with self._lock:
            await self._write_locked()

    async def _write_locked(self) -> None:
        payload = {
            "version": SCHEMA_VERSION,
            "admins": sorted(self._admins),
            "meta": self._meta,
            "vps": [vps.to_dict() for vps in self._vps.values()],
        }

        def _write() -> None:
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, indent=2), "utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)

        await asyncio.to_thread(_write)

    # ------------------------------------------------------------------ read
    def get(self, name: str) -> VPS | None:
        return self._vps.get(name.upper()) or self._vps.get(name)

    def all(self) -> list[VPS]:
        return list(self._vps.values())

    def vps_for(self, owner_id: int) -> VPS | None:
        """The newest machine of one owner (a member may own several)."""
        mine = self.vps_all_for(owner_id)
        return mine[-1] if mine else None

    def vps_all_for(self, owner_id: int) -> list[VPS]:
        """Every machine one member owns, oldest first."""
        mine = [vps for vps in self._vps.values() if vps.owner_id == int(owner_id)]
        return sorted(mine, key=lambda item: item.created_at or "")

    def owned_count(self, owner_id: int) -> int:
        return len(self.vps_all_for(owner_id))

    def by_container(self, container: str) -> VPS | None:
        return next((vps for vps in self._vps.values() if vps.container == container), None)

    def used_ports(self) -> set[int]:
        return {
            port
            for vps in self._vps.values()
            for port in (vps.ssh_port, vps.alt_port)
            if port
        }

    def on_node(self, node: str) -> list[VPS]:
        return [vps for vps in self._vps.values() if (vps.node or "main") == node]

    # --------------------------------------------------------------- meta
    def meta_get(self, key: str, default: Any = None) -> Any:
        return self._meta.get(key, default)

    async def meta_set(self, key: str, value: Any) -> None:
        async with self._lock:
            if value is None:
                self._meta.pop(key, None)
            else:
                self._meta[key] = value
            await self._write_locked()

    @property
    def default_hostname(self) -> str:
        """Hostname handed to new machines (set with `>default hostname`)."""
        return str(self._meta.get("default_hostname") or "")

    def is_admin(self, user_id: int) -> bool:
        return int(user_id) in self._admins

    def admins(self) -> list[int]:
        return sorted(self._admins)

    def counts(self) -> dict[str, int]:
        counts = {STATE_RUNNING: 0, STATE_SUSPENDED: 0, STATE_OFF: 0}
        for vps in self._vps.values():
            counts[vps.state] = counts.get(vps.state, 0) + 1
        return counts

    # ----------------------------------------------------------------- write
    async def add(self, vps: VPS) -> None:
        async with self._lock:
            self._vps[vps.name] = vps
            await self._write_locked()

    async def remove(self, name: str) -> bool:
        async with self._lock:
            removed = self._vps.pop(name, None)
            if removed is not None:
                await self._write_locked()
            return removed is not None

    async def update(self, name: str, **fields: Any) -> VPS | None:
        async with self._lock:
            vps = self._vps.get(name)
            if vps is None:
                return None
            for key, value in fields.items():
                if hasattr(vps, key):
                    setattr(vps, key, value)
            await self._write_locked()
            return vps

    async def add_session(self, name: str, session: Session) -> VPS | None:
        async with self._lock:
            vps = self._vps.get(name)
            if vps is None:
                return None
            vps.sessions = [item for item in vps.sessions if item.id != session.id] + [session]
            await self._write_locked()
            return vps

    async def drop_sessions(self, name: str, keep: list[Session] | None = None) -> VPS | None:
        async with self._lock:
            vps = self._vps.get(name)
            if vps is None:
                return None
            vps.sessions = keep or []
            await self._write_locked()
            return vps

    async def add_admin(self, user_id: int) -> bool:
        async with self._lock:
            if int(user_id) in self._admins:
                return False
            self._admins.add(int(user_id))
            await self._write_locked()
            return True

    async def remove_admin(self, user_id: int) -> bool:
        async with self._lock:
            if int(user_id) not in self._admins:
                return False
            self._admins.discard(int(user_id))
            await self._write_locked()
            return True


__all__ = [
    "SCHEMA_VERSION",
    "STATE_INSTALLING",
    "STATE_OFF",
    "STATE_RUNNING",
    "STATE_SUSPENDED",
    "Session",
    "Store",
    "VPS",
]
