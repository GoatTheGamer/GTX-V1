"""Small helpers for the node: processes, free ports, random IPv4, sshx."""
import asyncio
import ipaddress
import random
import secrets
import shutil
import socket
import subprocess

import aiohttp

import config

ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"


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


def random_ipv4(db):
    """One random, unused IPv4 address from the VPS network."""
    used = db.used_ips()
    network = config.NETWORK
    low = max(2, config.IP_RANGE_LOW)
    high = min(network.num_addresses - 2, config.IP_RANGE_HIGH)
    choices = [host for host in range(low, high + 1)
               if str(network.network_address + host) not in used]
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


def sshx_script():
    """Shell script that installs sshx and prints the sshx.io link."""
    wait = str(max(5, int(config.SSHX_WAIT_SECONDS)))
    url = config.SSHX_INSTALL_URL
    return (
        'export PATH="$PATH:/usr/local/bin:/usr/bin:/bin:'
        '$HOME/.local/bin:$HOME/bin"; '
        'pkill -f "[s]shx" >/dev/null 2>&1 || true; '
        'if ! command -v sshx >/dev/null 2>&1; then '
        '(curl -fsSL ' + url + ' || wget -qO- ' + url + ') | sh >/dev/null 2>&1 '
        '|| true; fi; '
        'BIN="$(command -v sshx 2>/dev/null || true)"; '
        '[ -n "$BIN" ] || BIN="$HOME/.local/bin/sshx"; '
        '[ -x "$BIN" ] || { echo SSHX_MISSING; exit 0; }; '
        'rm -f /tmp/sshx.log; '
        '(nohup "$BIN" -q >/tmp/sshx.log 2>&1 &) ; '
        'i=0; while [ "$i" -lt ' + wait + ' ]; do '
        'LINK=$(grep -Eo "https://sshx\\.io/s/[A-Za-z0-9#,_-]+" /tmp/sshx.log '
        '2>/dev/null | head -n1); '
        '[ -n "$LINK" ] && { echo "$LINK"; exit 0; }; '
        'sleep 1; i=$((i+1)); done; '
        'echo SSHX_NO_LINK; tail -n 5 /tmp/sshx.log 2>/dev/null'
    )


def parse_sshx(output):
    """Read the sshx.io link out of the script output."""
    for line in (output or "").splitlines():
        line = line.strip()
        if line.startswith("https://sshx.io/s/"):
            return line
    return ""
