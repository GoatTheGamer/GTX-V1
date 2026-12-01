"""Tiny JSON store for VPS records and the admin list.

The bot is a single process, so an in-memory dict guarded by an asyncio lock
plus an atomic JSON file is plenty (and survives restarts).  Secrets stay in
this file, so it must never be committed or published.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.distros import DEFAULT_DISTRO
from core.utils import iso, parse_dt, utcnow

log = logging.getLogger("miracle.store")

SCHEMA_VERSION = 3


@dataclass
class VPS:
    """One deployed virtual machine."""

    name: str
    owner_id: int
    ram: int  # megabytes, exactly what the guest gets
    cores: int
    disk: int  # gigabytes, the size of the VM's own disk
    renew: bool
    root_pass: str
    vnc_pass: str
    ssh_port: int = 0
    vnc_port: int = 0
    web_port: int = 0
    distro: str = DEFAULT_DISTRO
    node: str = "main"
    image: str = ""
    volume: str = ""
    created_at: str = ""
    expires_at: str | None = None
    vnc_url: str | None = None
    vnc_url_at: str | None = None
    last_state: str = "unknown"

    def created_dt(self):
        return parse_dt(self.created_at)

    def expires_dt(self):
        return parse_dt(self.expires_at)

    def is_expired(self) -> bool:
        expires = self.expires_dt()
        return bool(expires and expires <= utcnow())

    def to_dict(self) -> dict[str, Any]:
        return {field: getattr(self, field) for field in self.__dataclass_fields__}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VPS":
        known = set(cls.__dataclass_fields__)
        payload = {key: value for key, value in data.items() if key in known}
        payload.setdefault("vnc_pass", "")
        return cls(**payload)


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()
        self._vps: dict[str, VPS] = {}
        self._admins: set[int] = set()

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
        log.info("Loaded %d VPS record(s) and %d admin(s)", len(self._vps), len(self._admins))

    async def save(self) -> None:
        async with self._lock:
            await self._write_locked()

    async def _write_locked(self) -> None:
        payload = {
            "version": SCHEMA_VERSION,
            "admins": sorted(self._admins),
            "vps": [vps.to_dict() for vps in self._vps.values()],
        }

        def _write() -> None:
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, indent=2), "utf-8")
            os.replace(tmp, self.path)

        await asyncio.to_thread(_write)

    # ------------------------------------------------------------------ read
    def get(self, name: str) -> VPS | None:
        return self._vps.get(name)

    def all(self) -> list[VPS]:
        return list(self._vps.values())

    def vps_for(self, owner_id: int) -> VPS | None:
        return next((vps for vps in self._vps.values() if vps.owner_id == owner_id), None)

    def is_admin(self, user_id: int) -> bool:
        return int(user_id) in self._admins

    def admins(self) -> list[int]:
        return sorted(self._admins)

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
