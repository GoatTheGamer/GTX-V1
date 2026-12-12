"""Docker control layer: create, start, stop and delete VPS containers.

Each VPS is one Docker container that runs an SSH server. The container is
small (no full VM, no KVM), so it starts in a few seconds.
"""
import asyncio
import random
import secrets
import shutil
import socket
import subprocess
from datetime import timedelta

import aiohttp

import config
from database import from_iso, to_iso, utcnow

ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _pick(length):
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def _port_busy(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.15)
    try:
        return sock.connect_ex(("127.0.0.1", port)) == 0
    finally:
        sock.close()


class VPSManager:
    def __init__(self, db):
        self.db = db
        self._ip = None

    # -------------------------------------------------------------- helpers
    async def _docker(self, *args, timeout=300):
        if not shutil.which("docker"):
            raise RuntimeError("Docker is not installed on this node.")
        proc = await asyncio.create_subprocess_exec(
            "docker", *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            raise RuntimeError("Docker did not answer in time.")
        return (proc.returncode,
                out.decode("utf-8", "replace").strip(),
                err.decode("utf-8", "replace").strip())

    async def available(self):
        if not shutil.which("docker"):
            return False
        try:
            code, _, _ = await self._docker(
                "info", "--format", "{{.ServerVersion}}", timeout=15)
        except Exception:
            return False
        return code == 0

    async def ensure_image(self):
        """Pull the SSH image in the background so the first create is fast."""
        try:
            await self._docker("pull", config.DOCKER_IMAGE, timeout=600)
        except Exception:
            pass

    def free_port(self):
        used = self.db.used_ports()
        for _ in range(1000):
            port = random.randint(config.PORT_RANGE_LOW, config.PORT_RANGE_HIGH)
            if port in used or _port_busy(port):
                continue
            return port
        raise RuntimeError("No free SSH port left on this node.")

    async def host_ip(self):
        if self._ip:
            return self._ip
        if config.PUBLIC_IP:
            self._ip = config.PUBLIC_IP
            return self._ip
        try:
            timeout = aiohttp.ClientTimeout(total=5)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get("https://api.ipify.org") as resp:
                    text = (await resp.text()).strip()
            if text:
                self._ip = text
                return text
        except Exception:
            pass
        try:
            out = subprocess.check_output(["hostname", "-I"], text=True)
            first = out.split()[0]
            self._ip = first
            return first
        except Exception:
            return "127.0.0.1"

    # ------------------------------------------------------------ containers
    def _run_args(self, container, label, ram, cores, disk, port, password):
        args = [
            "run", "-d",
            "--name", container,
            "--label", "novavps.managed=true",
            "--label", "novavps.owner={0}".format(label),
            "--restart", "unless-stopped",
            "--hostname", container,
            "--cpus", str(cores),
            "--memory", "{0}m".format(ram),
            "--memory-swap", "{0}m".format(ram),
            "-p", "{0}:{1}".format(port, config.SSH_CONTAINER_PORT),
            "-e", "PUID=1000",
            "-e", "PGID=1000",
            "-e", "TZ=Etc/UTC",
            "-e", "USER_NAME={0}".format(config.DEFAULT_USER),
            "-e", "USER_PASSWORD={0}".format(password),
            "-e", "PASSWORD_ACCESS=true",
            "-e", "SUDO_ACCESS=true",
        ]
        if disk:
            args += ["--storage-opt", "size={0}G".format(disk)]
        args.append(config.DOCKER_IMAGE)
        return args

    async def start_container(self, container, label, ram, cores, disk, port,
                              password):
        """Run the container. Retry without the disk quota if the node rejects it."""
        args = self._run_args(container, label, ram, cores, disk, port, password)
        code, _, err = await self._docker(*args)
        if code != 0 and disk:
            await self._docker("rm", "-f", container, timeout=60)
            args = self._run_args(container, label, ram, cores, 0, port, password)
            code, _, err = await self._docker(*args)
        return code, err

    async def create(self, owner_id, owner_name, label, ram, cores, disk,
                     days=None):
        key = _pick(10).lower()
        container = "novavps-{0}".format(key)
        password = _pick(16)
        port = self.free_port()
        days = config.VPS_TTL_DAYS if days is None else days

        row = self.db.create_vps(
            owner_id=owner_id, owner_name=owner_name, label=label,
            container=container, password=password, ram=ram, cores=cores,
            disk=disk, port=port, status="creating", days=days,
            ssh_user=config.DEFAULT_USER,
        )

        code, err = await self.start_container(
            container, label, ram, cores, disk, port, password)
        if code != 0:
            self.db.delete(row["id"])
            raise RuntimeError(
                "Docker could not start the VPS: {0}".format(
                    err[-400:] or "unknown error"))
        return self.db.update(row["id"], status="running")

    async def start(self, vps):
        if vps["status"] == "suspended":
            raise RuntimeError("This VPS is suspended. Use <resume first.")
        code, _, err = await self._docker("start", vps["container"], timeout=60)
        if code != 0:
            raise RuntimeError(err[-300:] or "Start failed.")
        return self.db.update(vps["id"], status="running")

    async def stop(self, vps):
        code, _, err = await self._docker("stop", vps["container"], timeout=90)
        if code != 0:
            raise RuntimeError(err[-300:] or "Stop failed.")
        return self.db.update(vps["id"], status="stopped")

    async def restart(self, vps):
        if vps["status"] == "suspended":
            raise RuntimeError("This VPS is suspended. Use <resume first.")
        code, _, err = await self._docker("restart", vps["container"], timeout=120)
        if code != 0:
            raise RuntimeError(err[-300:] or "Restart failed.")
        return self.db.update(vps["id"], status="running")

    async def destroy(self, vps):
        await self._docker("rm", "-f", vps["container"], timeout=90)
        self.db.delete(vps["id"])

    async def reinstall(self, vps):
        await self._docker("rm", "-f", vps["container"], timeout=90)
        password = _pick(16)
        port = self.free_port()
        code, err = await self.start_container(
            vps["container"], vps["label"], vps["ram"], vps["cores"],
            vps["disk"], port, password)
        if code != 0:
            raise RuntimeError(err[-300:] or "Reinstall failed.")
        return self.db.update(vps["id"], password=password, port=port,
                              status="running")

    async def suspend(self, vps):
        await self._docker("stop", vps["container"], timeout=90)
        return self.db.update(vps["id"], status="suspended")

    async def resume(self, vps):
        code, _, err = await self._docker("start", vps["container"], timeout=60)
        if code != 0:
            raise RuntimeError(err[-300:] or "Resume failed.")
        return self.db.update(vps["id"], status="running")

    async def sync_status(self, vps):
        """Read the real container state and store it."""
        code, out, _ = await self._docker(
            "inspect", "-f", "{{.State.Running}}|{{.State.Status}}",
            vps["container"], timeout=20)
        if code != 0:
            return self.db.update(vps["id"], status="missing")
        running, _, state = out.partition("|")
        if running.strip() == "true":
            status = "running"
        else:
            status = "stopped"
            if vps["status"] == "suspended":
                status = "suspended"
        if vps["status"] == "expired":
            status = "expired"
        return self.db.update(vps["id"], status=status)

    # ------------------------------------------------------------- monitoring
    async def docker_info(self):
        code, out, _ = await self._docker(
            "info", "--format",
            "{{.ServerVersion}}|{{.ContainersRunning}}|{{.Containers}}|"
            "{{.OperatingSystem}}", timeout=20)
        if code != 0:
            return {"version": "not running", "running": 0, "total": 0,
                    "os": "unknown"}
        parts = (out.split("|") + ["", "", "", ""])[:4]
        return {
            "version": parts[0] or "unknown",
            "running": int(parts[1] or 0),
            "total": int(parts[2] or 0),
            "os": parts[3] or "unknown",
        }

    def extend(self, vps, days=None):
        days = config.RENEW_DAYS if days is None else days
        base = max(utcnow(), from_iso(vps["expires_at"]))
        return self.db.update(vps["id"], expires_at=to_iso(
            base + timedelta(days=days)))
