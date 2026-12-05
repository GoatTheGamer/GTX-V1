"""The Docker engine behind Miracle VM1.

Every machine is one container built from a *QEMU-in-Docker* image:

    docker run -d --name MIRACLE123456 --restart unless-stopped \
        --device /dev/kvm -p 22001:2222 -p 22002:22 -v MIRACLE123456_data:/vm \
        -e RAM=6144 -e CPU=4 -e DISK=150 -e ROOT_PASS=... \
        -e BRAND_NAME=Debian -e BRAND_VERSION=13 hopingboyz/debian13vm

The container boots a real virtual machine, which is why `free -h`, `df -h`
and `neofetch` inside it show **that machine's** RAM, disk and CPU instead of
the host's.

Only SSH is published.  The image also speaks VNC, but that port is never
mapped, so there is no VNC surface at all: access is an sshx browser terminal
that the bot starts *inside the guest* (as many as you want, at the same time).

Several hosts can be driven at once: a "node" is just a Docker endpoint, so a
second server is `NODE_EDGE_DOCKER_HOST=ssh://root@10.0.0.5`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import socket
import string
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from core.distros import get_distro
from core.store import VPS

if TYPE_CHECKING:  # pragma: no cover
    from core.config import Settings

log = logging.getLogger("miracle.docker")

# Where sshd listens inside the published images.  2222 is the documented one;
# some tags of the same family listen on 22, so both are mapped and the bot
# keeps whichever actually answers.
GUEST_SSH_PORTS = (2222, 22)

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

SSHX_URL_RE = re.compile(r"https?://sshx\.io/s/[A-Za-z0-9]+(?:#[A-Za-z0-9]+)?")
MARK_RE = re.compile(r"^MIRACLE_([A-Z0-9_]+)=(.*)$", re.MULTILINE)

# Installs sshx inside the guest.  Idempotent: safe to run on every boot.
#
# Three chances are tried, because a fresh guest often has no `curl` yet and
# the network can still be settling right after boot:
#   1. the official installer (`curl https://sshx.io/get | sh`),
#   2. the same installer again after a pause,
#   3. the release binary downloaded straight from GitHub.
# Every step is logged, and the log tail is echoed on failure so the bot can
# tell the owner *why* it failed instead of "sshx is missing".
SSHX_INSTALL = r"""
export DEBIAN_FRONTEND=noninteractive
export PATH="$PATH:/usr/local/bin:/usr/bin:/root/.local/bin:/bin"
LOG=/tmp/miracle-sshx-install.log
: > "$LOG" 2>/dev/null || true

have_sshx() {
  command -v sshx >/dev/null 2>&1 && return 0
  [ -x /root/.local/bin/sshx ] && return 0
  return 1
}

if have_sshx; then
  if [ ! -x /usr/local/bin/sshx ] && [ -x /root/.local/bin/sshx ]; then
    ln -sf /root/.local/bin/sshx /usr/local/bin/sshx 2>/dev/null || true
  fi
  echo MIRACLE_SSHX=already-installed
  echo MIRACLE_SSHX_BIN=$(command -v sshx 2>/dev/null || echo /root/.local/bin/sshx)
  exit 0
fi

# ---- 1. a downloader is required -------------------------------------------
i=0
while [ "$i" -lt 3 ]; do
  command -v curl >/dev/null 2>&1 && break
  command -v wget >/dev/null 2>&1 && break
  if command -v apt-get >/dev/null 2>&1; then
    (apt-get update -qq && apt-get install -y -qq curl ca-certificates tar gzip xz-utils) >>"$LOG" 2>&1
  elif command -v dnf >/dev/null 2>&1; then
    (dnf install -y -q curl ca-certificates tar gzip xz) >>"$LOG" 2>&1
  elif command -v yum >/dev/null 2>&1; then
    (yum install -y -q curl ca-certificates tar gzip xz) >>"$LOG" 2>&1
  elif command -v apk >/dev/null 2>&1; then
    (apk add --no-cache curl ca-certificates tar gzip xz) >>"$LOG" 2>&1
  fi
  i=$((i + 1))
  sleep 5
done

download() {
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 3 --max-time 180 -o "$2" "$1"
  elif command -v wget >/dev/null 2>&1; then
    wget -q -T 180 -O "$2" "$1"
  else
    return 1
  fi
}

# ---- 2. the official installer, twice --------------------------------------
i=0
while [ "$i" -lt 2 ]; do
  have_sshx && break
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 2 --max-time 120 https://sshx.io/get 2>>"$LOG" | sh >>"$LOG" 2>&1
  elif command -v wget >/dev/null 2>&1; then
    wget -q -T 120 -O - https://sshx.io/get 2>>"$LOG" | sh >>"$LOG" 2>&1
  fi
  have_sshx && break
  i=$((i + 1))
  sleep 6
done

