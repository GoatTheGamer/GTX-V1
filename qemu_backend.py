"""QEMU + KVM backend: one real virtual machine per VPS.

Each VM is a full virtual machine with KVM hardware acceleration, a cloud
image disk and its own random IPv4 address. The VM runs an SSH server that
only the bot uses, to start the sshx session. Users get the sshx.io link and
never an SSH command.
"""
import asyncio
import logging
import os
import shutil
from pathlib import Path

import aiohttp

import config
import node

log = logging.getLogger("goatthebot")


class QEMUBackend:
    kind = "qemu"
    title = "QEMU virtual machine (KVM)"

    def __init__(self, db):
        self.db = db
        self._ready = False

    # -------------------------------------------------------------- helpers
    def base_image(self):
        return Path(config.QEMU_DIR) / config.QEMU_BASE_IMAGE

    def vm_dir(self):
        path = Path(config.QEMU_DIR) / "vms"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def disk_path(self, row):
        return self.vm_dir() / "{0}.qcow2".format(row["container"])

    def seed_path(self, row):
        return self.vm_dir() / "{0}-seed.iso".format(row["container"])

    def pid_path(self, row):
        return self.vm_dir() / "{0}.pid".format(row["container"])

    def console_path(self, row):
        return self.vm_dir() / "{0}.log".format(row["container"])

    def key_path(self):
        return Path(config.QEMU_KEY)

    def pid_alive(self, row):
        path = self.pid_path(row)
        try:
            pid = int(path.read_text().strip())
        except Exception:
            return False
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    async def _run(self, *args, timeout=300):
        return await node.run(*args, timeout=timeout)

    # -------------------------------------------------------------- support
    async def available(self):
        if not node.have(config.QEMU_BINARY) or not node.have(config.QEMU_IMG):
            return False
        if not os.path.exists("/dev/kvm"):
            return False
        return os.access("/dev/kvm", os.R_OK | os.W_OK)

    def reason(self):
        if not node.have(config.QEMU_BINARY):
            return "`{0}` is not installed".format(config.QEMU_BINARY)
        if not os.path.exists("/dev/kvm"):
            return "`/dev/kvm` is missing (no KVM on this host)"
        if not os.access("/dev/kvm", os.R_OK | os.W_OK):
            return "`/dev/kvm` is not readable for this user"
        return "ok"

    async def prepare(self):
        if self._ready:
            return
        Path(config.QEMU_DIR).mkdir(parents=True, exist_ok=True)
        self.vm_dir()
        self.key_path().parent.mkdir(parents=True, exist_ok=True)
        await self._ensure_key()
        await self._ensure_base_image()
        self._ready = True

    async def _ensure_key(self):
        key = self.key_path()
        if key.exists():
            return
        code, _, err = await self._run(
            "ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "goatthebot",
            "-f", str(key), timeout=60)
        if code != 0:
            raise RuntimeError("ssh-keygen failed: {0}".format(err[-200:]))

    def public_key(self):
        text = Path(str(self.key_path()) + ".pub").read_text().strip()
        return text

    async def _ensure_base_image(self):
        path = self.base_image()
        if path.exists() and path.stat().st_size > 50 * 1024 * 1024:
            return
        if not config.QEMU_IMAGE_URL:
            raise RuntimeError(
                "QEMU_BASE_IMAGE is missing and QEMU_IMAGE_URL is empty.")
        part = Path(str(path) + ".part")
        timeout = aiohttp.ClientTimeout(total=3600, sock_read=300)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(config.QEMU_IMAGE_URL) as resp:
                    resp.raise_for_status()
                    with open(part, "wb") as handle:
                        async for chunk in resp.content.iter_chunked(
                                1024 * 512):
                            handle.write(chunk)
        except Exception as exc:
            part.unlink(missing_ok=True)
            raise RuntimeError(
                "Could not download the cloud image: {0}".format(exc))
        part.replace(path)

    # ------------------------------------------------------------ cloud-init
    def _user_data(self, row):
        return (
            "#cloud-config\n"
            "hostname: {host}\n"
            "manage_etc_hosts: true\n"
            "disable_root: false\n"
            "ssh_pwauth: false\n"
            "users:\n"
            "  - name: root\n"
            "    lock_passwd: false\n"
            "    ssh_authorized_keys:\n"
            "      - {key}\n"
            "chpasswd:\n"
            "  expire: false\n"
            "  list: |\n"
            "    root:{password}\n"
            "runcmd:\n"
            "  - [ sh, -c, \"command -v curl >/dev/null 2>&1 || "
            "(apt-get update -y && DEBIAN_FRONTEND=noninteractive "
            "apt-get install -y curl ca-certificates) >/dev/null 2>&1 || "
            "(dnf install -y curl) >/dev/null 2>&1 || true\" ]\n"
            "final_message: \"goatthebot vm is up\"\n"
        ).format(host=row["container"][:40], key=self.public_key(),
                 password=row["password"])

    def _meta_data(self, row):
        return (
            "instance-id: {0}\n"
            "local-hostname: {0}\n"
        ).format(row["container"])

    async def _make_seed(self, row):
        folder = self.vm_dir() / row["container"]
        folder.mkdir(parents=True, exist_ok=True)
        user_data = folder / "user-data"
        meta_data = folder / "meta-data"
        user_data.write_text(self._user_data(row))
        meta_data.write_text(self._meta_data(row))
        seed = self.seed_path(row)

        if node.have("cloud-localds"):
            code, _, err = await self._run(
                "cloud-localds", str(seed), str(user_data), str(meta_data),
                timeout=120)
            if code == 0:
                return
        for tool in ("genisoimage", "mkisofs", "xorriso"):
            if not node.have(tool):
                continue
            if tool == "xorriso":
                args = ("xorriso", "-as", "mkisofs", "-output", str(seed),
                        "-volid", "cidata", "-joliet", "-rock",
                        str(user_data), str(meta_data))
            else:
                args = (tool, "-output", str(seed), "-volid", "cidata",
                        "-joliet", "-rock", str(user_data), str(meta_data))
            code, _, _ = await self._run(*args, timeout=120)
            if code == 0:
                return
        raise RuntimeError(
            "No ISO tool found. Install cloud-image-utils or genisoimage.")

    # ------------------------------------------------------------ lifecycle
    def _boot_args(self, row):
        return [
            config.QEMU_BINARY,
            "-enable-kvm",
            "-cpu", config.QEMU_CPU_MODE,
            "-smp", str(row["cores"]),
            "-m", str(row["ram"]),
            "-name", row["container"],
            "-display", "none",
            "-daemonize",
            "-pidfile", str(self.pid_path(row)),
            "-serial", "file:{0}".format(self.console_path(row)),
            "-drive", "file={0},if=virtio,format=qcow2,cache=writeback".format(
                self.disk_path(row)),
            "-drive", "file={0},media=cdrom,readonly=on".format(
                self.seed_path(row)),
            "-netdev", (
                "user,id=net0,net={net},hostname={host},dhcpstart={ip},"
                "hostfwd=tcp:127.0.0.1:{port}-:22"
            ).format(net=str(config.NETWORK), host=row["container"],
                     ip=row["ip"], port=row["port"]),
            "-device", "virtio-net-pci,netdev=net0",
            "-no-reboot",
        ]

    async def _boot(self, row):
        if self.pid_alive(row):
            return
        code, out, err = await self._run(*self._boot_args(row), timeout=120)
        if code != 0:
            raise RuntimeError(
                "QEMU could not start the VM: {0}".format(
                    (err or out)[-400:] or "unknown error"))

    async def _ssh(self, row, script, timeout=120):
        key = str(self.key_path())
        args = (
            "ssh", "-i", key,
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "LogLevel=ERROR",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=8",
            "-p", str(row["port"]),
            "root@127.0.0.1",
            script,
        )
        return await self._run(*args, timeout=timeout)

    async def _wait_ssh(self, row):
        deadline = asyncio.get_event_loop().time() + config.QEMU_BOOT_TIMEOUT
        while asyncio.get_event_loop().time() < deadline:
            code, _, _ = await self._ssh(row, "true", timeout=20)
            if code == 0:
                return True
            await asyncio.sleep(3)
        return False

    async def provision(self, row):
        await self.prepare()
        disk = self.disk_path(row)
        if disk.exists():
            disk.unlink()
        code, _, err = await self._run(
            config.QEMU_IMG, "create", "-f", "qcow2", "-F", "qcow2",
            "-b", str(self.base_image()), str(disk),
            "{0}G".format(row["disk"]), timeout=180)
        if code != 0:
            raise RuntimeError("qemu-img failed: {0}".format(err[-300:]))
        await self._make_seed(row)
        await self._boot(row)
        if not await self._wait_ssh(row):
            raise RuntimeError(
                "The VM did not answer in {0}s. Check the KVM support on "
                "this host.".format(config.QEMU_BOOT_TIMEOUT))
        # Install sshx now, so the first <sshx is fast.
        asyncio.create_task(self._warm_sshx(row))
        return row

    async def _warm_sshx(self, row):
        try:
            await self._install_sshx(row)
            log.info("sshx is installed in %s", row["container"])
        except Exception as exc:
            log.warning("sshx install skipped for %s: %s",
                        row["container"], exc)

    async def _install_sshx(self, row):
        """Install curl and sshx inside the VM."""
        script = (
            "cd /; if ! command -v sshx >/dev/null 2>&1; then "
            "(command -v curl >/dev/null 2>&1 || "
            "DEBIAN_FRONTEND=noninteractive apt-get update -qq >/dev/null "
            "2>&1 && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "
            "curl ca-certificates >/dev/null 2>&1) || true; fi; "
            + node.sshx_install_script()
        )
        code, out, err = await self._ssh(row, script, timeout=420)
        if "SSHX_MISSING" in (out or "") or code != 0:
            raise RuntimeError(
                "Could not install sshx in the VM: {0}".format(
                    (err or out)[-300:] or "no internet access"))
        return out

    async def start(self, row):
        await self._boot(row)
        if not await self._wait_ssh(row):
            raise RuntimeError("The VM did not come back in time.")
        return self.db.update(row["id"], status="running")

    async def stop(self, row):
        path = self.pid_path(row)
        try:
            pid = int(path.read_text().strip())
        except Exception:
            return self.db.update(row["id"], status="stopped")
        try:
            os.kill(pid, 15)
        except OSError:
            pass
        for _ in range(30):
            if not self.pid_alive(row):
                break
            await asyncio.sleep(1)
        else:
            try:
                os.kill(pid, 9)
            except OSError:
                pass
        path.unlink(missing_ok=True)
        return self.db.update(row["id"], status="stopped", sshx_url="")

    async def restart(self, row):
        await self.stop(row)
        return await self.start(row)

    async def destroy(self, row):
        await self.stop(row)
        for path in (self.disk_path(row), self.seed_path(row),
                     self.console_path(row)):
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass
        folder = self.vm_dir() / row["container"]
        shutil.rmtree(folder, ignore_errors=True)
        self.db.delete(row["id"])

    async def reinstall(self, row):
        await self.stop(row)
        password = node.pick(16)
        row = self.db.update(row["id"], password=password, sshx_url="",
                             status="creating")
        await self.provision(row)
        return self.db.update(row["id"], status="running")

    async def suspend(self, row):
        await self.stop(row)
        return self.db.update(row["id"], status="suspended")

    async def resume(self, row):
        return await self.start(row)

    async def sync_status(self, row):
        if row["status"] in ("suspended", "expired"):
            return self.db.update(row["id"], status=row["status"])
        if self.pid_alive(row):
            return self.db.update(row["id"], status="running")
        return self.db.update(row["id"], status="stopped")

    # ---------------------------------------------------------------- sshx
    async def _read_log(self, row):
        code, out, _ = await self._ssh(row, node.sshx_log_script(), timeout=30)
        return out if code == 0 else ""

    async def sshx(self, row):
        """Install sshx when needed, start it, and return the sshx.io link."""
        if not self.pid_alive(row):
            raise RuntimeError(
                "The VM is not running. Start it with `<start` first.")

        await self._install_sshx(row)

        last_error = ""
        for attempt in (1, 2):
            code, out, err = await self._ssh(
                row, node.sshx_start_script(), timeout=120)
            if "SSHX_MISSING" in (out or ""):
                raise RuntimeError(
                    "sshx is not installed in the VM and could not be "
                    "downloaded. Check the internet access of the machine.")
            if code != 0 and "SSHX_STARTED" not in (out or ""):
                last_error = node.sshx_failure_hint(err or out)
            else:
                link, log_text = await node.collect_sshx(
                    lambda: self._read_log(row))
                if link:
                    if not await node.link_alive(link):
                        log.warning("sshx link did not answer yet: %s", link)
                    self.db.update(row["id"], sshx_url=link)
                    return link
                last_error = node.sshx_failure_hint(log_text)
            log.warning("sshx try %s for %s failed: %s", attempt,
                        row["container"], last_error)
            await asyncio.sleep(2)
        raise RuntimeError(
            "sshx did not send a link after 2 tries.\n```\n{0}\n```".format(
                last_error or "no output from sshx"))

    async def info(self):
        kernel = ""
        try:
            kernel = Path("/dev/kvm").exists() and "KVM ready" or "no KVM"
        except Exception:
            kernel = "unknown"
        return {"detail": "QEMU {0} | {1}".format(
            config.QEMU_BINARY, kernel), "running": 0, "total": 0}
