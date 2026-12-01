"""QEMU/KVM engine — every VPS is a real virtual machine.

The bot drives QEMU directly.  There is no container in between:

* the disk is a qcow2 overlay on the official Debian 13 cloud image,
* hostname and root password come from a cloud-init seed ISO,
* the machine is reachable over SSH on its own host port,
* the QMP socket is the control channel used for status, suspend, resume and
  shutdown.

`-no-shutdown` is passed on purpose: when somebody inside the guest powers the
machine off, QEMU keeps the guest and its RAM instead of vanishing.  That is
what makes the exit detector able to *suspend* a machine and the bot able to
resume it later.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import time
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.config import Settings
from core.distros import Distro, get_distro
from core.store import VPS
from core.utils import truncate

log = logging.getLogger("miracle.qemu")

# Live states QEMU reports (QMP `query-status` -> status).
RUNNING = "running"  # guest is executing
SUSPENDED = "suspended"  # guest frozen, RAM kept (QMP "paused")
SHUTDOWN = "shutdown"  # guest powered itself off, memory kept (-no-shutdown)
CRASHED = "crashed"  # guest panic / internal error
STOPPED = "stopped"  # no QEMU process at all

QMP_TIMEOUT = 10.0
SOCKET_WAIT = 25.0
IMAGE_MIN_BYTES = 50 * 1024 * 1024
TERMINAL_TIMEOUT = 240.0

# sshx publishes a browser terminal such as https://sshx.io/s/abc123#key
SSHX_URL_RE = re.compile(r"https://sshx\.io/s/[A-Za-z0-9]+(?:#[A-Za-z0-9]+)?")
MARK_RE = re.compile(r"^MIRACLE_([A-Z0-9_]+)=(.*)$", re.MULTILINE)

# Runs *inside the guest* over SSH: install sshx once, then host a session and
# print the link it publishes. POSIX sh - Debian cloud images have no bash-only
# syntax guarantee here.
SSHX_SCRIPT = """
export DEBIAN_FRONTEND=noninteractive
if ! command -v sshx >/dev/null 2>&1; then
  if ! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1; then
    (apt-get update -qq && apt-get install -y -qq curl ca-certificates) >/dev/null 2>&1 || true
  fi
  if command -v curl >/dev/null 2>&1; then
    curl -sSfL https://sshx.io/get | sh -s -- -q >/dev/null 2>&1 || curl -sSfL https://sshx.io/get | sh >/dev/null 2>&1 || true
  elif command -v wget >/dev/null 2>&1; then
    wget -qO- https://sshx.io/get | sh >/dev/null 2>&1 || true
  fi
fi
if ! command -v sshx >/dev/null 2>&1; then
  echo MIRACLE_SSHX_ERROR=install-failed
  exit 0