# ---- 3. the release binary straight from GitHub ----------------------------
if ! have_sshx; then
  MACHINE=$(uname -m 2>/dev/null || echo x86_64)
  case "$MACHINE" in
    aarch64|arm64) ARCH=aarch64 ;;
    *) ARCH=x86_64 ;;
  esac
  for TAG in latest/download v0.2.7/download v0.2.6/download; do
    URL="https://github.com/ekzhang/sshx/releases/$TAG/sshx-$ARCH-unknown-linux-musl.tar.gz"
    if download "$URL" /tmp/sshx-release.tar.gz >>"$LOG" 2>&1; then
      rm -rf /tmp/sshx-extract
      mkdir -p /tmp/sshx-extract
      (tar -xzf /tmp/sshx-release.tar.gz -C /tmp/sshx-extract 2>>"$LOG" \
        || tar -xf /tmp/sshx-release.tar.gz -C /tmp/sshx-extract 2>>"$LOG") || true
      BIN=$(find /tmp/sshx-extract -type f -name sshx 2>/dev/null | head -n 1)
      if [ -n "$BIN" ]; then
        cp "$BIN" /usr/local/bin/sshx 2>>"$LOG" && chmod 0755 /usr/local/bin/sshx
      fi
      have_sshx && break
    fi
  done
fi

have_sshx || [ -x /usr/local/bin/sshx ]
export PATH="$PATH:/usr/local/bin:/root/.local/bin"
if have_sshx; then
  echo MIRACLE_SSHX=installed
  echo MIRACLE_SSHX_BIN=$(command -v sshx 2>/dev/null || echo /usr/local/bin/sshx)
else
  echo MIRACLE_SSHX_ERROR=install-failed
  echo MIRACLE_SSHX_LOG_START
  tail -n 14 "$LOG" 2>/dev/null
  echo MIRACLE_SSHX_LOG_END
fi
"""

# Starts ONE session and prints its link plus its pid.  It never touches
# sessions that are already open, so a machine can hold many at once.
#
# Each session runs in its *own process group* (setsid), with its own log and
# its own binary path.  Killing one session therefore cannot take the others
# down, which is what used to make the second terminal close the first.
SSHX_START = r"""
export DEBIAN_FRONTEND=noninteractive
export PATH="$PATH:/usr/local/bin:/root/.local/bin:/usr/bin:/bin"
export TERM="${TERM:-xterm-256color}"
SID=__SID__
LOG=/tmp/miracle-sshx-$SID.log
rm -f "$LOG" 2>/dev/null || true

SSHX_BIN=""
for CAND in "$(command -v sshx 2>/dev/null)" /usr/local/bin/sshx /root/.local/bin/sshx; do
  if [ -n "$CAND" ] && [ -x "$CAND" ]; then
    SSHX_BIN="$CAND"
    break
  fi
done
if [ -z "$SSHX_BIN" ]; then
  echo MIRACLE_SSHX_ERROR=not-installed
  exit 0
fi

if command -v setsid >/dev/null 2>&1; then
  setsid "$SSHX_BIN" > "$LOG" 2>&1 < /dev/null &
else
  nohup "$SSHX_BIN" > "$LOG" 2>&1 < /dev/null &
fi
PID=$!
echo MIRACLE_PID=$PID

# Wait for the link.  A slow link is not a failure: the bot reads the log once
# more before it gives up.
i=0
while [ "$i" -lt 45 ]; do
  if grep -qa 'sshx\.io/s/' "$LOG" 2>/dev/null; then
    break
  fi
  kill -0 "$PID" 2>/dev/null || break
  sleep 1
  i=$((i + 1))
done

if kill -0 "$PID" 2>/dev/null; then
  echo MIRACLE_ALIVE=1
else
  echo MIRACLE_ALIVE=0
fi
grep -a 'sshx\.io/s/' "$LOG" 2>/dev/null | head -n 2
if ! grep -qa 'sshx\.io/s/' "$LOG" 2>/dev/null; then
  tail -n 12 "$LOG" 2>/dev/null
