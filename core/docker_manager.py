"""Async wrapper around the Docker SDK.

The bot itself runs inside a container without systemd, so every VPS action
goes through the Docker socket instead of shelling out to `systemctl` or a
local `docker` binary.

A VPS is a *systemd* container: the image built from `docker/vps-systemd.Dockerfile`
boots `/sbin/init`, runs privileged so systemd can manage units, and is capped
to exactly the RAM / CPU the customer picked.
"""

from __future__ import annotations

import asyncio
import logging
import re
import socket
from pathlib import Path
from typing import Any

import docker
from docker.errors import APIError, BuildError, DockerException, ImageNotFound, NotFound
from docker.models.containers import Container

from core.config import Settings
from core.distros import Distro, get_distro, image_tag
from core.store import VPS
from core.utils import truncate

log = logging.getLogger("miracle.docker")

# sshx publishes links without the scheme (sshx.io/s/xxxx#token), so the bot
# accepts both shapes and always stores a full https URL.
SSHX_URL_RE = re.compile(r"https://sshx\.io/s/[A-Za-z0-9]+(?:#[A-Za-z0-9]+)?")

MARK_RE = re.compile(r"^MIRACLE_([A-Z0-9_]+)=(.*)$", re.MULTILINE)
BOOTSTRAP_RELPATH = Path("scripts") / "bootstrap-vps.sh"
VPS_DOCKERFILE_DIR = Path(__file__).resolve().parent.parent / "docker"
VPS_DOCKERFILE = "vps-systemd.Dockerfile"
_SCRIPT_CACHE: str | None = None


class VPSRuntimeError(RuntimeError):
    """A failure the bot can explain to a human."""


