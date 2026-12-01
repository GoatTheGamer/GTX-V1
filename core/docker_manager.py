"""The Docker engine behind Miracle VM1.

Every machine is one container built from a *QEMU-in-Docker* image:

    docker run -d --name MIRACLE123456 --restart unless-stopped \
        --device /dev/kvm -p 22001:2222 -v MIRACLE123456_data:/vm \
        -e RAM=131072 -e CPU=4 -e DISK=150 -e ROOT_PASS=... \
        -e BRAND_NAME=Debian -e BRAND_VERSION=13 hopingboyz/debian13vm

The container boots a real virtual machine, which is why `free -h`, `df -h`
and `neofetch` inside it show **that machine's** RAM, disk and CPU instead of
the host's.

Only SSH is published.  The image also speaks VNC, but that port is never
mapped, so there is no VNC surface at all: access is SSH, or an sshx browser
terminal the bot installs *inside the guest*.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import shutil
import socket
import string
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

from core.distros import get_distro
from core.store import VPS

if TYPE_CHECKING:  # pragma: no cover
    from core.config import Settings

log = logging.getLogger("miracle.docker")

# The port sshd listens on inside the container image.
GUEST_SSH_PORT = 2222

# docker container status -> what the bot shows.
STATUS_MAP = {
    "running": "running",
    "paused": "suspended",
    "exited": "shutdown",
    "dead": "crashed",
    "restarting": "crashed",
    "created": "stopped",
    "removing": "stopped",
    "missing": "stopped",
}

SSHX_URL_RE = re.compile(r"https://sshx\.io/s/[A-Za-z0-9]+(?:#[A-Za-z0-9]+)?")
MARK_RE = re.compile(r"^MIRACLE_([A-Z0-9_]+)=(.*)$", re.MULTILINE)

# Installs sshx inside the guest.  Idempotent: safe to run on every boot.
SSHX_INSTALL = """
export DEBIAN_FRONTEND=noninteractive
if command -v sshx >/dev/null 2>&1; then
  echo MIRACLE_SSHX=already-installed
  exit 0
fi
if ! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1; then
  (apt-get update -qq && apt-get install -y -qq curl ca-certificates) >/dev/null 2>&1 || true
fi
if command -v curl >/dev/null 2>&1; then
  curl -sSfL https://sshx.io/get | sh -s -- -q >/dev/null 2>&1 || curl -sSfL https://sshx.io/get | sh >/dev/null 2>&1 || true
elif command -v wget >/dev/null 2>&1; then
  wget -qO- https://sshx.io/get | sh >/dev/null 2>&1 || true
fi
if command -v sshx >/dev/null 2>&1; then
  echo MIRACLE_SSHX=installed
else
  echo MIRACLE_SSHX_ERROR=install-failed
fi
"""

# Starts a session and prints the link sshx published.
SSHX_START = """
export DEBIAN_FRONTEND=noninteractive
if ! command -v sshx >/dev/null 2>&1; then
  echo MIRACLE_SSHX_ERROR=not-installed
  exit 0
