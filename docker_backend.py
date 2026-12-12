"""Docker backend: one container per VPS, with its own IPv4 address.

Each VPS is one container of DOCKER_IMAGE (hopingboyz/debian13vm by
default). That image boots a full Debian machine with KVM inside the
container, so the container needs /dev/kvm, RAM, CPU and disk settings.

Users reach the machine through sshx only.
"""
import asyncio
import logging
import os

import config
import node

log = logging.getLogger("goatthebot")

# Install curl, so the sshx installer can run.
TOOL_SCRIPT = (
    'cd /; if ! command -v curl >/dev/null 2>&1; then '
    '(apt-get update -y -qq && DEBIAN_FRONTEND=noninteractive '
    'apt-get install -y -qq curl ca-certificates) >/dev/null 2>&1 || true; '
    'fi; ' + node.sshx_install_script()
)


class DockerBackend:
    kind = "docker"
    title = "Docker container"

    def __init__(self, db):
        self.db = db

    # -------------------------------------------------------------- helpers
    async def _docker(self, *args, timeout=300):
        return await node.run("docker", *args, timeout=timeout)

    async def available(self):
        if not node.have("docker"):
            return False
        try:
            code, _, _ = await self._docker(
                "info", "--format", "{{.ServerVersion}}", timeout=15)
        except Exception:
            return False
        return code == 0

    async def prepare(self):
        """Create the VPS network and pull the image in the background."""
        await self.ensure_network()
        try:
            await self._docker("pull", config.DOCKER_IMAGE, timeout=900)
        except Exception:
            pass

    async def ensure_network(self):
        code, _, _ = await self._docker(
            "network", "inspect", config.DOCKER_NETWORK, timeout=20)
        if code == 0:
            return
        code, out, err = await self._docker(
            "network", "create",
            "--driver", "bridge",
            "--subnet", str(config.NETWORK),
            "--gateway", config.NET_GATEWAY,
            config.DOCKER_NETWORK, timeout=60)
        if code != 0:
            raise RuntimeError(
                "Docker could not create the network `{0}` for {1}: {2}.\n"
                "Change NET_SUBNET in .env (for example 78.23.0.0/24) and "
                "delete the old network with `docker network rm {0}`.".format(
                    config.DOCKER_NETWORK, config.NETWORK,
                    (err or out)[-200:] or "unknown error"))

    async def _running(self, row):
        code, out, _ = await self._docker(
            "inspect", "-f", "{{.State.Running}}", row["container"], timeout=25)
        return code == 0 and out.strip().lower() == "true"

    # ----------------------------------------------------------- lifecycle
    def _host_ports(self, row):
        """Three free host ports: console, SSH and web panel of the VM."""
        raw = (row.get("ports") or "").strip()
        parts = [p.strip() for p in raw.split(",") if p.strip().isdigit()]
        if len(parts) == 3:
            return parts
        used = set(self.db.used_ports()) | {row["port"]}
        ports = []
        for _ in range(3):
            while True:
                port = node.free_port(self.db)
                if port not in used:
                    break
            used.add(port)
            ports.append(str(port))
        text = ",".join(ports)
        self.db.update(row["id"], ports=text)
        try:
            row["ports"] = text
        except Exception:
            pass
        return ports

    def _run_args(self, row, a_ram, a_cores, a_disk):
        """The docker run command for one VPS, like the image README shows."""
        name = row["container"]
        host_vnc, host_ssh, host_web = self._host_ports(row)
        args = [
            "run", "-d",
            "--name", name,
            "--label", "goatthebot.managed=true",
            "--label", "goatthebot.owner={0}".format(row["owner_id"]),
            "--restart", "unless-stopped",
            "--hostname", name,
            "--network", config.DOCKER_NETWORK,
            "--ip", row["ip"],
            "--cpus", str(a_cores),
            "--memory", "{0}m".format(a_ram),
            "--memory-swap", "{0}m".format(a_ram),
            "-p", "{0}:{1}".format(host_vnc, config.DOCKER_VNC_PORT),
            "-p", "{0}:{1}".format(host_ssh, config.DOCKER_SSH_PORT),
            "-p", "{0}:{1}".format(host_web, config.DOCKER_WEB_PORT),
            "-v", "{0}_data:{1}".format(name, config.DOCKER_VOLUME_DIR),
            "-e", "RAM={0}".format(a_ram),
            "-e", "CPU={0}".format(a_cores),
            "-e", "DISK={0}".format(a_disk or 0),
            "-e", "ROOT_PASS={0}".format(row["password"]),
            "-e", "VNC_PASS={0}".format(row["password"]),
            "-e", "BRAND_NAME={0}".format(config.DOCKER_BRAND_NAME),
            "-e", "BRAND_VERSION={0}".format(config.DOCKER_BRAND_VERSION),
        ]
        if os.path.exists("/dev/kvm"):
            args += ["--device", "/dev/kvm"]
        if a_disk:
            args += ["--storage-opt", "size={0}G".format(a_disk)]
        # No command after the image name: the image starts the VM itself.
        args.append(config.DOCKER_IMAGE)
        return args

    async def _start_container(self, row, a_ram, a_cores, a_disk):
        args = self._run_args(row, a_ram, a_cores, a_disk)
        code, _, err = await self._docker(*args)
        if code != 0 and a_disk:
            # Some storage drivers do not support a disk quota.
            await self._docker("rm", "-f", row["container"], timeout=90)
            args = self._run_args(row, a_ram, a_cores, 0)
            code, _, err = await self._docker(*args)
        return code, err

    async def provision(self, row):
        await self.ensure_network()
        code, err = await self._start_container(
            row, row["ram"], row["cores"], row["disk"])
        if code != 0:
            raise RuntimeError(
                "Docker could not start the VPS: {0}".format(
                    err[-400:] or "unknown error"))
        # Install sshx in the background: creation does not wait for it.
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
        code, out, err = await self._docker(
            "exec", "-u", "root", row["container"],
            "/bin/sh", "-c", TOOL_SCRIPT, timeout=420)
        if "SSHX_MISSING" in (out or "") or code != 0:
            raise RuntimeError(
                "Could not install sshx in the VPS: {0}".format(
                    (err or out)[-300:] or "no internet access"))
        return out

    async def start(self, row):
        code, _, err = await self._docker("start", row["container"], timeout=90)
        if code != 0:
            raise RuntimeError(err[-300:] or "Start failed.")
        return self.db.update(row["id"], status="running")

    async def stop(self, row):
        code, _, err = await self._docker("stop", row["container"], timeout=90)
        if code != 0:
            raise RuntimeError(err[-300:] or "Stop failed.")
        return self.db.update(row["id"], status="stopped", sshx_url="")

    async def restart(self, row):
        code, _, err = await self._docker("restart", row["container"],
                                         timeout=120)
        if code != 0:
            raise RuntimeError(err[-300:] or "Restart failed.")
        return self.db.update(row["id"], status="running", sshx_url="")

    async def destroy(self, row):
        await self._docker("rm", "-f", row["container"], timeout=120)
        await self._docker("volume", "rm", "-f",
                           "{0}_data".format(row["container"]), timeout=60)
        self.db.delete(row["id"])

    async def reinstall(self, row):
        await self._docker("rm", "-f", row["container"], timeout=120)
        password = node.pick(16)
        code, err = await self._start_container(
            row, row["ram"], row["cores"], row["disk"])
        if code != 0:
            raise RuntimeError(err[-300:] or "Reinstall failed.")
        asyncio.create_task(self._warm_sshx(row))
        return self.db.update(row["id"], password=password, sshx_url="",
                              status="running")

    async def suspend(self, row):
        await self._docker("stop", row["container"], timeout=90)
        return self.db.update(row["id"], status="suspended", sshx_url="")

    async def resume(self, row):
        code, _, err = await self._docker("start", row["container"], timeout=90)
        if code != 0:
            raise RuntimeError(err[-300:] or "Resume failed.")
        return self.db.update(row["id"], status="running")

    async def sync_status(self, row):
        code, out, _ = await self._docker(
            "inspect", "-f", "{{.State.Running}}|{{.State.Status}}",
            row["container"], timeout=25)
        if code != 0:
            return self.db.update(row["id"], status="missing")
        running, _, _state = out.partition("|")
        if row["status"] in ("suspended", "expired"):
            return self.db.update(row["id"], status=row["status"])
        status = "running" if running.strip().lower() == "true" else "stopped"
        return self.db.update(row["id"], status=status)

    # ---------------------------------------------------------------- sshx
    async def _start_sshx(self, row):
        """Start sshx in the background with `docker exec -d`.

        A detached exec keeps the sshx process alive after the bot's
        command returns, so the sshx.io link stays open.
        """
        script = (
            node.sshx_prelude() +
            'BIN="$(command -v sshx 2>/dev/null || echo /usr/local/bin/sshx)"; '
            '[ -x "$BIN" ] || { echo SSHX_MISSING; exit 1; }; '
            'if command -v pkill >/dev/null 2>&1; then '
            'pkill -f "[s]shx" >/dev/null 2>&1 || true; sleep 1; fi; '
            'rm -f /tmp/sshx.log; '
            'cd "$HOME" 2>/dev/null || cd /; '
            'nohup "$BIN" -q >/tmp/sshx.log 2>&1 </dev/null & '
            'echo SSHX_STARTED'
        )
        return await self._docker(
            "exec", "-d", "-u", "root", row["container"],
            "/bin/sh", "-c", script, timeout=60)

    async def _read_log(self, row):
        code, out, _ = await self._docker(
            "exec", "-u", "root", row["container"],
            "/bin/sh", "-c", node.sshx_log_script(), timeout=30)
        return out if code == 0 else ""

    async def sshx(self, row):
        """Install sshx when needed, start it, and return the sshx.io link."""
        if not await self._running(row):
            raise RuntimeError(
                "The VPS is not running. Start it with `<start` first.")

        await self._install_sshx(row)

        last_error = ""
        for attempt in (1, 2):
            code, _, err = await self._start_sshx(row)
            if code != 0:
                last_error = node.sshx_failure_hint(err)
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

    # ---------------------------------------------------------------- info
    async def info(self):
        code, out, _ = await self._docker(
            "info", "--format",
            "{{.ServerVersion}}|{{.ContainersRunning}}|{{.Containers}}|"
            "{{.OperatingSystem}}", timeout=25)
        if code != 0:
            return {"detail": "Docker is not running", "running": 0,
                    "total": 0}
        parts = (out.split("|") + ["", "", "", ""])[:4]
        return {
            "detail": "Docker {0} on {1}".format(
                parts[0] or "unknown", parts[3] or "unknown"),
            "running": int(parts[1] or 0),
            "total": int(parts[2] or 0),
        }