fi
pkill -x sshx >/dev/null 2>&1 || true
rm -f /tmp/miracle-sshx.log
nohup sshx > /tmp/miracle-sshx.log 2>&1 &
sleep 10
cat /tmp/miracle-sshx.log 2>/dev/null
echo
"""

_STATUS_MAP = {
    "running": RUNNING,
    "paused": SUSPENDED,
    "shutdown": SHUTDOWN,
    "internal-error": CRASHED,
    "guest-panicked": CRASHED,
    "suspended": SUSPENDED,
    "prelaunch": RUNNING,
    "inmigrate": RUNNING,
    "postmigrate": RUNNING,
    "io-error": CRASHED,
}


class VPSRuntimeError(RuntimeError):
    """A failure the bot can explain to a human."""


@dataclass
class VMState:
    """What QEMU says about a machine right now."""

    runstate: str = STOPPED
    pid: int | None = None
    memory_mb: int = 0

    @property
    def alive(self) -> bool:
        return self.runstate in {RUNNING, SUSPENDED, SHUTDOWN, CRASHED}

    @property
    def ssh_ready(self) -> bool:
        return self.runstate == RUNNING


# ---------------------------------------------------------------------------
# Paths and small helpers
# ---------------------------------------------------------------------------
def vm_dir(settings: Settings, name: str) -> Path:
    return settings.vm_dir / name


def vm_paths(settings: Settings, vps: VPS | str) -> dict[str, Path]:
    name = vps if isinstance(vps, str) else vps.name
    base = vm_dir(settings, name)
    return {
        "dir": base,
        "disk": base / "disk.qcow2",
        "seed": base / "seed.iso",
        "seed_dir": base / "cloud-init",
        "qmp": base / "qmp.sock",
        "pid": base / "qemu.pid",
        "console": base / "console.log",
    }


def base_image_path(settings: Settings, distro: Distro) -> Path:
    return settings.image_dir / distro.image_name


def _run(cmd: list[str], timeout: float = 120.0) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise VPSRuntimeError(
            f"`{cmd[0]}` is not installed on this host. Run `./scripts/install.sh`."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise VPSRuntimeError(f"`{cmd[0]}` took too long and was stopped.") from exc


def _pid_alive(pid: int | None, marker: str = "") -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")
    except OSError:
        return True
    return marker in cmdline if marker else True


def _seed_tool() -> list[str]:
    """The command that builds a cloud-init ISO on this host."""
    if shutil.which("xorriso"):
        return ["xorriso", "-as", "mkisofs", "-quiet"]
    if shutil.which("genisoimage"):
        return ["genisoimage", "-quiet"]
    if shutil.which("mkisofs"):
        return ["mkisofs", "-quiet"]
    raise VPSRuntimeError(
        "No ISO builder found, so cloud-init cannot be seeded. Install one:\n"
        "```sh\napk add xorriso   # Alpine\napt install xorriso  # Debian/Ubuntu\n```"
    )


def user_data_text(vps: VPS) -> str:
    """cloud-init user-data: hostname, root login, SSH password auth."""
    return (
        "#cloud-config\n"
        f"hostname: {vps.name}\n"
        f"fqdn: {vps.name}\n"
        "preserve_hostname: false\n"
        "manage_etc_hosts: true\n"
        "ssh_pwauth: true\n"
        "disable_root: false\n"
        "chpasswd:\n"
        "  expire: false\n"
        "  users:\n"
        "    - name: root\n"
        f"      password: {vps.root_pass}\n"
        "      type: text\n"
        "write_files:\n"
        "  - path: /etc/ssh/sshd_config.d/99-miracle.conf\n"
        "    permissions: '0600'\n"
        "    content: |\n"
        "      PermitRootLogin yes\n"
        "      PasswordAuthentication yes\n"
        "      KbdInteractiveAuthentication yes\n"
        "runcmd:\n"
        "  - [ sh, -c, \"systemctl try-restart ssh 2>/dev/null || systemctl try-restart sshd 2>/dev/null || true\" ]\n"
        "  - [ sh, -c, \"hostnamectl set-hostname " + vps.name + " 2>/dev/null || true\" ]\n"
    )


def meta_data_text(vps: VPS) -> str:
    created = vps.created_dt()
    stamp = int(created.timestamp()) if created else 0
    return f"instance-id: {vps.name}-{stamp}\nlocal-hostname: {vps.name}\n"


# ---------------------------------------------------------------------------
# QMP (QEMU Machine Protocol)
# ---------------------------------------------------------------------------
def _read_message(stream) -> dict[str, Any]:
    while True:
        line = stream.readline()
        if not line:
            raise VPSRuntimeError("QEMU closed the control socket.")
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            raise VPSRuntimeError("QEMU sent something unreadable on its control socket.") from exc
        if "event" in message:
            continue  # asynchronous events are not answers
        return message


def qmp_call(sock_path: Path, command: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run one QMP command and return its `return` payload."""
    payload: dict[str, Any] = {"execute": command}
    if arguments:
        payload["arguments"] = arguments

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(QMP_TIMEOUT)
            conn.connect(str(sock_path))
            stream = conn.makefile("rwb")
            _read_message(stream)  # greeting
            stream.write(json.dumps({"execute": "qmp_capabilities"}).encode() + b"\n")
            stream.flush()
            _read_message(stream)
            stream.write(json.dumps(payload).encode() + b"\n")
            stream.flush()
            answer = _read_message(stream)
    except (OSError, socket.timeout) as exc:
        raise VPSRuntimeError(f"QEMU control socket is not answering ({command}).") from exc

    if "error" in answer:
        detail = (answer.get("error") or {}).get("desc", "unknown error")
        raise VPSRuntimeError(f"QEMU refused `{command}`: {detail}")
    return answer.get("return") or {}


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------
def build_command(vps: VPS, settings: Settings) -> list[str]:
    """The exact QEMU command line for one machine (pure, easy to test)."""
    distro = get_distro(vps.distro)
    paths = vm_paths(settings, vps)
    kvm = settings.qemu_accel.startswith("kvm")
    return [
        settings.qemu_bin,
        "-name", f"{vps.name},process=miracle-{vps.name}",
        "-machine", f"q35,accel={settings.qemu_accel}",
        "-cpu", "host" if kvm else "max",
        "-smp", str(vps.cores),
        "-m", str(vps.ram),
        "-drive", f"file={paths['disk']},if=virtio,format=qcow2,cache=writeback,discard=unmap",
        "-drive", f"file={paths['seed']},media=cdrom,readonly=on,format=raw",
        "-netdev", f"user,id=net0,hostfwd=tcp:0.0.0.0:{vps.ssh_port}-:22",
        "-device", "virtio-net-pci,netdev=net0",
        "-device", "virtio-rng-pci",
        "-display", "none",
        "-vga", "none",
        "-serial", f"file:{paths['console']}",
        "-monitor", "none",
        "-qmp", f"unix:{paths['qmp']},server=on,wait=off",
        "-no-shutdown",
        "-daemonize",
        "-pidfile", str(paths["pid"]),
        "-boot", "order=c,menu=off",
        "-rtc", "base=utc",
        "-uuid", str(uuid.uuid5(uuid.NAMESPACE_URL, f"miracle-vm1/{vps.name}")),
        "-smbios", f"type=1,manufacturer=Miracle,product=MiracleVM1,version={distro.brand_version}",
    ]


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------
class QemuManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._version: str | None = None

    # ---------------------------------------------------------------- paths
    def paths(self, vps: VPS | str) -> dict[str, Path]:
        return vm_paths(self.settings, vps)

    # --------------------------------------------------------------- engine
    async def version(self) -> str:
        if self._version is None:
            self._version = await asyncio.to_thread(self._version_sync)
        return self._version

    def _version_sync(self) -> str:
        try:
            proc = _run([self.settings.qemu_bin, "--version"], timeout=20.0)
        except VPSRuntimeError:
            return "unavailable"
        if proc.returncode != 0:
            return "unavailable"
        first = (proc.stdout or "").splitlines()[0] if proc.stdout else ""
        return first.strip() or "unknown"

    async def diagnose(self) -> list[str]:
        """Everything that would stop a machine from booting."""
        return await asyncio.to_thread(self._diagnose)

    def _diagnose(self) -> list[str]:
        problems: list[str] = []
        if not shutil.which(self.settings.qemu_bin):
            problems.append(f"`{self.settings.qemu_bin}` is not installed on this host.")
        if not shutil.which(self.settings.qemu_img_bin):
            problems.append(f"`{self.settings.qemu_img_bin}` is not installed on this host.")
        if self.settings.qemu_accel.startswith("kvm") and not os.path.exists("/dev/kvm"):
            problems.append(
                "/dev/kvm is missing, so hardware virtualisation is not available. "
                "Enable VT-x/AMD-V (or nested virtualisation) on the host."
            )
        try:
            _seed_tool()
        except VPSRuntimeError:
            problems.append("No ISO builder (xorriso / genisoimage) found for cloud-init.")
        for folder in (self.settings.vm_dir, self.settings.image_dir):
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError:
                problems.append(f"`{folder}` cannot be created.")
                continue
            if not os.access(folder, os.W_OK):
                problems.append(f"`{folder}` is not writable by the bot user.")
        return problems

    async def info(self) -> dict[str, Any]:
        def _collect() -> dict[str, Any]:
            images = 0
            try:
                images = sum(1 for item in self.settings.image_dir.glob("*.qcow2"))
            except OSError:
                images = 0
            return {
                "version": self._version_sync(),
                "kvm": os.path.exists("/dev/kvm"),
                "accel": self.settings.qemu_accel,
                "images": images,
                "vm_dir": str(self.settings.vm_dir),
            }

        return await asyncio.to_thread(_collect)

    async def kvm_available(self) -> bool:
        return os.path.exists("/dev/kvm") and os.access("/dev/kvm", os.R_OK)

    # ---------------------------------------------------------------- image
    async def ensure_image(self, distro: Distro) -> Path:
        path = base_image_path(self.settings, distro)
        if path.exists() and path.stat().st_size > IMAGE_MIN_BYTES:
            return path
        await asyncio.to_thread(self._download, distro, path)
        return path

    def _download(self, distro: Distro, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        errors: list[str] = []
        for url in distro.mirrors:
            tmp = dest.with_suffix(dest.suffix + ".part")
            try:
                log.info("Downloading the %s cloud image from %s", distro.label, url)
                self._fetch(url, tmp)
                os.replace(tmp, dest)
                log.info("Cloud image ready: %s", dest)
                return
            except Exception as exc:  # noqa: BLE001 - try the next mirror
                errors.append(f"{url}: {exc}")
                tmp.unlink(missing_ok=True)
                log.warning("Mirror failed (%s): %s", url, exc)
        raise VPSRuntimeError(
            "Could not download the Debian 13 cloud image.\n"
            f"```{truncate(chr(10).join(errors), 600)}```\n"
            "Download it manually and place it in "
            f"`{self.settings.image_dir}/{distro.image_name}`."
        )

    @staticmethod
    def _fetch(url: str, tmp: Path) -> None:
        request = urllib.request.Request(url, headers={"User-Agent": "MiracleVM1/4.0"})
        with urllib.request.urlopen(request, timeout=180) as response:  # noqa: S310 - fixed https URLs
            total = int(response.headers.get("Content-Length") or 0)
            seen = 0
            step = 64 * 1024 * 1024
            next_mark = step
            with open(tmp, "wb") as handle:
                while True:
                    chunk = response.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
                    seen += len(chunk)
                    if seen >= next_mark:
                        next_mark += step
                        percent = f" ({seen * 100 // total}%)" if total else ""
                        log.info("  … %d MiB%s", seen // (1024 * 1024), percent)
        if tmp.stat().st_size < IMAGE_MIN_BYTES:
            raise RuntimeError("the download looks incomplete")

    # ---------------------------------------------------------------- create
    async def create(self, vps: VPS) -> VMState:
        distro = get_distro(vps.distro)
        base = await self.ensure_image(distro)
        await asyncio.to_thread(self._prepare, vps, distro, base)
        vps.state_dir = str(vm_dir(self.settings, vps.name))
        vps.disk_path = str(vm_paths(self.settings, vps)["disk"])
        return await self.start(vps)

    def _prepare(self, vps: VPS, distro: Distro, base: Path) -> None:
        paths = vm_paths(self.settings, vps)
        paths["dir"].mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(paths["dir"], 0o700)
        except OSError:
            pass

        if not paths["disk"].exists():
            proc = _run(
                [
                    self.settings.qemu_img_bin, "create", "-q",
                    "-f", "qcow2", "-F", "qcow2",
                    "-b", str(base), str(paths["disk"]), f"{int(vps.disk)}G",
                ]
            )
            if proc.returncode != 0:
                raise VPSRuntimeError(
                    "Could not create the VM disk: " + truncate(proc.stderr or proc.stdout, 400)
                )

        if not paths["seed"].exists():
            self._build_seed(vps, distro, paths)

    def _build_seed(self, vps: VPS, distro: Distro, paths: dict[str, Path]) -> None:
        seed_dir = paths["seed_dir"]
        seed_dir.mkdir(parents=True, exist_ok=True)
        (seed_dir / "user-data").write_text(user_data_text(vps), "utf-8")
        (seed_dir / "meta-data").write_text(meta_data_text(vps), "utf-8")
        try:
            os.chmod(seed_dir / "user-data", 0o600)
        except OSError:
            pass

        cmd = _seed_tool() + [
            "-o", str(paths["seed"]),
            "-volid", "cidata",
            "-joliet", "-rock",
            "user-data", "meta-data",
        ]
        proc = _run(cmd, timeout=120.0)
        if proc.returncode != 0 or not paths["seed"].exists():
            raise VPSRuntimeError(
                "Could not build the cloud-init ISO: " + truncate(proc.stderr or proc.stdout, 400)
            )
        log.info("cloud-init seed built for %s (%s)", vps.name, distro.label)

    # ------------------------------------------------------------ lifecycle
    async def probe(self, vps: VPS) -> VMState:
        return await asyncio.to_thread(self._probe, vps)

    def _probe(self, vps: VPS) -> VMState:
        paths = vm_paths(self.settings, vps)
        pid = self._read_pid(paths["pid"])
        if not _pid_alive(pid, vps.name):
            return VMState(STOPPED, None)
        if not paths["qmp"].exists():
            return VMState(RUNNING, pid)
        try:
            answer = qmp_call(paths["qmp"], "query-status")
        except VPSRuntimeError:
            return VMState(RUNNING, pid)
        status = str(answer.get("status", "")).lower()
        return VMState(_STATUS_MAP.get(status, RUNNING), pid, self._rss_mb(pid))

    @staticmethod
    def _read_pid(pidfile: Path) -> int | None:
        try:
            return int(pidfile.read_text("utf-8").strip())
        except (OSError, ValueError):
            return None

    @staticmethod
    def _rss_mb(pid: int | None) -> int:
        if not pid:
            return 0
        try:
            for line in Path(f"/proc/{pid}/status").read_text("utf-8").splitlines():
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
        except (OSError, ValueError, IndexError):
            return 0
        return 0

    async def start(self, vps: VPS) -> VMState:
        state = await self.probe(vps)
        if state.runstate == SUSPENDED:
            await asyncio.to_thread(self._qmp, vps, "cont")
            return await self.probe(vps)
        if state.runstate == SHUTDOWN:
            await asyncio.to_thread(self._qmp, vps, "system_reset")
            return await self.probe(vps)
        if state.alive:
            return state
        await asyncio.to_thread(self._spawn, vps)
        return await self.probe(vps)

    def _spawn(self, vps: VPS) -> None:
        paths = vm_paths(self.settings, vps)
        if not paths["disk"].exists():
            raise VPSRuntimeError("This machine has no disk any more. Reinstall it.")
        for stale in (paths["qmp"], paths["pid"]):
            try:
                stale.unlink()
            except OSError:
                pass

        command = build_command(vps, self.settings)
        log.info("Booting %s: %s", vps.name, " ".join(shlex.quote(part) for part in command))
        proc = _run(command, timeout=90.0)
        if proc.returncode != 0:
            raise VPSRuntimeError(
                "QEMU refused to boot this machine:\n```"
                + truncate(proc.stderr or proc.stdout or "no output", 500)
                + "```"
            )

        deadline = time.time() + SOCKET_WAIT
        while time.time() < deadline:
            if paths["qmp"].exists() and _pid_alive(self._read_pid(paths["pid"]), vps.name):
                return
            time.sleep(0.2)
        raise VPSRuntimeError(
            "QEMU started but never opened its control socket.\n"
            "```" + truncate(self._console_tail(vps, 12), 700) + "```"
        )

    def _qmp(self, vps: VPS, command: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        paths = vm_paths(self.settings, vps)
        return qmp_call(paths["qmp"], command, arguments)

    # ------------------------------------------------------- suspend/resume
    async def suspend(self, vps: VPS) -> VMState:
        """Freeze the machine in place: RAM and guest state are kept."""
        return await asyncio.to_thread(self._suspend, vps)

    def _suspend(self, vps: VPS) -> VMState:
        state = self._probe(vps)
        if state.runstate == RUNNING:
            self._qmp(vps, "stop")
            log.info("Suspended %s (guest frozen, memory kept)", vps.name)
        return self._probe(vps)

    async def resume(self, vps: VPS) -> VMState:
        """Thaw a suspended machine, or boot a powered-off one again."""
        return await asyncio.to_thread(self._resume, vps)

    def _resume(self, vps: VPS) -> VMState:
        state = self._probe(vps)
        if state.runstate == SUSPENDED:
            self._qmp(vps, "cont")
            log.info("Resumed %s", vps.name)
        elif state.runstate == SHUTDOWN:
            self._qmp(vps, "system_reset")
            log.info("Restarted the powered-off guest of %s", vps.name)
        elif state.runstate == CRASHED:
            self._qmp(vps, "system_reset")
            log.info("Reset the crashed guest of %s", vps.name)
        elif not state.alive:
            self._spawn(vps)
        return self._probe(vps)

    # ----------------------------------------------------------------- power
    async def stop(self, vps: VPS) -> VMState:
        return await asyncio.to_thread(self._stop, vps)

    def _stop(self, vps: VPS) -> VMState:
        paths = vm_paths(self.settings, vps)
        state = self._probe(vps)
        if not state.alive:
            return state
        pid = state.pid

        if state.runstate == RUNNING:
            try:
                self._qmp(vps, "system_powerdown")
            except VPSRuntimeError:
                pass
            deadline = time.time() + 25.0
            while time.time() < deadline:
                if self._probe(vps).runstate in {SHUTDOWN, STOPPED}:
                    break
                time.sleep(1.0)

        if _pid_alive(pid, vps.name):
            try:
                self._qmp(vps, "quit")
            except VPSRuntimeError:
                pass
            deadline = time.time() + 10.0
            while time.time() < deadline and _pid_alive(pid, vps.name):
                time.sleep(0.3)
        if _pid_alive(pid, vps.name) and pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
            time.sleep(1.0)
            if _pid_alive(pid, vps.name):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        for stale in (paths["qmp"], paths["pid"]):
            try:
                stale.unlink()
            except OSError:
                pass
        return VMState(STOPPED)

    async def restart(self, vps: VPS) -> VMState:
        return await asyncio.to_thread(self._restart, vps)

    def _restart(self, vps: VPS) -> VMState:
        state = self._probe(vps)
        if state.runstate in {RUNNING, SUSPENDED}:
            self._qmp(vps, "system_reset")
        elif state.alive:
            self._qmp(vps, "system_reset")
        else:
            self._spawn(vps)
        return self._probe(vps)

    async def delete(self, vps: VPS) -> bool:
        """Stop the machine and remove its disk, seed and cloud-init files."""
        await self.stop(vps)
        directory = vm_dir(self.settings, vps.name)
        removed = False
        if directory.exists():
            try:
                shutil.rmtree(directory)
                removed = True
            except OSError as exc:
                raise VPSRuntimeError(f"Could not delete `{directory}`: {exc}") from exc
        return removed

    # ----------------------------------------------------------- sshx terminal
    async def start_terminal(self, vps: VPS, *, timeout: float = TERMINAL_TIMEOUT) -> str:
        """Open an sshx browser terminal *inside the guest* and return its link.

        The bot logs into the machine over SSH with the root password cloud-init
        applied, installs sshx if needed, and hosts a session.  The published
        link is what the owner gets by DM.
        """
        state = await self.probe(vps)
        if state.runstate != RUNNING:
            raise VPSRuntimeError(
                "The machine is not running, so there is nothing to open a terminal on. "
                "Press RESUME first."
            )
        return await asyncio.to_thread(self._terminal_sync, vps, timeout)

    def _terminal_sync(self, vps: VPS, timeout: float) -> str:
        try:
            import paramiko
        except ImportError as exc:  # pragma: no cover - dependency guard
            raise VPSRuntimeError(
                "The `paramiko` package is missing. Run `./scripts/install.sh` "
                "to reinstall the bot's dependencies."
            ) from exc

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname="127.0.0.1",
                port=vps.ssh_port,
                username="root",
                password=vps.root_pass,
                timeout=20.0,
                banner_timeout=30.0,
                auth_timeout=30.0,
                allow_agent=False,
                look_for_keys=False,
            )
        except paramiko.AuthenticationException as exc:
            client.close()
            raise VPSRuntimeError(
                "SSH refused the root password stored for this machine. "
                "Reinstall it (`>reinstall @user`) to get a machine the bot can log into."
            ) from exc
        except Exception as exc:  # noqa: BLE001 - paramiko raises many socket types
            client.close()
            raise VPSRuntimeError(
                "Could not reach the guest over SSH. It may still be booting - "
                "give it a minute and try again."
            ) from exc

        try:
            _, stdout, stderr = client.exec_command(SSHX_SCRIPT, timeout=timeout)
            output = stdout.read().decode("utf-8", "replace")
            errors = stderr.read().decode("utf-8", "replace")
        finally:
            client.close()

        text = f"{output}\n{errors}"
        match = SSHX_URL_RE.search(text)
        if match:
            log.info("sshx terminal opened for %s", vps.name)
            return match.group(0)

        marks = {key: value.strip() for key, value in MARK_RE.findall(text)}
        detail = marks.get("SSHX_ERROR") or text
        raise VPSRuntimeError(
            "sshx did not publish a link.\n"
            f"```{truncate(detail.strip(), 700) or 'no output from the guest'}```\n"
            "Check that the machine can reach sshx.io."
        )

    async def stop_terminal(self, vps: VPS) -> None:
        """Stop the sshx session running inside the guest (if any)."""
        try:
            await asyncio.to_thread(self._stop_terminal_sync, vps)
        except VPSRuntimeError:
            pass

    def _stop_terminal_sync(self, vps: VPS) -> None:
        try:
            import paramiko
        except ImportError:  # pragma: no cover
            return
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname="127.0.0.1",
                port=vps.ssh_port,
                username="root",
                password=vps.root_pass,
                timeout=10.0,
                allow_agent=False,
                look_for_keys=False,
            )
            client.exec_command("pkill -x sshx >/dev/null 2>&1 || true", timeout=15.0)
        except Exception:  # noqa: BLE001 - best effort cleanup
            log.debug("Could not stop sshx for %s", vps.name, exc_info=True)
        finally:
            client.close()

    # ------------------------------------------------------------------ ports
    @staticmethod
    def _port_free(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("0.0.0.0", port))
            except OSError:
                return False
        return True

    async def pick_port(self, used: set[int]) -> int:
        """The first free host port for SSH, skipping anything already taken."""
        base = self.settings.ssh_port_base
        span = self.settings.port_span
        for offset in range(span):
            port = base + offset
            if port in used:
                continue
            if await asyncio.to_thread(self._port_free, port):
                return port
        raise VPSRuntimeError(
            f"No free port left in the range {base}-{base + span - 1}. "
            "Free some ports or raise PORT_SPAN."
        )

    # ------------------------------------------------------------------ ssh
    async def ssh_ready(self, vps: VPS, timeout: float = 3.0) -> bool:
        def _check() -> bool:
            try:
                with socket.create_connection(("127.0.0.1", vps.ssh_port), timeout=timeout):
                    return True
            except OSError:
                return False

        return await asyncio.to_thread(_check)

    # -------------------------------------------------------------- console
    def _console_tail(self, vps: VPS, lines: int = 25) -> str:
        path = vm_paths(self.settings, vps)["console"]
        try:
            raw = path.read_text("utf-8", "replace").splitlines()
        except OSError:
            return ""
        return "\n".join(raw[-lines:])

    async def console_tail(self, vps: VPS, lines: int = 25) -> str:
        return await asyncio.to_thread(self._console_tail, vps, lines)
