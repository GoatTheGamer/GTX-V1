"""Docker backend: one container per VPS, with its own IPv4 address."""
import config
import node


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
        await self._docker(
            "network", "create",
            "--driver", "bridge",
            "--subnet", str(config.NETWORK),
            "--gateway", config.NET_GATEWAY,
            config.DOCKER_NETWORK, timeout=60)

    # ----------------------------------------------------------- lifecycle
    async def _run_args(self, row, a_ram, a_cores, a_disk, a_password):
        args = [
            "run", "-d",
            "--name", row["container"],
            "--label", "goatthebot.managed=true",
            "--label", "goatthebot.owner={0}".format(row["owner_id"]),
            "--restart", "unless-stopped",
            "--hostname", row["container"],
            "--cpus", str(a_cores),
            "--memory", "{0}m".format(a_ram),
            "--memory-swap", "{0}m".format(a_ram),
            "--network", config.DOCKER_NETWORK,
            "--ip", row["ip"],
            "-p", "{0}:{1}".format(row["port"], config.SSH_CONTAINER_PORT),
            "-e", "PUID=1000",
            "-e", "PGID=1000",
            "-e", "TZ=Etc/UTC",
            "-e", "USER_NAME={0}".format(config.DEFAULT_USER),
            "-e", "USER_PASSWORD={0}".format(a_password),
            "-e", "PASSWORD_ACCESS=true",
            "-e", "SUDO_ACCESS=true",
        ]
        if a_disk:
            args += ["--storage-opt", "size={0}G".format(a_disk)]
        args.append(config.DOCKER_IMAGE)
        return args

    async def _start_container(self, row, a_ram, a_cores, a_disk, a_password):
        args = await self._run_args(row, a_ram, a_cores, a_disk, a_password)
        code, _, err = await self._docker(*args)
        if code != 0 and a_disk:
            await self._docker("rm", "-f", row["container"], timeout=90)
            args = await self._run_args(row, a_ram, a_cores, 0, a_password)
            code, _, err = await self._docker(*args)
        return code, err

    async def provision(self, row):
        await self.ensure_network()
        code, err = await self._start_container(
            row, row["ram"], row["cores"], row["disk"], row["password"])
        if code != 0:
            raise RuntimeError(
                "Docker could not start the VPS: {0}".format(
                    err[-400:] or "unknown error"))
        return row

    async def start(self, row):
        code, _, err = await self._docker("start", row["container"], timeout=90)
        if code != 0:
            raise RuntimeError(err[-300:] or "Start failed.")
        return self.db.update(row["id"], status="running")

    async def stop(self, row):
        code, _, err = await self._docker("stop", row["container"], timeout=90)
        if code != 0:
            raise RuntimeError(err[-300:] or "Stop failed.")
        return self.db.update(row["id"], status="stopped")

    async def restart(self, row):
        code, _, err = await self._docker("restart", row["container"],
                                         timeout=120)
        if code != 0:
            raise RuntimeError(err[-300:] or "Restart failed.")
        return self.db.update(row["id"], status="running")

    async def destroy(self, row):
        await self._docker("rm", "-f", row["container"], timeout=120)
        self.db.delete(row["id"])

    async def reinstall(self, row):
        await self._docker("rm", "-f", row["container"], timeout=120)
        password = node.pick(16)
        code, err = await self._start_container(
            row, row["ram"], row["cores"], row["disk"], password)
        if code != 0:
            raise RuntimeError(err[-300:] or "Reinstall failed.")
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
        status = "running" if running.strip() == "true" else "stopped"
        return self.db.update(row["id"], status=status)

    # ---------------------------------------------------------------- sshx
    async def sshx(self, row):
        """Start an sshx session in the container and return its link."""
        code, out, err = await self._docker(
            "exec", "-u", "root", row["container"],
            "/bin/sh", "-lc", node.sshx_script(),
            timeout=max(60, config.SSHX_WAIT_SECONDS + 60))
        if code != 0:
            raise RuntimeError(
                "Could not open the sshx session: {0}".format(
                    (err or out)[-300:] or "container is not running"))
        link = node.parse_sshx(out)
        if not link:
            raise RuntimeError(
                "sshx did not send a link. Output: {0}".format(
                    (out or err)[-300:] or "empty"))
        self.db.update(row["id"], sshx_url=link)
        return link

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
