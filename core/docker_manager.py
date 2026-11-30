"""Async wrapper around the Docker SDK.

The bot itself runs inside a container without systemd, so every VPS action
goes through the Docker socket instead of shelling out to `systemctl` or a
local `docker` binary.
"""

from __future__ import annotations

import asyncio
import logging
import re
import socket
from typing import Any

import docker
from docker.errors import APIError, DockerException, ImageNotFound, NotFound
from docker.models.containers import Container

from core.config import Settings
from core.store import VPS
from core.utils import truncate

log = logging.getLogger("miracle.docker")

SSHX_URL_RE = re.compile(r"https://sshx\.io/s/[A-Za-z0-9]+")

# Runs inside the VPS container.  sshx is installed on demand and started in the
# background so its link can be read back from /tmp/sshx.log.
SSHX_SCRIPT = r"""
set -u
pkill -f 'sshx' >/dev/null 2>&1 || true
: > /tmp/sshx.log
if command -v curl >/dev/null 2>&1; then
    FETCH='curl -sSfL https://sshx.io/get'
elif command -v wget >/dev/null 2>&1; then
    FETCH='wget -qO- https://sshx.io/get'
else
    echo 'sshx: this VPS has neither curl nor wget installed' >&2
    exit 127
fi
nohup sh -c "$FETCH | sh -s run" >>/tmp/sshx.log 2>&1 &
echo started
"""


class VPSRuntimeError(RuntimeError):
    """A failure the bot can explain to a human."""


class DockerManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: docker.DockerClient | None = None

    @property
    def client(self) -> docker.DockerClient:
        if self._client is None:
            self._client = docker.from_env()
        return self._client

    # ------------------------------------------------------------------ setup
    async def connect(self) -> str:
        """Ping the daemon and return its version."""

        def _ping() -> str:
            self.client.ping()
            return str(self.client.version().get("Version", "unknown"))

        try:
            return await asyncio.to_thread(_ping)
        except DockerException as exc:
            raise VPSRuntimeError(
                "Cannot reach the Docker daemon. Make sure /var/run/docker.sock is mounted "
                "into the bot container and that this process can access it."
            ) from exc

    async def info(self) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            data = self.client.info()
            return {
                "version": self.client.version().get("Version", "unknown"),
                "engine_os": data.get("OperatingSystem", "unknown"),
                "kernel": data.get("KernelVersion", "unknown"),
                "containers": data.get("Containers", 0),
                "containers_running": data.get("ContainersRunning", 0),
                "containers_stopped": data.get("ContainersStopped", 0),
                "images": data.get("Images", 0),
                "cpus": data.get("NCPU", 0),
                "mem_total": data.get("MemTotal", 0),
                "driver": data.get("Driver", "unknown"),
            }

        try:
            return await asyncio.to_thread(_run)
        except DockerException as exc:
            raise VPSRuntimeError(f"Docker did not answer: {exc}") from exc

    # ------------------------------------------------------------------ ports
    async def allocate_ports(self) -> tuple[int, int, int]:
        used = await self._used_host_ports()
        settings = self.settings
        ssh_port = await self._pick_port(settings.ssh_port_base, settings.port_span, used)
        used.add(ssh_port)
        novnc_port = await self._pick_port(settings.novnc_port_base, settings.port_span, used)
        used.add(novnc_port)
        web_port = await self._pick_port(settings.web_port_base, settings.port_span, used)
        return ssh_port, novnc_port, web_port

    async def _used_host_ports(self) -> set[int]:
        def _run() -> set[int]:
            ports: set[int] = set()
            for container in self.client.containers.list(all=True):
                bindings = (container.attrs.get("HostConfig", {}) or {}).get("PortBindings") or {}
                for entries in bindings.values():
                    for entry in entries or []:
                        host_port = entry.get("HostPort")
                        if host_port:
                            ports.add(int(host_port))
            return ports

        try:
            return await asyncio.to_thread(_run)
        except DockerException as exc:
            raise VPSRuntimeError(f"Could not list Docker containers: {exc}") from exc

    async def _pick_port(self, base: int, span: int, used: set[int]) -> int:
        for offset in range(max(1, span)):
            port = base + offset
            if port in used:
                continue
            if await asyncio.to_thread(self._port_free, port):
                return port
        raise VPSRuntimeError(
            f"No free port left in the range {base}-{base + span - 1}. "
            "Free some ports or raise PORT_SPAN."
        )

    @staticmethod
    def _port_free(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("0.0.0.0", port))
            except OSError:
                return False
        return True

    # ----------------------------------------------------------------- create
    async def ensure_image(self) -> None:
        def _run() -> None:
            try:
                self.client.images.get(self.settings.image)
                return
            except ImageNotFound:
                log.info("Image %s not present, pulling it now", self.settings.image)
            try:
                self.client.images.pull(self.settings.image)
            except (APIError, DockerException) as exc:
                raise VPSRuntimeError(
                    f"Could not pull `{self.settings.image}`: {exc}"
                ) from exc

        await asyncio.to_thread(_run)

    async def create(self, vps: VPS) -> None:
        settings = self.settings

        def _run() -> None:
            kwargs: dict[str, Any] = {
                "image": vps.image,
                "name": vps.name,
                "detach": True,
                "restart_policy": {"Name": "unless-stopped"},
                "ports": {
                    "2222/tcp": vps.ssh_port,
                    "6080/tcp": vps.novnc_port,
                    "8006/tcp": vps.web_port,
                },
                "volumes": {vps.volume: {"bind": "/vm", "mode": "rw"}},
                "environment": {
                    "RAM": str(vps.ram),
                    "CPU": str(vps.cores),
                    "DISK": str(vps.disk),
                    "ROOT_PASS": vps.root_pass,
                    "VNC_PASS": vps.vnc_pass,
                    "BRAND_NAME": vps.brand_name,
                    "BRAND_VERSION": vps.brand_version,
                },
                "labels": {
                    "miracle.vps": "1",
                    "miracle.owner": str(vps.owner_id),
                    "miracle.name": vps.name,
                },
            }
            if settings.require_kvm:
                kwargs["devices"] = [f"{settings.kvm_device}:{settings.kvm_device}:rwm"]
            self.client.containers.run(**kwargs)

        await self.ensure_image()
        try:
            await asyncio.to_thread(_run)
        except ImageNotFound as exc:
            raise VPSRuntimeError(
                f"The VPS image `{vps.image}` is not available and could not be pulled."
            ) from exc
        except APIError as exc:
            message = str(exc)
            if "kvm" in message.lower():
                raise VPSRuntimeError(
                    "KVM is not available on this host, so the VM cannot boot. Enable "
                    "virtualisation/nested KVM and expose /dev/kvm, or set REQUIRE_KVM=false "
                    "if your image does not need it."
                ) from exc
            if "port is already allocated" in message.lower():
                raise VPSRuntimeError(
                    "One of the allocated ports was taken at the same moment. Please try again."
                ) from exc
            raise VPSRuntimeError(f"Docker could not create the VPS: {truncate(message, 500)}") from exc
        except DockerException as exc:
            raise VPSRuntimeError(f"Docker error while creating the VPS: {exc}") from exc

    # -------------------------------------------------------------- lifecycle
    async def get(self, name: str) -> Container | None:
        def _run() -> Container | None:
            try:
                return self.client.containers.get(name)
            except NotFound:
                return None

        return await asyncio.to_thread(_run)

    async def status(self, name: str) -> str:
        def _run() -> str:
            try:
                container = self.client.containers.get(name)
            except NotFound:
                return "missing"
            container.reload()
            return str(container.status)

        try:
            return await asyncio.to_thread(_run)
        except DockerException:
            return "unknown"

    async def _action(self, name: str, action: str) -> None:
        def _run() -> None:
            try:
                container = self.client.containers.get(name)
            except NotFound as exc:
                raise VPSRuntimeError(f"No container named `{name}` exists any more.") from exc
            getattr(container, action)()

        try:
            await asyncio.to_thread(_run)
        except VPSRuntimeError:
            raise
        except APIError as exc:
            raise VPSRuntimeError(f"Docker refused to {action} the VPS: {truncate(str(exc), 400)}") from exc
        except DockerException as exc:
            raise VPSRuntimeError(f"Docker error while trying to {action}: {exc}") from exc

    async def start(self, name: str) -> None:
        await self._action(name, "start")

    async def stop(self, name: str) -> None:
        await self._action(name, "stop")

    async def restart(self, name: str) -> None:
        await self._action(name, "restart")

    async def remove(self, name: str, *, volume: str | None = None, missing_ok: bool = True) -> bool:
        def _run() -> bool:
            try:
                container = self.client.containers.get(name)
            except NotFound:
                removed = False
            else:
                container.remove(force=True)
                removed = True
            if volume:
                try:
                    self.client.volumes.get(volume).remove(force=True)
                except (NotFound, APIError) as exc:
                    log.warning("Could not remove volume %s: %s", volume, exc)
            return removed

        try:
            return await asyncio.to_thread(_run)
        except APIError as exc:
            raise VPSRuntimeError(f"Docker could not delete the VPS: {truncate(str(exc), 400)}") from exc
        except DockerException as exc:
            raise VPSRuntimeError(f"Docker error while deleting the VPS: {exc}") from exc

    # -------------------------------------------------------------------- exec
    async def exec(self, name: str, command: list[str], *, timeout: float = 30.0) -> tuple[int, str]:
        def _run() -> tuple[int, str]:
            try:
                container = self.client.containers.get(name)
            except NotFound as exc:
                raise VPSRuntimeError(f"No container named `{name}` exists any more.") from exc
            result = container.exec_run(command, demux=False, tty=False)
            output = result.output or b""
            if isinstance(output, tuple):
                output = b"".join(part or b"" for part in output)
            return int(result.exit_code or 0), output.decode("utf-8", "replace")

        try:
            return await asyncio.wait_for(asyncio.to_thread(_run), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise VPSRuntimeError("That took too long inside the VPS.") from exc
        except VPSRuntimeError:
            raise
        except APIError as exc:
            raise VPSRuntimeError(f"Docker refused to run the command: {truncate(str(exc), 400)}") from exc
        except DockerException as exc:
            raise VPSRuntimeError(f"Docker error while running the command: {exc}") from exc

    async def start_sshx(self, name: str) -> str:
        """Start sshx inside the VPS and return its share link."""
        code, output = await self.exec(name, ["/bin/sh", "-c", SSHX_SCRIPT], timeout=30)
        if code != 0:
            raise VPSRuntimeError(
                "sshx could not be started inside the VPS: " + truncate(output or "unknown error", 500)
            )

        log_text = ""
        for _ in range(30):
            await asyncio.sleep(1.0)
            _, log_text = await self.exec(
                name, ["/bin/sh", "-c", "cat /tmp/sshx.log 2>/dev/null || true"], timeout=15
            )
            match = SSHX_URL_RE.search(log_text)
            if match:
                return match.group(0)
            lowered = log_text.lower()
            if "command not found" in lowered or "neither curl nor wget" in lowered:
                break

        raise VPSRuntimeError(
            "sshx did not publish a link. Last output from inside the VPS:\n"
            f"```{truncate(log_text or output, 600)}```"
        )

    async def stats(self, name: str) -> dict[str, Any] | None:
        def _run() -> dict[str, Any] | None:
            try:
                container = self.client.containers.get(name)
            except NotFound:
                return None
            container.reload()
            if container.status != "running":
                return None
            raw = container.stats(stream=False)
            cpu_stats = raw.get("cpu_stats", {}) or {}
            pre_cpu = raw.get("precpu_stats", {}) or {}
            cpu_delta = cpu_stats.get("cpu_usage", {}).get("total_usage", 0) - pre_cpu.get("cpu_usage", {}).get(
                "total_usage", 0
            )
            system_delta = cpu_stats.get("system_cpu_usage", 0) - pre_cpu.get("system_cpu_usage", 0)
            online_cpus = cpu_stats.get("online_cpus") or len(
                cpu_stats.get("cpu_usage", {}).get("percpu_usage", []) or []
            ) or 1
            cpu_percent = 0.0
            if system_delta > 0 and cpu_delta > 0:
                cpu_percent = (cpu_delta / system_delta) * online_cpus * 100.0
            memory = raw.get("memory_stats", {}) or {}
            mem_usage = memory.get("usage", 0) - (memory.get("stats", {}) or {}).get("cache", 0)
            return {
                "cpu_percent": cpu_percent,
                "mem_usage": max(mem_usage, 0),
                "mem_limit": memory.get("limit", 0),
                "status": container.status,
            }

        try:
            return await asyncio.to_thread(_run)
        except DockerException:
            return None