def load_bootstrap_script(override: str | None = None) -> str:
    """Read scripts/bootstrap-vps.sh (the in-VPS installer)."""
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

    # ------------------------------------------------------------------ ports
    async def allocate_ssh_port(self, node: str) -> int:
        used = await self._used_host_ports(node)
        return await self._pick_port(self.settings.ssh_port_base, self.settings.port_span, used, node)

    async def _used_host_ports(self, node: str) -> set[int]:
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

    async def _pick_port(self, base: int, span: int, used: set[int], node: str) -> int:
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

    # ----------------------------------------------------------------- images
    async def ensure_image(self, distro: Distro, node: str | None = None) -> str:
        """Build `miracle-vps:<id>` from the vendor base image if it is missing."""
        tag = image_tag(distro.id)
        target = node or self.settings.default_node

        def _run() -> str:
            client = self.client(target)
            try:
                client.images.get(tag)
                return tag
            except ImageNotFound:
                pass

            if not (VPS_DOCKERFILE_DIR / VPS_DOCKERFILE).is_file():
                raise VPSRuntimeError(
                    f"Cannot build the VPS image: {VPS_DOCKERFILE_DIR / VPS_DOCKERFILE} is missing. "
                    "Rebuild the bot (docker compose up -d --build) so the docker/ folder is included."
                )
            log.info("Building %s from %s (first deploy of this OS, this takes a few minutes)", tag, distro.base)
            try:
                client.images.build(
                    path=str(VPS_DOCKERFILE_DIR),
                    dockerfile=VPS_DOCKERFILE,
                    tag=tag,
                    buildargs={"BASE_IMAGE": distro.base},
                    pull=True,
                    rm=True,
                    forcerm=True,
                )
            except BuildError as exc:
                raise VPSRuntimeError(
                    "Building the {0} image failed:\n```{1}```".format(
                        distro.label, truncate(str(exc), 700)
                    )
                ) from exc
            except (APIError, DockerException) as exc:
                raise VPSRuntimeError(f"Could not build the {distro.label} image: {exc}") from exc
            return tag

        return await asyncio.to_thread(_run)

    # ----------------------------------------------------------------- create
    async def create(self, vps: VPS) -> None:
        distro = get_distro(vps.distro)
        vps.image = await self.ensure_image(distro, vps.node)

        def _run() -> None:
            client = self.client(vps.node)
            kwargs: dict[str, Any] = {
                "image": vps.image,
                "name": vps.name,
                "hostname": vps.name,
                "detach": True,
                "restart_policy": {"Name": "unless-stopped"},
                "ports": {"22/tcp": vps.ssh_port},
                "environment": {
                    "ROOT_PASS": vps.root_pass,
                    "container": "docker",
                    "DEBIAN_FRONTEND": "noninteractive",
                },
                "labels": {
                    "miracle.vps": "1",
                    "miracle.owner": str(vps.owner_id),
                    "miracle.name": vps.name,
                    "miracle.distro": vps.distro,
                    "miracle.node": vps.node,
                },
                # systemd inside the container: full privileges, real cgroup
                # namespace, and the writable tmpfs mountpoints it insists on.
                "privileged": True,
                "cgroupns": "host",
                "security_opt": ["seccomp=unconfined"],
                "tmpfs": {"/run": "exec,mode=755", "/run/lock": "exec,mode=1777", "/tmp": "exec,mode=1777"},
                "volumes": {"/sys/fs/cgroup": {"bind": "/sys/fs/cgroup", "mode": "rw"}},
                "stop_signal": "SIGRTMIN+3",
                # The box may only use what was sold to it: RAM is a hard cap
                # and swap is capped at the same value, so it cannot borrow more.
                "mem_limit": f"{vps.ram}m",
                "memswap_limit": f"{vps.ram}m",
                "mem_reservation": f"{max(vps.ram // 2, 32)}m",
                "cpu_period": 100000,
                "cpu_quota": int(vps.cores) * 100000,
                # Only honoured on storage drivers with quota support
                # (xfs + pquota, btrfs); retried without it otherwise.
                "storage_opt": {"size": f"{vps.disk}G"},
            }
            try:
                client.containers.run(**kwargs)
            except APIError as exc:
                message = str(exc)
                if "storage-opt" not in message.lower() and "quota" not in message.lower():
                    raise
                log.info(
                    "Storage driver does not enforce disk quotas, creating %s without one", vps.name
                )
                kwargs.pop("storage_opt", None)
                client.containers.run(**kwargs)

        try:
            await asyncio.to_thread(_run)
        except ImageNotFound as exc:
            raise VPSRuntimeError(
                f"The VPS image `{vps.image}` is not available and could not be built."
            ) from exc
        except APIError as exc:
            message = str(exc)
            if "port is already allocated" in message.lower():
                raise VPSRuntimeError(
                    "One of the allocated ports was taken at the same moment. Please try again."
                ) from exc
            raise VPSRuntimeError(f"Docker could not create the VPS: {truncate(message, 500)}") from exc
        except DockerException as exc:
            raise VPSRuntimeError(f"Docker error while creating the VPS: {exc}") from exc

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
            raise VPSRuntimeError(f"Docker refused to {action} the VPS: {truncate(str(exc), 400)}") from exc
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
            raise VPSRuntimeError(f"Docker could not delete the VPS: {truncate(str(exc), 400)}") from exc
        except DockerException as exc:
            raise VPSRuntimeError(f"Docker error while deleting the VPS: {exc}") from exc

    # -------------------------------------------------------------------- exec
    async def exec(
        self, name: str, node: str | None, command: list[str], *, timeout: float = 30.0
    ) -> tuple[int, str]:
        def _run() -> tuple[int, str]:
            try:
                container = self.client(node).containers.get(name)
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
        self, name: str, node: str | None, action: str, *, timeout: float = 300.0
    ) -> dict[str, str]:
        """Run scripts/bootstrap-vps.sh inside a VPS and return its MIRACLE_ marks."""
        script = load_bootstrap_script(self.settings.bootstrap_script)
        code, output = await self.exec(
            name,
            node,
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

    async def install_tools(self, name: str, node: str | None, *, timeout: float = 420.0) -> dict[str, str]:
        """Install sshx inside the VPS (idempotent, safe to repeat)."""
        marks = await self.run_bootstrap(name, node, "install", timeout=timeout)
        if marks.get("SSHX_ERROR") and not marks.get("SSHX_BIN"):
            raise VPSRuntimeError(f"sshx could not be installed: {marks['SSHX_ERROR']}")
        if not marks.get("SSHX_BIN") and marks.get("DONE") != "1":
            raise VPSRuntimeError(self._bootstrap_error(marks, "install"))
        return marks

    async def set_root_password(self, name: str, node: str | None, password: str) -> None:
        """Set the root password and make sure sshd is running.

        Retried because the first exec can land before systemd has finished
        bringing the box up.
        """
        script = (
            f"printf 'root:%s\\n' '{password}' | chpasswd && "
            "(systemctl enable --now ssh >/dev/null 2>&1 || systemctl enable --now sshd >/dev/null 2>&1 || true) && "
            "echo MIRACLE_PASS_OK"
        )
        last = ""
        for attempt in (1, 2, 3):
            try:
                code, output = await self.exec(name, node, ["/bin/sh", "-c", script], timeout=90.0)
            except VPSRuntimeError as exc:
                last = str(exc)
            else:
                last = output.strip()
                if code == 0 and "MIRACLE_PASS_OK" in last:
                    return
            await asyncio.sleep(5.0 * attempt)
        log.warning("Could not confirm the root password for %s (%s)", name, last)

    async def start_sshx(self, name: str, node: str | None) -> str:
        """Make sure sshx is installed, start it, and return its share link."""
        last_error = ""
        for attempt in (1, 2):
            marks = await self.run_bootstrap(name, node, "sshx", timeout=240.0)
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
