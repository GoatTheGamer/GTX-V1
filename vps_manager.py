"""VPS control layer.

Two backends write the same database rows, so every command works with
both:

  * QEMU + KVM: a full virtual machine with a cloud image disk
  * Docker   : a small container that runs an SSH server

Every VPS gets one random IPv4 address from NET_SUBNET, and users reach it
only through an sshx.io link. VPS_BACKEND picks the backend: docker (the
main way, one container per VPS), qemu, or auto (docker when Docker is
ready, otherwise QEMU).
"""
import asyncio
import logging
from datetime import timedelta

import config
import node
from database import from_iso, to_iso, utcnow
from docker_backend import DockerBackend
from qemu_backend import QEMUBackend

log = logging.getLogger("goatthebot")


class VPSManager:
    def __init__(self, db):
        self.db = db
        self.docker = DockerBackend(db)
        self.qemu = QEMUBackend(db)
        self.selected = None

    # -------------------------------------------------------------- backend
    async def active(self):
        if self.selected is not None:
            return self.selected
        choice = config.VPS_BACKEND
        if choice in ("qemu", "kvm"):
            self.selected = self.qemu
        elif choice in ("docker", "container"):
            self.selected = self.docker
        else:
            self.selected = (self.docker if await self.docker.available()
                             else self.qemu)
        log.info("VPS backend: %s", self.selected.title)
        return self.selected

    def backend_for(self, row):
        if (row or {}).get("backend") == self.qemu.kind:
            return self.qemu
        if (row or {}).get("backend") == self.docker.kind:
            return self.docker
        return self.selected or self.docker

    async def available(self):
        backend = await self.active()
        return await backend.available()

    async def prepare(self):
        """Warm up the backend (image, network, SSH key) in the background."""
        backend = await self.active()
        if not await backend.available():
            return False
        try:
            await backend.prepare()
            return True
        except Exception as exc:
            log.warning("Backend prepare failed: %s", exc)
            return False

    async def warmup(self):
        try:
            await self.prepare()
        except Exception:
            pass

    async def node_summary(self):
        backend = await self.active()
        ready = await backend.available()
        try:
            info = await backend.info() if ready else {"detail": "not ready"}
        except Exception:
            info = {"detail": "not ready"}
        return {
            "backend": backend.kind,
            "title": backend.title,
            "ready": ready,
            "detail": info.get("detail", ""),
            "kvm": self.qemu.kind == backend.kind and ready,
            "reason": "" if ready else self.qemu.reason(),
            "docker_ready": await self.docker.available(),
        }

    # ------------------------------------------------------------- creation
    async def create(self, owner_id, owner_name, label, ram, cores, disk,
                     days=None):
        backend = await self.active()
        if not await backend.available():
            if backend is self.qemu:
                raise RuntimeError(
                    "KVM is not ready on this node: {0}.\n"
                    "Set `VPS_BACKEND=docker` in .env to use Docker "
                    "containers instead.".format(self.qemu.reason()))
            raise RuntimeError("Docker is not running on this node.")

        key = node.pick(10).lower()
        container = "goat-{0}".format(key)
        password = node.pick(16)
        port = node.free_port(self.db)
        ip = node.random_ipv4(self.db)
        days = config.VPS_TTL_DAYS if days is None else days

        row = self.db.create_vps(
            owner_id=owner_id, owner_name=owner_name, label=label,
            container=container, password=password, ram=ram, cores=cores,
            disk=disk, port=port, ip=ip, backend=backend.kind,
            status="creating", days=days, ssh_user=config.DEFAULT_USER,
        )

        try:
            await backend.provision(row)
        except Exception:
            try:
                await backend.destroy(row)
            except Exception:
                self.db.delete(row["id"])
            raise
        return self.db.update(row["id"], status="running")

    # ------------------------------------------------------------ lifecycle
    async def start(self, vps):
        if vps["status"] == "suspended":
            raise RuntimeError("This VPS is suspended. Use <resume first.")
        return await self.backend_for(vps).start(vps)

    async def stop(self, vps):
        return await self.backend_for(vps).stop(vps)

    async def restart(self, vps):
        if vps["status"] == "suspended":
            raise RuntimeError("This VPS is suspended. Use <resume first.")
        return await self.backend_for(vps).restart(vps)

    async def destroy(self, vps):
        return await self.backend_for(vps).destroy(vps)

    async def reinstall(self, vps):
        return await self.backend_for(vps).reinstall(vps)

    async def suspend(self, vps):
        return await self.backend_for(vps).suspend(vps)

    async def resume(self, vps):
        return await self.backend_for(vps).resume(vps)

    async def sync_status(self, vps):
        return await self.backend_for(vps).sync_status(vps)

    async def sync_all(self):
        rows = self.db.all_vps()
        await asyncio.gather(
            *[self.sync_status(row) for row in rows], return_exceptions=True)
        return len(rows)

    # ---------------------------------------------------------------- sshx
    async def sshx(self, vps):
        """Open an sshx.io session for this VPS and return the link."""
        if vps["status"] not in ("running",):
            raise RuntimeError(
                "Start the VPS first: the sshx session needs a running "
                "machine.")
        return await self.backend_for(vps).sshx(vps)

    # ---------------------------------------------------------------- misc
    async def host_ip(self):
        return await node.host_ip()

    def extend(self, vps, days=None):
        days = config.RENEW_DAYS if days is None else days
        base = max(utcnow(), from_iso(vps["expires_at"]))
        return self.db.update(vps["id"], expires_at=to_iso(
            base + timedelta(days=days)))
