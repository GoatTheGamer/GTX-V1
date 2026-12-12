"""Small helpers for the node: processes, ports, random IPv4 and sshx.

Every VPS gets one random IPv4 address in the form 78.23.0.<random> when
NET_SUBNET is 78.23.0.0/24 (the default). Only the last part changes.
"""
import asyncio
import ipaddress
import os
import random
import secrets
import shlex
import shutil
import socket
import subprocess
import time

import aiohttp

import config

ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"

# Addresses that are always kept free (gateway, QEMU/Docker host, DNS).
RESERVED_HOSTS = {0, 1, 2, 3}


def pick(length):
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def have(command):
    return shutil.which(command) is not None


def port_busy(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.15)
    try:
        return sock.connect_ex(("127.0.0.1", port)) == 0
    finally:
        sock.close()


def free_port(db):
    used = db.used_ports()
    for _ in range(2000):
        port = random.randint(config.PORT_RANGE_LOW, config.PORT_RANGE_HIGH)
        if port in used or port_busy(port):
            continue
        return port
    raise RuntimeError("No free port left on this node.")


def ip_prefix():
    """First three parts of the pool, for example `78.23.0.`."""
    return config.NET_PREFIX + "."


def random_ipv4(db):
    """One random, unused IPv4 from NET_SUBNET: 78.23.0.<random>."""
    network = config.NETWORK

    if network.version != 4:
        raise RuntimeError("NET_SUBNET must be an IPv4 network.")

    used = set(db.used_ips())
    reserved = set(RESERVED_HOSTS)
    reserved.add(config.NET_GATEWAY)
    highest = min(network.num_addresses - 2, config.IP_RANGE_HIGH)
    lowest = max(1, config.IP_RANGE_LOW)
    choices = [
        host for host in range(lowest, highest + 1)
        if host not in reserved
        and str(network.network_address + host) not in used
    ]
    if not choices:
        raise RuntimeError("The VPS network {0} is full.".format(network))
    host = random.choice(choices)
    return str(network.network_address + host)


def ip_in_network(text):
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    return address in config.NETWORK


async def run(*args, timeout=300):
    """Run one command and return (code, stdout, stderr)."""
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise RuntimeError("`{0}` did not answer in time.".format(args[0]))
    return (proc.returncode,
            out.decode("utf-8", "replace").strip(),
            err.decode("utf-8", "replace").strip())


async def run_shell(script, timeout=300):
    return await run("/bin/sh", "-c", script, timeout=timeout)


_host_ip = None


async def host_ip():
    """Public IPv4 of the node (for display only, not for login)."""
    global _host_ip
    if _host_ip:
        return _host_ip
    if config.PUBLIC_IP:
        _host_ip = config.PUBLIC_IP
        return _host_ip
    try:
        timeout = aiohttp.ClientTimeout(total=5)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get("https://api.ipify.org") as resp:
                text = (await resp.text()).strip()
        if text:
            _host_ip = text
            return text
    except Exception:
        pass
    try:
        out = subprocess.check_output(["hostname", "-I"], text=True)
        _host_ip = out.split()[0]
        return _host_ip
    except Exception:
        return "127.0.0.1"


# ---------------------------------------------------------------- sshx.io
def sshx_prelude():
    """Shell setup used inside the VPS before sshx runs."""
    return (
        'export PATH="$PATH:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:'
        '$HOME/.local/bin:$HOME/bin"; '
        'export HOME="${HOME:-/root}"; '
    )


def _install_snippet():
    """Download and install sshx when the command is missing."""
    url = shlex.quote(config.SSHX_INSTALL_URL)
    return (
        'if ! command -v sshx >/dev/null 2>&1; then '
        '{ if command -v curl >/dev/null 2>&1; then curl -fsSL ' + url +
        ' | sh; elif command -v wget >/dev/null 2>&1; then wget -qO- ' + url +
        ' | sh; fi; } >/dev/null 2>&1 || true; fi; '
    )


def sshx_install_script():
    """Install sshx inside the VPS. Prints the binary path or SSHX_MISSING."""
    return (
        sshx_prelude() + _install_snippet() +
        'command -v sshx 2>/dev/null || echo SSHX_MISSING'
    )


def sshx_start_script():
    """Install sshx when needed, then start a detached session.

    The session is detached with setsid, so it keeps running after the
    Docker exec or SSH connection that started it ends. The link is written
    to /tmp/sshx.log.
    """
    return (
        sshx_prelude() + _install_snippet() +
        'BIN="$(command -v sshx 2>/dev/null || true)"; '
        '[ -n "$BIN" ] || BIN="$HOME/.local/bin/sshx"; '
        '[ -x "$BIN" ] || { echo SSHX_MISSING; exit 1; }; '
        'if command -v pkill >/dev/null 2>&1; then '
        'pkill -f "[s]shx" >/dev/null 2>&1 || true; sleep 1; fi; '
        'rm -f /tmp/sshx.log; '
        'cd "$HOME" 2>/dev/null || cd /; '
        'if command -v setsid >/dev/null 2>&1; then '
        'setsid "$BIN" -q >/tmp/sshx.log 2>&1 </dev/null & '
        'else nohup "$BIN" -q >/tmp/sshx.log 2>&1 </dev/null & fi; '
        'sleep 1; echo SSHX_STARTED'
    )


def sshx_log_script():
    """Print the sshx log, which holds the sshx.io link."""
    return 'cat /tmp/sshx.log 2>/dev/null || true'


def parse_sshx(output):
    """Read the sshx.io link out of the script output."""
    for line in (output or "").splitlines():
        line = line.strip()
        for token in line.replace("(", " ").replace(")", " ").split():
            if token.startswith("https://sshx.io/s/"):
                return token.rstrip(".,;")
    return ""


async def collect_sshx(read_log, wait=None, interval=1.5):
    """Poll the sshx log until a link shows up, or the wait ends."""
    wait = max(5, int(wait or config.SSHX_WAIT_SECONDS))
    deadline = time.monotonic() + wait
    last = ""
    while True:
        try:
            last = await read_log() or ""
        except Exception:
            last = ""
        link = parse_sshx(last)
        if link:
            return link, last
        if time.monotonic() >= deadline:
            return "", last
        await asyncio.sleep(interval)


async def link_alive(link):
    """True when sshx.io answers for this link. False when unsure."""
    if not config.SSHX_VERIFY_LINK:
        return True
    url = (link or "").split("#")[0]
    if not url.startswith("https://sshx.io/"):
        return False
    timeout = aiohttp.ClientTimeout(total=8)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, allow_redirects=True) as resp:
                return resp.status < 400
    except Exception:
        return False


def sshx_failure_hint(log_text):
    """Turn the sshx log into a short, useful error."""
    text = (log_text or "").strip()
    if "SSHX_MISSING" in text:
        return ("The VPS could not download sshx. The machine needs internet "
                "access and `curl` or `wget`.")
    if not text:
        return "sshx started but wrote nothing. Try `<sshx` again in a moment."
    return text[-400:]