fi
pkill -x sshx >/dev/null 2>&1 || true
rm -f /tmp/miracle-sshx.log
nohup sshx > /tmp/miracle-sshx.log 2>&1 &
sleep 10
cat /tmp/miracle-sshx.log 2>/dev/null
echo
"""


class VPSRuntimeError(RuntimeError):
    """Anything that stopped a machine action from working."""


@dataclass
class VMState:
    """What the engine reports about one machine right now."""

    status: str = "missing"
    runstate: str = "unknown"
    restarts: int = 0
    started_at: str = ""
    pid: int | None = None

    @property
    def is_running(self) -> bool:
        return self.status == "running"

    @property
    def is_paused(self) -> bool:
        return self.status == "paused"


def random_password(length: int = 24) -> str:
    """A password nobody has to invent — always random, never the username."""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def random_vm_name(prefix: str) -> str:
    """`root@MIRACLE482913` style name: the prefix plus six random digits."""
    return f"{prefix}{secrets.randbelow(900000) + 100000}"


class DockerManager:
    """Owns every container, their ports, and the guest-side helpers."""

    def __init__(self, settings: "Settings") -> None:
        self.settings = settings

    # ------------------------------------------------------------------ shell
    def _docker(self, args: list[str], *, timeout: float = 120.0) -> subprocess.CompletedProcess:
        binary = shutil.which(self.settings.docker_bin) or self.settings.docker_bin
        try:
            return subprocess.run(
                [binary, *args],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except FileNotFoundError as exc:
            raise VPSRuntimeError(
                "Docker is not installed on this host. Run `sudo ./scripts/install.sh`."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise VPSRuntimeError(
                f"`docker {' '.join(args[:2])}` timed out after {int(timeout)}s."
            ) from exc

    def _call(self, args: list[str], *, timeout: float = 120.0) -> str:
        proc = self._docker(args, timeout=timeout)
        if proc.returncode != 0:
            message = (proc.stderr or proc.stdout or "").strip()
            raise VPSRuntimeError(
                f"`docker {args[0]}` failed: {message.splitlines()[-1] if message else 'no output'}"
            )
        return proc.stdout.strip()

    # ------------------------------------------------------------------ info
    async def version(self) -> str:
        return await asyncio.to_thread(self._version_sync)

    def _version_sync(self) -> str:
        proc = self._docker(["version", "--format", "{{.Server.Version}}"], timeout=20)
        if proc.returncode != 0:
            return "unavailable"
        return proc.stdout.strip() or "unknown"

    async def diagnose(self) -> list[str]:
        return await asyncio.to_thread(self._diagnose_sync)

    def _diagnose_sync(self) -> list[str]:
        problems: list[str] = []
        if shutil.which(self.settings.docker_bin) is None:
            problems.append("Docker is not installed (`docker` not found in PATH).")
            return problems

        version = self._version_sync()
        if version == "unavailable":
            problems.append(
                "The Docker daemon is not reachable — start it with `sudo systemctl start docker`."
            )
            return problems

        if not shutil.which("kvm-ok") and not self._kvm_present():
            problems.append(
                "/dev/kvm is missing. Enable hardware virtualisation (nested KVM) or the "
                "machines will be extremely slow / refuse to start."
            )
        return problems

    @staticmethod
    def _kvm_present() -> bool:
        import os

        return os.path.exists("/dev/kvm")

    async def info(self) -> dict[str, object]:
        return await asyncio.to_thread(self._info_sync)

    def _info_sync(self) -> dict[str, object]:
        version = self._version_sync()
        proc = self._docker(["ps", "-q", "--filter", "label=miracle.managed=1"], timeout=20)
        running = len([line for line in proc.stdout.splitlines() if line.strip()]) if proc.returncode == 0 else 0
        return {
            "version": version,
            "kvm": self._kvm_present(),
            "running": running,
            "images": len(self.settings.images),
        }

    # ----------------------------------------------------------------- images
    async def image_status(self) -> dict[str, bool]:
        return await asyncio.to_thread(self._image_status_sync)

    def _image_status_sync(self) -> dict[str, bool]:
        status: dict[str, bool] = {}
        for key, image in self.settings.images.items():
            proc = self._docker(["image", "inspect", image], timeout=30)
            status[key] = proc.returncode == 0
        return status

    async def ensure_image(self, distro: str) -> str:
        image = self.settings.image_for(distro)
        return await asyncio.to_thread(self._ensure_image_sync, image)

    def _ensure_image_sync(self, image: str) -> str:
        if self._docker(["image", "inspect", image], timeout=30).returncode == 0:
            return image
        log.info("Pulling %s", image)
        proc = self._docker(["pull", image], timeout=1800)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            raise VPSRuntimeError(
                f"Could not pull `{image}`: {detail[-1] if detail else 'unknown error'}\n"
                "Set a different image in `.env` (for example `IMAGE_UBUNTU2404=...`)."
            )
        return image

    # ---------------------------------------------------------------- create
    async def create(self, vps: VPS) -> str:
        return await asyncio.to_thread(self._create_sync, vps)

    def _create_sync(self, vps: VPS) -> str:
        distro = get_distro(vps.distro)
        image = self._ensure_image_sync(self.settings.image_for(vps.distro))
        self._docker(["rm", "-f", vps.container], timeout=60)  # clean leftovers

        args = [
            "run",
            "-d",
            "--name",
            vps.container,
            "--restart",
            self.settings.restart_policy,
            "--label",
            "miracle.managed=1",
            "--label",
            f"miracle.vps={vps.name}",
            "--label",
            f"miracle.owner={vps.owner_id}",
            "--device",
            "/dev/kvm",
            "-p",
            f"{vps.ssh_port}:{GUEST_SSH_PORT}",
            "-v",
            f"{vps.volume}:/vm",
            "-e",
            f"RAM={vps.ram}",
            "-e",
            f"CPU={vps.cores}",
            "-e",
            f"DISK={vps.disk}",
            "-e",
            f"ROOT_PASS={vps.root_pass}",
            # The image insists on a VNC password; the VNC port is never
            # published, so this value is never usable from outside.
            "-e",
            f"VNC_PASS={vps.root_pass}",
            "-e",
            f"BRAND_NAME={distro.brand_name}",
            "-e",
            f"BRAND_VERSION={distro.brand_version}",
            image,
        ]
        proc = self._docker(args, timeout=600)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            raise VPSRuntimeError(
                "The container did not start: "
                + (detail[-1] if detail else "unknown error")
                + "\nCheck `docker logs` and that /dev/kvm exists."
            )
        return proc.stdout.strip()

    # -------------------------------------------------------------- lifecycle
    async def start(self, vps: VPS) -> None:
        await asyncio.to_thread(self._call, ["start", vps.container])

    async def suspend(self, vps: VPS) -> None:
        """Freeze the machine: memory and disk stay exactly as they are."""
        await asyncio.to_thread(self._call, ["pause", vps.container])

    async def resume(self, vps: VPS) -> None:
        await asyncio.to_thread(self._resume_sync, vps)

    def _resume_sync(self, vps: VPS) -> None:
        state = self._probe_sync(vps)
        if state.status == "paused":
            self._call(["unpause", vps.container])
        elif state.status in {"running", "restarting"}:
            return
        else:
            self._call(["start", vps.container])

    async def restart(self, vps: VPS) -> None:
        await asyncio.to_thread(self._restart_sync, vps)

    def _restart_sync(self, vps: VPS) -> None:
        if self._probe_sync(vps).status == "paused":
            self._call(["unpause", vps.container])
        self._call(["restart", "-t", "20", vps.container], timeout=120)

    async def stop(self, vps: VPS) -> None:
        await asyncio.to_thread(self._stop_sync, vps)

    def _stop_sync(self, vps: VPS) -> None:
        if self._probe_sync(vps).status == "paused":
            self._call(["unpause", vps.container])
        self._call(["stop", "-t", "20", vps.container], timeout=120)

    async def delete(self, vps: VPS) -> None:
        await asyncio.to_thread(self._delete_sync, vps)

    def _delete_sync(self, vps: VPS) -> None:
        self._docker(["rm", "-f", vps.container], timeout=120)
        if vps.volume:
            self._docker(["volume", "rm", "-f", vps.volume], timeout=120)

    # ------------------------------------------------------------------ read
    async def probe(self, vps: VPS) -> VMState:
        return await asyncio.to_thread(self._probe_sync, vps)

    def _probe_sync(self, vps: VPS) -> VMState:
        container = vps.container or vps.name
        proc = self._docker(["inspect", "--format", "{{json .State}}", container], timeout=30)
        if proc.returncode != 0:
            return VMState(status="missing", runstate=STATUS_MAP["missing"])
        try:
            raw = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError:
            return VMState()
        status = str(raw.get("Status") or "unknown")
        return VMState(
            status=status,
            runstate=STATUS_MAP.get(status, "unknown"),
            restarts=int(raw.get("RestartCount") or 0),
            started_at=str(raw.get("StartedAt") or ""),
            pid=raw.get("Pid") if isinstance(raw.get("Pid"), int) else None,
        )

    async def logs(self, vps: VPS, tail: int = 30) -> str:
        def _run() -> str:
            proc = self._docker(["logs", "--tail", str(tail), vps.container], timeout=60)
            text = (proc.stdout or "") + (proc.stderr or "")
            return text.strip()

        return await asyncio.to_thread(_run)

    async def ssh_ready(self, vps: VPS, *, timeout: float = 3.0) -> bool:
        return await asyncio.to_thread(self._ssh_ready_sync, vps.ssh_port, timeout)

    @staticmethod
    def _ssh_ready_sync(port: int, timeout: float) -> bool:
        if not port:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=timeout):
                return True
        except OSError:
            return False

    # ------------------------------------------------------------------ ports
    @staticmethod
    def _port_free(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("0.0.0.0", port))
            except OSError:
                return False
        return True

    def pick_port(self, used: set[int] | None = None) -> int:
        used = used or set()
        base = self.settings.ssh_port_base
        for offset in range(self.settings.port_span):
            port = base + offset
            if port in used:
                continue
            if self._port_free(port):
                return port
        raise VPSRuntimeError(
            "No free SSH port left. Raise SSH_PORT_BASE or clean up old machines."
        )

    # ------------------------------------------------------------- guest SSH
    def _guest_client(self, vps: VPS, *, timeout: float = 20.0):
        try:
            import paramiko
        except ImportError as exc:  # pragma: no cover - dependency guard
            raise VPSRuntimeError(
                "The `paramiko` package is missing. Run `./scripts/install.sh` to fix that."
            ) from exc

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname="127.0.0.1",
                port=vps.ssh_port,
                username="root",
                password=vps.root_pass,
                timeout=timeout,
                banner_timeout=max(timeout, 30.0),
                auth_timeout=max(timeout, 30.0),
                allow_agent=False,
                look_for_keys=False,
            )
        except paramiko.AuthenticationException as exc:
            client.close()
            raise VPSRuntimeError(
                "The guest refused the stored root password. Reinstall the machine "
                "(`>reinstall @user`) to rebuild it."
            ) from exc
        except Exception as exc:  # noqa: BLE001 - paramiko raises many socket types
            client.close()
            raise VPSRuntimeError(
                "Could not reach the guest over SSH. It may still be booting — try again "
                "in a minute."
            ) from exc
        return client

    def _exec_guest(self, vps: VPS, script: str, *, timeout: float = 180.0) -> str:
        client = self._guest_client(vps)
        try:
            _, stdout, stderr = client.exec_command(script, timeout=timeout)
            output = stdout.read().decode("utf-8", "replace")
            errors = stderr.read().decode("utf-8", "replace")
            return f"{output}\n{errors}".strip()
        finally:
            client.close()

    async def exec_guest(self, vps: VPS, script: str, *, timeout: float = 180.0) -> str:
        return await asyncio.to_thread(self._exec_guest, vps, script, timeout=timeout)

    async def set_identity(self, vps: VPS) -> bool:
        """Give the guest its MIRACLE hostname so the prompt reads right."""
        name = vps.hostname or vps.name.lower()
        script = f"""
