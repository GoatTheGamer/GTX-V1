"""Async wrapper around the Docker SDK.

The bot itself runs inside a container without systemd, so every VM action goes
through the Docker socket instead of shelling out to a local `docker` binary.

A VPS is a *hardware virtual machine*: the `hopingboyz/debian13vm` image runs
QEMU/KVM with `/dev/kvm`, boots real Debian 13, and serves its console through
noVNC on port 6080.  The deployment mirrors the official recipe:

    docker run -d --restart unless-stopped --device /dev/kvm \\
      -p 6080:6080 -p 2026:2222 -p 8006:8006 -v debian13_data:/vm \\
      -e RAM=8192 -e CPU=4 -e DISK=64 -e ROOT_PASS=... -e VNC_PASS=... \\
      -e BRAND_NAME="Debian" -e BRAND_VERSION="13" hopingboyz/debian13vm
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
from core.distros import Distro, get_distro
from core.store import VPS
from core.utils import truncate

log = logging.getLogger("miracle.docker")

# cloudflared quick tunnels look like https://<words>.trycloudflare.com
TUNNEL_URL_RE = re.compile(r"https://[a-zA-Z0-9][a-zA-Z0-9.-]*\.trycloudflare\.com")
MARK_RE = re.compile(r"^MIRACLE_([A-Z0-9_]+)=(.*)$", re.MULTILINE)

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
TUNNEL_SCRIPT = Path("vnc-tunnel.sh")
_SCRIPT_CACHE: dict[str, str] = {}

# Extra megabytes on top of the sold RAM: QEMU, the overlay and the container's
# own runtime need a little room, otherwise the VM is killed while booting.
RUNTIME_OVERHEAD_MB = 1024


class VPSRuntimeError(RuntimeError):
    """A failure the bot can explain to a human."""


def load_script(relative: Path) -> str:
    """Read one of the host-side helper scripts from scripts/."""
    key = str(relative)
    cached = _SCRIPT_CACHE.get(key)
    if cached is not None:
        return cached
    path = SCRIPTS_DIR / relative
    try:
        text = path.read_text("utf-8")
    except OSError as exc:
        raise VPSRuntimeError(
            f"Cannot read `{path}`: {exc}. "
            "Rebuild the bot image (docker compose up -d --build) so scripts/ is included."
        ) from exc
    _SCRIPT_CACHE[key] = text
    return text


def create_kwargs(vps: VPS, distro: Distro) -> dict[str, Any]:
    """Everything `docker run` would receive for this VPS.

    Split out so the exact flags are easy to read and to test.
    """
    ram_cap = vps.ram + RUNTIME_OVERHEAD_MB
    return {
        "image": distro.image,
        "name": vps.name,
        "hostname": vps.name,
        "detach": True,
        "restart_policy": {"Name": "unless-stopped"},
        # KVM: the VM runs on the host CPU, so it needs the device.
        "devices": ["/dev/kvm:/dev/kvm:rwm"],
        "ports": {
            f"{distro.ssh_port}/tcp": vps.ssh_port,
            f"{distro.vnc_port}/tcp": vps.vnc_port,
            f"{distro.web_port}/tcp": vps.web_port,
        },
        "environment": {
            "RAM": str(vps.ram),
            "CPU": str(vps.cores),
            "DISK": str(vps.disk),
            "ROOT_PASS": vps.root_pass,
            "VNC_PASS": vps.vnc_pass,
            "BRAND_NAME": distro.brand_name,
            "BRAND_VERSION": distro.brand_version,
        },
        # The whole machine lives on one named volume, exactly like the recipe.
        "volumes": {vps.volume: {"bind": "/vm", "mode": "rw"}},
        "labels": {
            "miracle.vps": "1",
            "miracle.owner": str(vps.owner_id),
            "miracle.name": vps.name,
            "miracle.distro": vps.distro,
            "miracle.node": vps.node,
        },
        # Only the RAM that was sold: the guest gets `RAM` megabytes and the
        # cgroup is capped just above it, so it can never borrow from the host.
        "mem_limit": f"{ram_cap}m",
        "memswap_limit": f"{ram_cap}m",
        "cpu_period": 100000,
        "cpu_quota": int(vps.cores) * 100000,
    }


class DockerManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._clients: dict[str, docker.DockerClient] = {}

    # ------------------------------------------------------------------ nodes
    def client(self, node: str | None = None) -> docker.DockerClient:
        name = (node or self.settings.default_node).lower()
        cached = self._clients.get(name)
        if cached is not None:
            return cached
        config = self.settings.node(name)
        try:
            if config.url:
                client = docker.DockerClient(base_url=config.url, timeout=180)
            else:
                client = docker.from_env(timeout=180)
        except DockerException as exc:
            raise VPSRuntimeError(f"Node `{config.label}` is not reachable: {exc}") from exc
        self._clients[name] = client
        return client

    # ------------------------------------------------------------------ setup
    async def connect(self) -> str:
        def _ping() -> str:
            client = self.client(self.settings.default_node)
            client.ping()
            return str(client.version().get("Version", "unknown"))

        try:
            return await asyncio.to_thread(_ping)
        except DockerException as exc:
            raise VPSRuntimeError(
                "Cannot reach the Docker daemon. Make sure /var/run/docker.sock is mounted "
                "into the bot container and that this process can access it."
            ) from exc

    async def info(self) -> dict[str, Any]:
        """Engine facts only - never the host's CPU / RAM / disks."""

        def _run() -> dict[str, Any]:
            client = self.client()
            data = client.info()
            return {
                "version": client.version().get("Version", "unknown"),
                "containers": data.get("Containers", 0),
                "containers_running": data.get("ContainersRunning", 0),
                "containers_stopped": data.get("ContainersStopped", 0),
                "images": data.get("Images", 0),
            }

        try:
            return await asyncio.to_thread(_run)
        except DockerException as exc:
            raise VPSRuntimeError(f"Docker did not answer: {exc}") from exc

    async def kvm_available(self, node: str | None = None) -> bool:
        """True when the node exposes /dev/kvm (needed for a real VM)."""

        def _run() -> bool:
            try:
                container = self.client(node).containers.run(
                    "alpine:3.20",
                    command=["test", "-c", "/dev/kvm"],
                    devices=["/dev/kvm:/dev/kvm:rwm"],
                    remove=True,
                    detach=False,
                )
            except (APIError, DockerException, ImageNotFound):
                return False
            return bool(container) or True

        try:
            return await asyncio.to_thread(_run)
        except Exception:  # noqa: BLE001 - a probe must never raise
            return False

    # ------------------------------------------------------------------ ports
    async def _used_host_ports(self, node: str | None) -> set[int]:
        def _run() -> set[int]:
            ports: set[int] = set()
            for container in self.client(node).containers.list(all=True):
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

    @staticmethod
    def _port_free(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("0.0.0.0", port))
            except OSError:
                return False
        return True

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

    async def allocate_ports(self, node: str) -> tuple[int, int, int]:
        """One free host port each for SSH, noVNC and the web panel."""
        used = await self._used_host_ports(node)
        span = self.settings.port_span
        ssh_port = await self._pick_port(self.settings.ssh_port_base, span, used)
        used.add(ssh_port)
        vnc_port = await self._pick_port(self.settings.vnc_port_base, span, used)
        used.add(vnc_port)
        web_port = await self._pick_port(self.settings.web_port_base, span, used)
        return ssh_port, vnc_port, web_port

    async def allocate_ssh_port(self, node: str) -> int:
        """Backwards compatible single-port helper."""
        return (await self.allocate_ports(node))[0]

    # ----------------------------------------------------------------- images
    async def ensure_image(self, distro: Distro, node: str | None = None) -> str:
        """Pull the VM image if the node does not have it yet."""
        target = node or self.settings.default_node

        def _run() -> str:
            client = self.client(target)
            try:
                client.images.get(distro.image)
                return distro.image
            except ImageNotFound:
                pass
            log.info("Pulling %s (first deploy on this node)", distro.image)
            try:
                client.images.pull(distro.image)
            except (APIError, DockerException) as exc:
                raise VPSRuntimeError(
                    f"Could not pull `{distro.image}`: {truncate(str(exc), 500)}"
                ) from exc
            return distro.image

        return await asyncio.to_thread(_run)

    # ----------------------------------------------------------------- create
    async def create(self, vps: VPS) -> None:
        distro = get_distro(vps.distro)
        vps.image = await self.ensure_image(distro, vps.node)
        if not vps.volume:
            vps.volume = f"{vps.name}-vm"

        def _run() -> None:
            client = self.client(vps.node)
            try:
                client.containers.run(**create_kwargs(vps, distro))
            except APIError as exc:
                message = str(exc)
                lowered = message.lower()
                if "/dev/kvm" in lowered or "kvm" in lowered:
                    raise VPSRuntimeError(
                        "This node cannot run a KVM machine: `/dev/kvm` is missing.\n"
                        "Enable hardware virtualisation (nested virtualisation on a VPS host) "
                        "and make sure the KVM kernel modules are loaded."
                    ) from exc
                if "port is already allocated" in lowered:
                    raise VPSRuntimeError(
                        "One of the allocated ports was taken at the same moment. Please try again."
                    ) from exc
                raise VPSRuntimeError(f"Docker could not create the VM: {truncate(message, 500)}") from exc
            except DockerException as exc:
                raise VPSRuntimeError(f"Docker error while creating the VM: {exc}") from exc

        await asyncio.to_thread(_run)

    # -------------------------------------------------------------- lifecycle
    async def get(self, name: str, node: str | None = None) -> Container | None:
        def _run() -> Container | None:
            try:
                return self.client(node).containers.get(name)
            except NotFound:
                return None

        return await asyncio.to_thread(_run)

    async def status(self, name: str, node: str | None = None) -> str:
        def _run() -> str:
            try:
                container = self.client(node).containers.get(name)
            except NotFound:
                return "missing"
            container.reload()
            return str(container.status)

        try:
            return await asyncio.to_thread(_run)
        except DockerException:
            return "unknown"

    async def _action(self, name: str, node: str | None, action: str) -> None:
        def _run() -> None:
            try:
                container = self.client(node).containers.get(name)
            except NotFound as exc:
                raise VPSRuntimeError(f"No container named `{name}` exists any more.") from exc
            getattr(container, action)()

        try:
            await asyncio.to_thread(_run)
        except VPSRuntimeError:
            raise
        except APIError as exc:
            raise VPSRuntimeError(f"Docker refused to {action} the VM: {truncate(str(exc), 400)}") from exc
        except DockerException as exc:
            raise VPSRuntimeError(f"Docker error while trying to {action}: {exc}") from exc

    async def start(self, name: str, node: str | None = None) -> None:
        await self._action(name, node, "start")

    async def stop(self, name: str, node: str | None = None) -> None:
        await self._action(name, node, "stop")

    async def restart(self, name: str, node: str | None = None) -> None:
        await self._action(name, node, "restart")

    async def remove(
        self, name: str, node: str | None = None, *, volume: str | None = None, missing_ok: bool = True
    ) -> bool:
        def _run() -> bool:
            client = self.client(node)
            try:
                container = client.containers.get(name)
            except NotFound:
                removed = False
            else:
                container.remove(force=True)
                removed = True
            if volume:
                try:
                    client.volumes.get(volume).remove(force=True)
                except (NotFound, APIError) as exc:
                    log.warning("Could not remove volume %s: %s", volume, exc)
            return removed

        try:
            return await asyncio.to_thread(_run)
        except APIError as exc:
            raise VPSRuntimeError(f"Docker could not delete the VM: {truncate(str(exc), 400)}") from exc
        except DockerException as exc:
            raise VPSRuntimeError(f"Docker error while deleting the VM: {exc}") from exc

    # -------------------------------------------------------------------- exec
    async def exec(
        self, name: str, node: str | None, command: list[str], *, timeout: float = 30.0
    ) -> tuple[int, str]:
        def _run() -> tuple[int, str]:
            try:
                container = self.client(node).containers.get(name)
            except NotFound as exc:
                raise VPSRuntimeError(f"No container named `{name}` exists any more.") from exc
            container.reload()
            if container.status != "running":
                raise VPSRuntimeError("The VM is not running. Start it first.")
            result = container.exec_run(command, demux=False, tty=False)
            output = result.output or b""
            if isinstance(output, tuple):
                output = b"".join(part or b"" for part in output)
            return int(result.exit_code or 0), output.decode("utf-8", "replace")

        try:
            return await asyncio.wait_for(asyncio.to_thread(_run), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise VPSRuntimeError("That took too long inside the VM.") from exc
        except VPSRuntimeError:
            raise
        except APIError as exc:
            raise VPSRuntimeError(f"Docker refused to run the command: {truncate(str(exc), 400)}") from exc
        except DockerException as exc:
            raise VPSRuntimeError(f"Docker error while running the command: {exc}") from exc

    # ----------------------------------------------------------- VNC tunnel
    async def start_vnc_tunnel(
        self, name: str, node: str | None, *, port: int = 6080, timeout: float = 300.0
    ) -> str:
        """Install cloudflared inside the VM and open a quick tunnel to noVNC.

        Returns the public https URL.  Called by the VNC button and `>vnc`.
        """
        script = load_script(TUNNEL_SCRIPT)
        code, output = await self.exec(
            name,
            node,
            ["/bin/sh", "-c", script, "miracle-vnc", str(port)],
            timeout=timeout,
        )
        marks = {key: value.strip() for key, value in MARK_RE.findall(output or "")}
        url = marks.get("VNC_URL") or ""
        match = TUNNEL_URL_RE.search(url) or TUNNEL_URL_RE.search(output or "")
        if match:
            return match.group(0)
        detail = truncate((marks.get("VNC_ERROR") or output or "").strip(), 700)
        raise VPSRuntimeError(
            "cloudflared did not publish a link.\n"
            f"```{detail or f'exit {code}'}```\n"
            "Check that the VM can reach the internet."
        )

    async def stop_vnc_tunnel(self, name: str, node: str | None) -> None:
        try:
            await self.exec(
                name,
                node,
                [
                    "/bin/sh",
                    "-c",
                    "pkill -f 'cloudflared tunnel' >/dev/null 2>&1 || true",
                ],
                timeout=20.0,
            )
        except VPSRuntimeError:
            pass

    # ------------------------------------------------------------------ stats
    async def stats(self, name: str, node: str | None = None) -> dict[str, Any] | None:
        def _run() -> dict[str, Any] | None:
            try:
                container = self.client(node).containers.get(name)
            except NotFound:
                return None
            container.reload()
            if container.status != "running":
                return None
            raw = container.stats(stream=False)
            cpu_stats = raw.get("cpu_stats", {}) or {}
            pre_cpu = raw.get("precpu_stats", {}) or {}
            cpu_delta = cpu_stats.get("cpu_usage", {}).get("total_usage", 0) - pre_cpu.get(
                "cpu_usage", {}
            ).get("total_usage", 0)
            system_delta = cpu_stats.get("system_cpu_usage", 0) - pre_cpu.get("system_cpu_usage", 0)
            online_cpus = (
                cpu_stats.get("online_cpus")
                or len(cpu_stats.get("cpu_usage", {}).get("percpu_usage", []) or [])
                or 1
            )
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