fi
echo
echo MIRACLE_SESSION=$SID
echo MIRACLE_LOG=$LOG
"""

# Live numbers from *inside* the VM.
GUEST_STATS = r"""
CORES=$(getconf _NPROCESSORS_ONLN 2>/dev/null || nproc 2>/dev/null || echo 1)
read T1 I1 <<EOF
$(awk '/^cpu /{t=0; for(i=2;i<=NF;i++) t+=$i; print t, $5+$6}' /proc/stat)
EOF
sleep 1
read T2 I2 <<EOF
$(awk '/^cpu /{t=0; for(i=2;i<=NF;i++) t+=$i; print t, $5+$6}' /proc/stat)
EOF
CPU=$(awk -v t1="$T1" -v i1="$I1" -v t2="$T2" -v i2="$I2" 'BEGIN{dt=t2-t1; di=i2-i1; if(dt<=0){printf "0.0"}else{printf "%.1f", (1-(di/dt))*100}}')
MEMT=$(awk '/^MemTotal:/{print $2}' /proc/meminfo)
MEMA=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)
SWAPT=$(awk '/^SwapTotal:/{print $2}' /proc/meminfo)
SWAPF=$(awk '/^SwapFree:/{print $2}' /proc/meminfo)
DISK=$(df -Pk / | awk 'END{print $2" "$3" "$4}')
UPTIME=$(cut -d. -f1 /proc/uptime)
LOAD=$(cut -d' ' -f1-3 /proc/loadavg)
KERNEL=$(uname -r)
OSNAME=$(sed -n 's/^PRETTY_NAME="\(.*\)"/\1/p' /etc/os-release 2>/dev/null | head -n 1)
PROCS=$(ps -e --no-headers 2>/dev/null | wc -l)
echo "MIRACLE_CPU=$CPU"
echo "MIRACLE_MEM_TOTAL_KB=$MEMT"
echo "MIRACLE_MEM_AVAIL_KB=$MEMA"
echo "MIRACLE_SWAP_TOTAL_KB=$SWAPT"
echo "MIRACLE_SWAP_FREE_KB=$SWAPF"
echo "MIRACLE_DISK_TOTAL_KB=$(echo $DISK | cut -d' ' -f1)"
echo "MIRACLE_DISK_USED_KB=$(echo $DISK | cut -d' ' -f2)"
echo "MIRACLE_DISK_FREE_KB=$(echo $DISK | cut -d' ' -f3)"
echo "MIRACLE_UPTIME=$UPTIME"
echo "MIRACLE_LOAD=$LOAD"
echo "MIRACLE_CORES=$CORES"
echo "MIRACLE_KERNEL=$KERNEL"
echo "MIRACLE_OS=$OSNAME"
echo "MIRACLE_PROCS=$PROCS"
"""


def banner_install(hostname: str = "") -> str:
    """Shell that installs the premium login banner inside the guest.

    Three places get it: the login profile (`/etc/profile.d`), the shell rc
    files (so every new terminal shows it) and a `clear` wrapper, so clearing
    the screen paints the banner again instead of leaving an empty terminal.
    """
    title = hostname or "$(hostname)"
    return r'''
export PATH="$PATH:/usr/local/bin:/usr/bin"
mkdir -p /usr/lib/miracle /etc/profile.d 2>/dev/null || true

cat > /usr/lib/miracle/banner.sh <<'MIRACLE_BANNER'
# MIRACLE VM1 - premium login banner
MIRACLE_DEFAULT_HOST="__TITLE__"
miracle_banner() {
  if [ -z "${TERM:-}" ] || [ "${TERM:-}" = "dumb" ]; then
    printf 'Miracle VM1 - host %s\n' "$(hostname 2>/dev/null || echo "$MIRACLE_DEFAULT_HOST")"
    return 0
  fi
  HOSTNAME_NOW=$(hostname 2>/dev/null || echo "$MIRACLE_DEFAULT_HOST")
  OS=$(sed -n 's/^PRETTY_NAME="\(.*\)"/\1/p' /etc/os-release 2>/dev/null | head -n 1)
  [ -n "$OS" ] || OS="Linux"
  CPU=$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || echo 1)
  RAM_KB=$(awk '/^MemTotal:/{print $2}' /proc/meminfo 2>/dev/null)
  RAM_GB=$(awk -v k="${RAM_KB:-0}" 'BEGIN{printf "%d", (k/1048576)+0.5}')
  [ "${RAM_GB:-0}" -gt 0 ] 2>/dev/null || RAM_GB=1
  DISK_GB=$(df -Pk / 2>/dev/null | awk 'NR==2{printf "%d", ($2/1048576)+0.5}')
  [ -n "$DISK_GB" ] || DISK_GB=0
  UPTIME_S=$(cut -d. -f1 /proc/uptime 2>/dev/null)
  UPTIME_H=$(( ${UPTIME_S:-0} / 3600 ))
  UPTIME_M=$(( (${UPTIME_S:-0} % 3600) / 60 ))
  CYAN='\033[1;36m'
  DIM='\033[2;37m'
  GOLD='\033[1;33m'
  RESET='\033[0m'
  printf '%b' "\033[H\033[2J\033[3J"
  printf '%s\n' ""
  printf '%b' "$CYAN"
  printf '%s\n' '  ███╗   ███╗██╗██████╗  █████╗  ██████╗██╗     ███████╗'
  printf '%s\n' '  ████╗ ████║██║██╔══██╗██╔══██╗██╔════╝██║     ██╔════╝'
  printf '%s\n' '  ██╔████╔██║██║██████╔╝███████║██║     ██║     █████╗  '
  printf '%s\n' '  ██║╚██╔╝██║██║██╔══██╗██╔══██║██║     ██║     ██╔══╝  '
  printf '%s\n' '  ██║ ╚═╝ ██║██║██║  ██║██║  ██║╚██████╗███████╗███████╗'
  printf '%s\n' '  ╚═╝     ╚═╝╚═╝╚═╝  ╚═╝╚═╝  ╚═╝ ╚═════╝╚══════╝╚══════╝'
  printf '%b' "$RESET"
  printf '%b\n' "$DIM   ────────────────────────────────────────────────────────$RESET"
  printf '%b\n' "   ${GOLD}host${RESET}     $HOSTNAME_NOW"
  printf '%b\n' "   ${GOLD}system${RESET}   $OS"
  printf '%b\n' "   ${GOLD}spec${RESET}     ${CPU} vCPU · ${RAM_GB} GB RAM · ${DISK_GB} GB disk"
  printf '%b\n' "   ${GOLD}uptime${RESET}   ${UPTIME_H}h ${UPTIME_M}m"
  printf '%b\n' "$DIM   ────────────────────────────────────────────────────────$RESET"
  printf '%b\n' "$DIM   miracle vm1 · premium kvm · type 'clear' to redraw$RESET"
  printf '%s\n' ""
}
MIRACLE_BANNER

chmod 0644 /usr/lib/miracle/banner.sh 2>/dev/null || true

cat > /etc/profile.d/00-miracle-banner.sh <<'MIRACLE_PROFILE'
# MIRACLE VM1 - show the banner on every login / new terminal
if [ -f /usr/lib/miracle/banner.sh ]; then
  . /usr/lib/miracle/banner.sh
  case $- in
    *i*) miracle_banner ;;
  esac
fi
MIRACLE_PROFILE
chmod 0644 /etc/profile.d/00-miracle-banner.sh 2>/dev/null || true

cat > /usr/local/bin/miracle-banner <<'MIRACLE_BIN'
#!/bin/sh
[ -f /usr/lib/miracle/banner.sh ] && . /usr/lib/miracle/banner.sh && miracle_banner
MIRACLE_BIN
chmod 0755 /usr/local/bin/miracle-banner 2>/dev/null || true

# `clear` redraws the banner instead of leaving a blank screen.
if [ -x /usr/bin/clear ] && [ ! -e /usr/bin/clear.miracle ]; then
  mv /usr/bin/clear /usr/bin/clear.miracle 2>/dev/null || true
fi
cat > /usr/local/bin/clear <<'MIRACLE_CLEAR'
#!/bin/sh
if [ -x /usr/bin/clear.miracle ]; then
  /usr/bin/clear.miracle 2>/dev/null || printf '\033[H\033[2J\033[3J'
else
  printf '\033[H\033[2J\033[3J'
fi
[ -f /usr/lib/miracle/banner.sh ] && . /usr/lib/miracle/banner.sh && miracle_banner
MIRACLE_CLEAR
chmod 0755 /usr/local/bin/clear 2>/dev/null || true

# Non-login interactive shells read the rc files, so hook the banner there too.
for RC in /root/.bashrc /root/.zshrc /root/.profile /etc/bash.bashrc; do
  [ -e "$RC" ] || continue
  grep -q '00-miracle-banner' "$RC" 2>/dev/null && continue
  printf '\n# MIRACLE VM1 banner\n[ -f /etc/profile.d/00-miracle-banner.sh ] && . /etc/profile.d/00-miracle-banner.sh\n' >> "$RC" 2>/dev/null || true
done

hostnamectl set-hostname "$(hostname)" >/dev/null 2>&1 || true
echo MIRACLE_BANNER=ok
'''.replace("__TITLE__", title)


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
    """A password nobody has to invent - always random, never the username."""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def random_vm_name(prefix: str) -> str:
    """`root@MIRACLE482913` style name: the prefix plus six random digits."""
    return f"{prefix}{secrets.randbelow(900000) + 100000}"


def random_session_id() -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(8))


class DockerManager:
    """Owns every container, their ports, and the guest-side helpers."""

    def __init__(self, settings: "Settings") -> None:
        self.settings = settings

    # ------------------------------------------------------------------ shell
    def _node_args(self, node: str | None) -> list[str]:
        target = self.settings.node(node)
        if not target.docker_host:
            return []
        return ["-H", target.docker_host]

    def _docker(
        self, args: list[str], *, node: str | None = None, timeout: float = 120.0
    ) -> subprocess.CompletedProcess:
        binary = shutil.which(self.settings.docker_bin) or self.settings.docker_bin
        try:
            return subprocess.run(
                [binary, *self._node_args(node), *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=os.environ.copy(),
            )
        except FileNotFoundError as exc:
            raise VPSRuntimeError(
                "Docker is not installed on this host. Run `sudo ./scripts/install.sh`."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise VPSRuntimeError(
                f"`docker {' '.join(args[:2])}` timed out after {int(timeout)}s."
            ) from exc

    def _call(
        self, args: list[str], *, node: str | None = None, timeout: float = 120.0
    ) -> str:
        proc = self._docker(args, node=node, timeout=timeout)
        if proc.returncode != 0:
            message = (proc.stderr or proc.stdout or "").strip()
            raise VPSRuntimeError(
                f"`docker {args[0]}` failed: "
                f"{message.splitlines()[-1] if message else 'no output'}"
            )
        return proc.stdout.strip()

    # ------------------------------------------------------------------ info
    async def version(self, node: str | None = None) -> str:
        return await asyncio.to_thread(self._version_sync, node)

    def _version_sync(self, node: str | None = None) -> str:
        proc = self._docker(["version", "--format", "{{.Server.Version}}"], node=node, timeout=20)
        if proc.returncode != 0:
            return "unavailable"
        return proc.stdout.strip() or "unknown"

    async def node_report(self) -> list[dict[str, object]]:
        """One row per configured node: reachable or not, and how many VMs."""

        def _run() -> list[dict[str, object]]:
            rows: list[dict[str, object]] = []
            for node in self.settings.nodes:
                version = self._version_sync(node.name)
                proc = self._docker(
                    ["ps", "-q", "--filter", "label=miracle.managed=1"],
                    node=node.name,
                    timeout=20,
                )
                live = (
                    len([line for line in proc.stdout.splitlines() if line.strip()])
                    if proc.returncode == 0
                    else 0
                )
                rows.append(
                    {
                        "name": node.name,
                        "label": node.label,
                        "remote": node.remote,
                        "endpoint": node.docker_host or "local socket",
                        "version": version,
                        "online": version != "unavailable",
                        "containers": live,
                    }
                )
            return rows

        return await asyncio.to_thread(_run)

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
                "The Docker daemon is not reachable - start it with `sudo systemctl start docker`."
            )
            return problems

        if not self._kvm_present():
            problems.append(
                "/dev/kvm is missing. Enable hardware virtualisation (nested KVM) or the "
                "machines will be extremely slow / refuse to start."
            )
        return problems

    @staticmethod
    def _kvm_present() -> bool:
        return os.path.exists("/dev/kvm")

    async def info(self) -> dict[str, object]:
        return await asyncio.to_thread(self._info_sync)

    def _info_sync(self) -> dict[str, object]:
        version = self._version_sync()
        proc = self._docker(["ps", "-q", "--filter", "label=miracle.managed=1"], timeout=20)
        running = (
            len([line for line in proc.stdout.splitlines() if line.strip()])
            if proc.returncode == 0
            else 0
        )
        return {
            "version": version,
            "kvm": self._kvm_present(),
            "running": running,
            "nodes": len(self.settings.nodes),
        }

    # ----------------------------------------------------------------- images
    async def image_status(self) -> dict[str, bool]:
        return await asyncio.to_thread(self._image_status_sync)

    def _image_status_sync(self) -> dict[str, bool]:
        status: dict[str, bool] = {}
        for key in self.settings.images:
            status[key] = any(self._image_present_sync(image) for image in self.settings.candidate_images(key))
        return status

    def _image_present_sync(self, image: str) -> bool:
        return self._docker(["image", "inspect", image], timeout=30).returncode == 0

    def _pull_sync(self, image: str, node: str | None = None) -> None:
        if self._image_present_sync(image):
            return
        log.info("Pulling %s on %s", image, node or "local")
        proc = self._docker(["pull", image], node=node, timeout=2400)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            raise VPSRuntimeError(
                f"Could not pull `{image}`: {detail[-1] if detail else 'unknown error'}"
            )

    async def ensure_image(self, distro: str, image: str | None = None) -> str:
        """First candidate image that is available (or can be pulled)."""
        target = image or self.settings.image_for(distro)
        return await asyncio.to_thread(self._pull_sync, target)

    # ---------------------------------------------------------------- create
    async def create(self, vps: VPS, image: str | None = None) -> str:
        return await asyncio.to_thread(self._create_sync, vps, image)

    def _create_sync(self, vps: VPS, image: str | None = None) -> str:
        distro = get_distro(vps.distro)
        chosen = image or vps.image or self.settings.image_for(vps.distro)
        self._pull_sync(chosen, vps.node)
        self._docker(["rm", "-f", vps.container], node=vps.node, timeout=90)  # clean leftovers

        ports = [vps.ssh_port]
        if vps.alt_port:
            ports.append(vps.alt_port)
        mappings: list[str] = []
        for host_port, guest_port in zip(ports, GUEST_SSH_PORTS):
            mappings += ["-p", f"{host_port}:{guest_port}"]

        env = {
            # The documented contract.
            "RAM": str(vps.ram),
            "CPU": str(vps.cores),
            "DISK": str(vps.disk),
            "ROOT_PASS": vps.root_pass,
            "VNC_PASS": vps.root_pass,
            "BRAND_NAME": distro.brand_name,
            "BRAND_VERSION": distro.brand_version,
            # Aliases other tags of the same family read.
            "MEMORY": str(vps.ram),
            "RAM_MB": str(vps.ram),
            "CORES": str(vps.cores),
            "VCPU": str(vps.cores),
            "DISK_SIZE": str(vps.disk),
            "STORAGE": str(vps.disk),
            "ROOT_PASSWORD": vps.root_pass,
            "SSH_PASS": vps.root_pass,
            "VNC_PASSWORD": vps.root_pass,
            "OS_NAME": distro.brand_name,
            "OS_VERSION": distro.brand_version,
            "HOSTNAME": vps.hostname or vps.name.lower(),
        }
        env_args: list[str] = []
        for key, value in env.items():
            env_args += ["-e", f"{key}={value}"]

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
            "--label",
            f"miracle.node={vps.node}",
            *mappings,
            "-v",
            f"{vps.volume}:/vm",
            *env_args,
        ]
        if self._kvm_present():
            args += ["--device", "/dev/kvm"]
        args.append(chosen)

        proc = self._docker(args, node=vps.node, timeout=600)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip().splitlines()
            raise VPSRuntimeError(
                "The container did not start: "
                + (detail[-1] if detail else "unknown error")
                + "\nCheck `docker logs` and that /dev/kvm exists."
            )
        return chosen

    # -------------------------------------------------------------- lifecycle
    async def start(self, vps: VPS) -> None:
        await asyncio.to_thread(self._call, ["start", vps.container], node=vps.node)

    async def suspend(self, vps: VPS) -> None:
        """Freeze the machine with `docker pause`.

        Memory stays allocated and the guest keeps its exact state.  Nothing is
        stopped, so nothing is lost - and a frozen machine cannot be reached
        from outside, which is the point.
        """
        await asyncio.to_thread(self._suspend_sync, vps)

    def _suspend_sync(self, vps: VPS) -> None:
        state = self._probe_sync(vps)
        if state.status == "paused":
            return
        if state.status != "running":
            raise VPSRuntimeError(
                f"The machine is `{state.status}`, not running - there is nothing to freeze. "
                "Press RESUME to start it."
            )
        self._call(["pause", vps.container], node=vps.node)

    async def resume(self, vps: VPS) -> None:
        await asyncio.to_thread(self._resume_sync, vps)

    def _resume_sync(self, vps: VPS) -> None:
        state = self._probe_sync(vps)
        if state.status == "paused":
            self._call(["unpause", vps.container], node=vps.node)
        elif state.status in {"running", "restarting"}:
            return
        else:
            self._call(["start", vps.container], node=vps.node)

    async def restart(self, vps: VPS) -> None:
        await asyncio.to_thread(self._restart_sync, vps)

    def _restart_sync(self, vps: VPS) -> None:
        if self._probe_sync(vps).status == "paused":
            self._call(["unpause", vps.container], node=vps.node)
        self._call(["restart", "-t", "20", vps.container], node=vps.node, timeout=180)

    async def stop(self, vps: VPS) -> None:
        await asyncio.to_thread(self._stop_sync, vps)

    def _stop_sync(self, vps: VPS) -> None:
        if self._probe_sync(vps).status == "paused":
            self._call(["unpause", vps.container], node=vps.node)
        self._call(["stop", "-t", "20", vps.container], node=vps.node, timeout=180)

    async def remove_container(self, vps: VPS) -> None:
        """Drop the container but keep its disk, so another image can be tried."""
        await asyncio.to_thread(
            self._docker, ["rm", "-f", vps.container], node=vps.node, timeout=120
        )

    async def delete(self, vps: VPS) -> None:
        await asyncio.to_thread(self._delete_sync, vps)

    def _delete_sync(self, vps: VPS) -> None:
        self._docker(["rm", "-f", vps.container], node=vps.node, timeout=120)
        if vps.volume:
            self._docker(["volume", "rm", "-f", vps.volume], node=vps.node, timeout=120)

    # ------------------------------------------------------------------ read
    async def probe(self, vps: VPS) -> VMState:
        return await asyncio.to_thread(self._probe_sync, vps)

    def _probe_sync(self, vps: VPS) -> VMState:
        container = vps.container or vps.name
        proc = self._docker(
            ["inspect", "--format", "{{json .State}}", container], node=vps.node, timeout=30
        )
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
            proc = self._docker(
                ["logs", "--tail", str(tail), vps.container], node=vps.node, timeout=60
            )
            return ((proc.stdout or "") + (proc.stderr or "")).strip()

        return await asyncio.to_thread(_run)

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

    def pick_pair(self, used: set[int] | None = None) -> tuple[int, int]:
        """Two free host ports: the guest may listen on 2222 or on 22."""
        used = set(used or set())
        first = self.pick_port(used)
        used.add(first)
        try:
            second = self.pick_port(used)
        except VPSRuntimeError:
            second = 0
        return first, second

    def _resolve_ports(self, vps: VPS) -> list[int]:
        """Host ports to try: the discovered one first, then the room-mate."""
        ports = [vps.ssh_port]
        if vps.alt_port and vps.alt_port != vps.ssh_port:
            ports.append(vps.alt_port)
        return [port for port in ports if port]

    def connect_host(self, vps: VPS) -> str:
        return self.settings.node(vps.node).host_for_guests

    async def ssh_ready(self, vps: VPS, *, timeout: float = 3.0) -> bool:
        return await asyncio.to_thread(self._ssh_ready_sync, vps, timeout)

    def _ssh_ready_sync(self, vps: VPS, timeout: float = 3.0) -> bool:
        host = self.connect_host(vps)
        for port in self._resolve_ports(vps):
            try:
                with socket.create_connection((host, port), timeout=timeout):
                    if port != vps.ssh_port:
                        # Remember the port that actually answers.
                        log.info("%s answers SSH on %s instead of %s", vps.name, port, vps.ssh_port)
                        vps.ssh_port = port
                    return True
            except OSError:
                continue
        return False

    async def discover_port(self, vps: VPS) -> int:
        """Which published port is alive right now (0 when none is)."""
        return await asyncio.to_thread(self._discover_port_sync, vps)

    def _discover_port_sync(self, vps: VPS) -> int:
        return vps.ssh_port if self._ssh_ready_sync(vps) else 0

    # ------------------------------------------------------------- guest SSH
    def _guest_client(self, vps: VPS, *, timeout: float = 25.0):
        try:
            import paramiko
        except ImportError as exc:  # pragma: no cover - dependency guard
            raise VPSRuntimeError(
                "The `paramiko` package is missing. Run `./scripts/update.sh` to fix that."
            ) from exc

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        host = self.connect_host(vps)
        last: Exception | None = None
        for port in self._resolve_ports(vps):
            try:
                client.connect(
                    hostname=host,
                    port=port,
                    username="root",
                    password=vps.root_pass,
                    timeout=timeout,
                    banner_timeout=max(timeout, 40.0),
                    auth_timeout=max(timeout, 40.0),
                    allow_agent=False,
                    look_for_keys=False,
                )
            except paramiko.AuthenticationException as exc:
                client.close()
                raise VPSRuntimeError(
                    "The guest refused the stored root password. Rebuild the machine "
                    "(`>reinstall @user`) to get a fresh one."
                ) from exc
            except Exception as exc:  # noqa: BLE001 - paramiko raises many socket types
                last = exc
                continue
            if port != vps.ssh_port:
                vps.ssh_port = port
            return client
        client.close()
        raise VPSRuntimeError(
            f"Could not reach the guest over SSH ({last}). It may still be booting - "
            "try again in a minute."
        )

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

    def open_shell(
        self,
        vps: VPS,
        *,
        term: str = "xterm-256color",
        cols: int = 120,
        rows: int = 32,
    ):
        """Open an interactive shell *inside* the guest for the web console.

        Returns ``(client, channel)``; the caller owns both and must close the
        client when the terminal goes away.
        """
        client = self._guest_client(vps)
        try:
            channel = client.invoke_shell(term=term, width=cols, height=rows)
        except Exception as exc:  # noqa: BLE001 - paramiko raises many types
            client.close()
            raise VPSRuntimeError(f"Could not open a shell in the guest: {exc}") from exc
        channel.settimeout(0.0)
        return client, channel

    async def open_shell_async(self, vps: VPS, *, cols: int = 120, rows: int = 32):
        return await asyncio.to_thread(self.open_shell, vps, cols=cols, rows=rows)

    def _marks(self, text: str) -> dict[str, str]:
        return {key: value.strip() for key, value in MARK_RE.findall(text)}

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

    # ------------------------------------------------------------ guest facts
    async def guest_os(self, vps: VPS) -> str:
        try:
            output = await self.exec_guest(
                vps, "sed -n 's/^PRETTY_NAME=\"\\(.*\\)\"/\\1/p' /etc/os-release | head -n 1",
                timeout=45,
            )
        except VPSRuntimeError:
            return ""
        return output.strip().splitlines()[0][:80] if output.strip() else ""

    async def guest_stats(self, vps: VPS) -> dict[str, float | str]:
        """CPU, RAM, swap, disk, load and uptime, read from inside the guest."""
        try:
            output = await self.exec_guest(vps, GUEST_STATS, timeout=90)
        except VPSRuntimeError as exc:
            raise VPSRuntimeError(str(exc)) from exc
        marks = self._marks(output)
        if "CPU" not in marks:
            raise VPSRuntimeError("The guest did not report any statistics.")

        def num(key: str, default: float = 0.0) -> float:
            try:
                return float(marks.get(key, default))
            except ValueError:
                return default

        mem_total = num("MEM_TOTAL_KB") / 1024
        mem_avail = num("MEM_AVAIL_KB") / 1024
        return {
            "cpu": num("CPU"),
            "cores": int(num("CORES", vps.cores)),
            "ram_total": mem_total or float(vps.ram),
            "ram_used": max(mem_total - mem_avail, 0.0),
            "swap_total": num("SWAP_TOTAL_KB") / 1024,
            "swap_used": max(num("SWAP_TOTAL_KB") - num("SWAP_FREE_KB"), 0.0) / 1024,
            "disk_total": num("DISK_TOTAL_KB") / 1024 / 1024,
            "disk_used": num("DISK_USED_KB") / 1024 / 1024,
            "uptime": num("UPTIME"),
            "load": marks.get("LOAD", ""),
            "kernel": marks.get("KERNEL", ""),
            "os": marks.get("OS", ""),
            "procs": int(num("PROCS")),
        }

    async def install_banner(self, vps: VPS) -> bool:
        """Install the premium ASCII banner in the guest (idempotent)."""
        title = vps.hostname or vps.name.lower()
        try:
            output = await self.exec_guest(vps, banner_install(title), timeout=120)
        except VPSRuntimeError:
            return False
        return "MIRACLE_BANNER=ok" in output

    # ------------------------------------------------------------------ sshx
    async def install_sshx(self, vps: VPS) -> bool:
        ok, _ = await self.ensure_sshx(vps)
        return ok

    async def ensure_sshx(self, vps: VPS) -> tuple[bool, str]:
        """Install sshx inside the guest and report what happened.

        Returns ``(installed, detail)``.  ``detail`` is the binary path on
        success, and the tail of the installer log on failure - so the owner
        gets a real reason instead of "sshx is missing".
        """
        return await asyncio.to_thread(self._install_sshx_sync, vps)

    def _install_sshx_sync(self, vps: VPS) -> tuple[bool, str]:
        try:
            output = self._exec_guest(vps, SSHX_INSTALL, timeout=600)
        except VPSRuntimeError as exc:
            return False, str(exc)
        marks = self._marks(output)
        status = marks.get("SSHX", "")
        if status in {"installed", "already-installed"}:
            return True, marks.get("SSHX_BIN", "sshx")
        detail = output
        if "MIRACLE_SSHX_LOG_START" in output:
            detail = output.split("MIRACLE_SSHX_LOG_START", 1)[1]
            detail = detail.split("MIRACLE_SSHX_LOG_END", 1)[0]
        lines = [line for line in detail.strip().splitlines() if line.strip()]
        return False, "\n".join(lines[-12:]) or "the installer printed nothing"

    async def start_session(
        self, vps: VPS, *, opened_by: int = 0, timeout: float = 300.0
    ) -> tuple[str, str, int]:
        """Start a NEW sshx session and return (session id, url, pid).

        Existing sessions keep running: the guest is never `pkill`ed, so a
        machine can hold as many terminals as you open.
        """
        return await asyncio.to_thread(self._session_sync, vps, opened_by, timeout)

    def _session_sync(
        self, vps: VPS, opened_by: int, timeout: float
    ) -> tuple[str, str, int]:
        state = self._probe_sync(vps)
        if state.status == "paused":
            raise VPSRuntimeError(
                "This VPS is suspended. Press RESUME first, then open a terminal."
            )
        if state.status != "running":
            raise VPSRuntimeError(
                "The machine is not running, so there is nothing to open a terminal on. "
                "Press RESUME first."
            )

        session_id = random_session_id()
        script = SSHX_START.replace("__SID__", session_id)
        text = self._exec_guest(vps, script, timeout=timeout)
        marks = self._marks(text)
        if marks.get("SSHX_ERROR") == "not-installed":
            # The boot-time install did not finish (no network yet, or the
            # image had no curl).  Do it now, once, and retry the session -
            # that is what makes the first terminal work even after a bad boot.
            log.info("sshx missing on %s - installing on demand", vps.name)
            ok, detail = self._install_sshx_sync(vps)
            if not ok:
                raise VPSRuntimeError(
                    "sshx could not be installed inside this machine.\n"
                    f"```{(detail or 'no output')[:700]}```\n"
                    "Run `>repair` to try again, or check that the machine can reach "
                    "sshx.io and github.com."
                )
            text = self._exec_guest(vps, script, timeout=timeout)
            marks = self._marks(text)
        match = SSHX_URL_RE.search(text)
        if not match:
            # The session may simply be slower than the wait loop.  Read its
            # own log once more (a few seconds later) before failing - this is
            # what makes the 2nd, 3rd ... terminal reliable.
            session_log = marks.get("LOG", f"/tmp/miracle-sshx-{session_id}.log")
            try:
                late = self._exec_guest(
                    vps,
                    f"sleep 5; cat '{session_log}' 2>/dev/null | tail -n 40",
                    timeout=60,
                )
            except VPSRuntimeError:
                late = ""
            match = SSHX_URL_RE.search(late)
            if match:
                text = late
        if not match:
            detail = marks.get("SSHX_ERROR") or text
            raise VPSRuntimeError(
                "sshx did not publish a link.\n"
                f"```{(detail.strip() or 'no output from the guest')[:700]}```\n"
                "Check that the machine can reach sshx.io."
            )
        pid = int(marks.get("PID", 0) or 0)
        log.info("sshx session %s open on %s (pid %s)", session_id, vps.name, pid)
        return session_id, match.group(0), pid

    async def session_alive(self, vps: VPS, pid: int) -> bool:
        if not pid:
            return False

        def _run() -> bool:
            # `-PID` checks the whole process group: sessions are started with
            # setsid, so both the leader and any child count as alive.
            try:
                text = self._exec_guest(
                    vps,
                    f"(kill -0 -{int(pid)} 2>/dev/null || kill -0 {int(pid)} 2>/dev/null) "
                    "&& echo MIRACLE_ALIVE=1 || echo MIRACLE_ALIVE=0",
                    timeout=45,
                )
            except VPSRuntimeError:
                return False
            return "MIRACLE_ALIVE=1" in text

        return await asyncio.to_thread(_run)

    async def stop_session(self, vps: VPS, pid: int) -> bool:
        if not pid:
            return False

        def _run() -> bool:
            # Only this session's process group is signalled - the other
            # terminals on the machine keep running.
            try:
                text = self._exec_guest(
                    vps,
                    f"kill -TERM -{int(pid)} 2>/dev/null || kill -TERM {int(pid)} 2>/dev/null; "
                    "sleep 1; "
                    f"(kill -0 -{int(pid)} 2>/dev/null || kill -0 {int(pid)} 2>/dev/null) "
                    f"&& (kill -9 -{int(pid)} 2>/dev/null || kill -9 {int(pid)} 2>/dev/null); "
                    "echo MIRACLE_KILLED=1",
                    timeout=60,
                )
            except VPSRuntimeError:
                return False
            return "MIRACLE_KILLED=1" in text

        return await asyncio.to_thread(_run)

    async def stop_all_sessions(self, vps: VPS, pids: list[int]) -> None:
        for pid in pids:
            await self.stop_session(vps, pid)


__all__ = [
    "DockerManager",
    "GUEST_SSH_PORTS",
    "VMState",
    "VPSRuntimeError",
    "banner_install",
    "random_password",
    "random_session_id",
    "random_vm_name",
]
