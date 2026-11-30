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
from pathlib import Path
from typing import Any

import docker
from docker.errors import APIError, DockerException, ImageNotFound, NotFound
from docker.models.containers import Container

from core.config import Settings
from core.store import VPS
from core.utils import truncate

log = logging.getLogger("miracle.docker")

# sshx publishes links without the scheme (sshx.io/s/xxxx#token), so the bot
# accepts both shapes and always stores a full https URL.
SSHX_URL_RE = re.compile(r"https://sshx\.io/s/[A-Za-z0-9]+(?:#[A-Za-z0-9]+)?")

MARK_RE = re.compile(r"^MIRACLE_([A-Z0-9_]+)=(.*)$", re.MULTILINE)
BOOTSTRAP_RELPATH = Path("scripts") / "bootstrap-vps.sh"
_SCRIPT_CACHE: str | None = None


def load_bootstrap_script(override: str | None = None) -> str:
    """Read scripts/bootstrap-vps.sh (the in-VPS installer).

    The script lives in the image next to bot.py, so the bot and the host-side
    `scripts/fix.sh` always run exactly the same code.
    """
    global _SCRIPT_CACHE
    if _SCRIPT_CACHE is not None and not override:
        return _SCRIPT_CACHE
    path = Path(override).expanduser() if override else Path(__file__).resolve().parent.parent / BOOTSTRAP_RELPATH
    try:
        text = path.read_text("utf-8")
    except OSError as exc:
        raise VPSRuntimeError(
            f"Cannot read the VPS bootstrap script at `{path}`: {exc}. "
            "Rebuild the bot image (docker compose up -d --build) so scripts/ is included."
        ) from exc
    if not override:
        _SCRIPT_CACHE = text
    return text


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

    # ------------------------------------------------------------- bootstrap
    async def run_bootstrap(
        self, name: str, action: str, *, timeout: float = 300.0
    ) -> dict[str, str]:
        """Run scripts/bootstrap-vps.sh inside a VPS and return its MIRACLE_ marks.

        The whole script is handed to `sh -c` as one argv entry, so there is no
        quoting trouble, and the action arrives as the first positional arg.
        """
        script = load_bootstrap_script(self.settings.bootstrap_script)
        code, output = await self.exec(
            name,
            ["/bin/sh", "-c", script, "miracle-bootstrap", action],
            timeout=timeout,
        )
        marks = {key: value.strip() for key, value in MARK_RE.findall(output or "")}
        marks.setdefault("_exit", str(code))
        marks["_output"] = output or ""
        return marks

    @staticmethod
    def _bootstrap_error(marks: dict[str, str], action: str) -> str:
        raw = (marks.get("_output") or "").strip()
        detail = truncate(raw, 500) if raw else "no output"
        return (
            f"The {action} helper could not run inside the VPS (exit {marks.get('_exit', '?')}). "
            f"Last output:\n```{detail}```"
        )

    async def install_tools(self, name: str, *, timeout: float = 420.0) -> dict[str, str]:
        """Install sshx + tmate inside the VPS (idempotent, safe to repeat)."""
        marks = await self.run_bootstrap(name, "install", timeout=timeout)
        if marks.get("SSHX_ERROR") and not marks.get("SSHX_BIN"):
            raise VPSRuntimeError(f"sshx could not be installed: {marks['SSHX_ERROR']}")
        if not marks.get("SSHX_BIN") and marks.get("DONE") != "1":
            raise VPSRuntimeError(self._bootstrap_error(marks, "install"))
        return marks

    async def start_sshx(self, name: str) -> str:
        """Make sure sshx is installed, start it, and return its share link."""
        last_error = ""
        for attempt in (1, 2):
            marks = await self.run_bootstrap(name, "sshx", timeout=240.0)
            url = marks.get("SSHX_URL") or ""
            match = SSHX_URL_RE.search(url)
            if match:
                return match.group(0)
            last_error = marks.get("SSHX_ERROR") or "sshx did not publish a link"
            if attempt == 1:
                log.warning("sshx attempt %s failed for %s (%s), retrying", attempt, name, last_error)
                await asyncio.sleep(3.0)

        raise VPSRuntimeError(
            "sshx did not publish a link.\n"
            f"```{truncate(last_error, 700)}```\n"
            "Run `./scripts/fix.sh --live` on the Docker host to install it by hand, "
            "or check that this VPS can reach the internet."
        )

    async def start_tmate(self, name: str) -> dict[str, str]:
        """Start a tmate session and return its SSH / web connection strings."""
        marks = await self.run_bootstrap(name, "tmate", timeout=240.0)
        ssh_line = marks.get("TMATE_SSH") or ""
        if not ssh_line:
            raise VPSRuntimeError(
                "tmate did not publish a session.\n"
                f"```{truncate(marks.get('TMATE_ERROR') or 'unknown error', 700)}```"
            )
        web = marks.get("TMATE_WEB") or ""
        if web and not web.startswith("http"):
            web = "https://" + web
        return {
            "ssh": ssh_line,
            "web": web,
            "read_only": marks.get("TMATE_WEB_RO") or "",
        }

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