hostname {name} 2>/dev/null || true
hostnamectl set-hostname {name} >/dev/null 2>&1 || true
echo '{name}' > /etc/hostname
if grep -q '^127.0.1.1' /etc/hosts 2>/dev/null; then
  sed -i 's/^127.0.1.1.*/127.0.1.1 {name}/' /etc/hosts
else
  echo '127.0.1.1 {name}' >> /etc/hosts
fi
echo MIRACLE_HOSTNAME=$(hostname)
"""
        try:
            output = await self.exec_guest(vps, script, timeout=60)
        except VPSRuntimeError:
            return False
        return "MIRACLE_HOSTNAME=" in output

    async def change_password(self, vps: VPS, password: str) -> bool:
        script = f"echo 'root:{password}' | chpasswd && echo MIRACLE_PASS=ok"
        try:
            output = await self.exec_guest(vps, script, timeout=60)
        except VPSRuntimeError:
            return False
        return "MIRACLE_PASS=ok" in output

    # ------------------------------------------------------------------ sshx
    async def install_sshx(self, vps: VPS) -> bool:
        try:
            output = await self.exec_guest(vps, SSHX_INSTALL, timeout=300)
        except VPSRuntimeError:
            return False
        return "MIRACLE_SSHX=installed" in output or "MIRACLE_SSHX=already-installed" in output

    async def start_terminal(self, vps: VPS, *, timeout: float = 300.0) -> str:
        state = await self.probe(vps)
        if state.status != "running":
            raise VPSRuntimeError(
                "The machine is not running, so there is nothing to open a terminal on. "
                "Press RESUME first."
            )
        return await asyncio.to_thread(self._terminal_sync, vps, timeout)

    def _terminal_sync(self, vps: VPS, timeout: float) -> str:
        try:
            text = self._exec_guest(vps, SSHX_START, timeout=timeout)
        except VPSRuntimeError as exc:
            raise VPSRuntimeError(str(exc)) from exc

        match = SSHX_URL_RE.search(text)
        if match:
            log.info("sshx terminal opened for %s", vps.name)
            return match.group(0)

        marks = {key: value.strip() for key, value in MARK_RE.findall(text)}
        if marks.get("SSHX_ERROR") == "not-installed":
            raise VPSRuntimeError(
                "sshx is not installed in this guest yet. It installs automatically on "
                "boot — run `>repair @user`, or press TERMINAL again in a minute."
            )
        detail = marks.get("SSHX_ERROR") or text
        raise VPSRuntimeError(
            "sshx did not publish a link.\n"
            f"```{(detail.strip() or 'no output from the guest')[:700]}```\n"
            "Check that the machine can reach sshx.io."
        )

    async def stop_terminal(self, vps: VPS) -> None:
        try:
            await self.exec_guest(vps, "pkill -x sshx >/dev/null 2>&1 || true", timeout=30)
        except VPSRuntimeError:
            log.debug("Could not stop sshx for %s", vps.name, exc_info=True)
