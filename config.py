"""GoatTheBot v1 configuration.

Values come from the environment, or from the .env file next to this file.
auto.sh writes the .env file for you.
"""
import ipaddress
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# Load .env when python-dotenv is installed (auto.sh installs it).
try:
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
except Exception:  # pragma: no cover - .env is optional
    pass


def _str(name, default=""):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip()


def _int(name, default):
    raw = _str(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _bool(name, default=True):
    raw = _str(name).lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _color(name, default="0x5865F2"):
    raw = _str(name, default)
    try:
        return int(raw.replace("#", "").replace("0x", ""), 16)
    except ValueError:
        return int(default, 16)


VERSION = "1"
BOT_NAME = _str("BOT_NAME", "GoatTheBot")
TOKEN = _str("TOKEN") or _str("DISCORD_TOKEN")
OWNER_ID = _int("OWNER_ID", 0)

PREFIX = _str("PREFIX", "<") or "<"
EMBED_COLOR = _color("EMBED_COLOR", "0x5865F2")
FOOTER_TEXT = _str(
    "FOOTER_TEXT",
    "{0} v{1} | Premium VPS Hosting".format(BOT_NAME, VERSION),
)
SUPPORT_URL = _str("SUPPORT_URL", "")
LOG_CHANNEL_ID = _int("LOG_CHANNEL_ID", 0)
INVITE_PERMISSIONS = _int("INVITE_PERMISSIONS", 8)

# Storage
DB_PATH = Path(_str("DB_PATH", str(BASE_DIR / "data" / "goatthebot.db")))

# ---------------------------------------------------------------- backend
# docker: the main way: one container per VPS, with KVM inside
# qemu  : QEMU on the host, no Docker
# auto  : docker when Docker is ready, otherwise QEMU
VPS_BACKEND = (_str("VPS_BACKEND", "docker") or "docker").lower()

# ------------------------------------------------------------- networking
# Every VPS gets one random IPv4 address from this network.
# Default: 78.23.0.0/24, so the address looks like 78.23.0.<random>.
NET_SUBNET = _str("NET_SUBNET", "78.23.0.0/24")
# QEMU user networking hands out a block of 16 addresses from the first
# one, so keep the random host part at 239 or lower.
IP_RANGE_LOW = _int("IP_RANGE_LOW", 4)
IP_RANGE_HIGH = _int("IP_RANGE_HIGH", 239)

PUBLIC_IP = _str("PUBLIC_IP", "")
SSH_CONTAINER_PORT = _int("SSH_CONTAINER_PORT", 2222)
PORT_RANGE_LOW = _int("PORT_RANGE_LOW", 21000)
PORT_RANGE_HIGH = _int("PORT_RANGE_HIGH", 29999)

# Docker network used by the container backend
DOCKER_NETWORK = _str("DOCKER_NETWORK", "goatthebot-net")

# ---------------------------------------------------------------- sshx.io
# Access is only through sshx. The bot installs and starts sshx inside the
# VPS and gives the user the https://sshx.io/s/... link.
SSHX_INSTALL_URL = _str("SSHX_INSTALL_URL", "https://sshx.io/get")
SSHX_WAIT_SECONDS = _int("SSHX_WAIT_SECONDS", 60)
SSHX_VERIFY_LINK = _bool("SSHX_VERIFY_LINK", True)

# ------------------------------------------------------------- QEMU / KVM
QEMU_BINARY = _str("QEMU_BINARY", "qemu-system-x86_64")
QEMU_IMG = _str("QEMU_IMG", "qemu-img")
QEMU_DIR = Path(_str("QEMU_DIR", str(BASE_DIR / "data" / "qemu")))
QEMU_BASE_IMAGE = _str("QEMU_BASE_IMAGE", "base-cloud.qcow2")
QEMU_IMAGE_URL = _str(
    "QEMU_IMAGE_URL",
    "https://cloud.debian.org/images/cloud/bookworm/latest/"
    "debian-12-genericcloud-amd64.qcow2",
)
QEMU_KEY = Path(_str("QEMU_KEY", str(BASE_DIR / "data" / "keys" / "vm_ed25519")))
QEMU_CPU_MODE = _str("QEMU_CPU_MODE", "host")
QEMU_BOOT_TIMEOUT = _int("QEMU_BOOT_TIMEOUT", 180)

# Default plan
DEFAULT_RAM = _int("DEFAULT_RAM", 1024)          # megabytes
DEFAULT_CORES = _int("DEFAULT_CORES", 1)         # cpus
DEFAULT_DISK = _int("DEFAULT_DISK", 10)          # gigabytes
DEFAULT_USER = _str("DEFAULT_USER", "root")

# The VPS image. Each VPS is one container of this image, and the image
# boots a full Debian machine with KVM inside the container.
DOCKER_IMAGE = _str("DOCKER_IMAGE", "hopingboyz/debian13vm")
DOCKER_BRAND_NAME = _str("DOCKER_BRAND_NAME", "Debian")
DOCKER_BRAND_VERSION = _str("DOCKER_BRAND_VERSION", "13")
DOCKER_VNC_PORT = _int("DOCKER_VNC_PORT", 6080)      # inside the container
DOCKER_SSH_PORT = _int("DOCKER_SSH_PORT", 2222)      # inside the container
DOCKER_WEB_PORT = _int("DOCKER_WEB_PORT", 8006)      # inside the container
DOCKER_VOLUME_DIR = _str("DOCKER_VOLUME_DIR", "/vm")
# Only one bot process may use the database at a time.
SINGLE_INSTANCE = _bool("SINGLE_INSTANCE", True)

# Limits
MAX_VPS_PER_USER = _int("MAX_VPS_PER_USER", 1)
MIN_RAM = _int("MIN_RAM", 256)
MAX_RAM = _int("MAX_RAM", 32768)
MIN_CORES = _int("MIN_CORES", 1)
MAX_CORES = _int("MAX_CORES", 16)
MIN_DISK = _int("MIN_DISK", 1)
MAX_DISK = _int("MAX_DISK", 200)

# Time
VPS_TTL_DAYS = _int("VPS_TTL_DAYS", 30)
RENEW_DAYS = _int("RENEW_DAYS", 30)


def _network():
    try:
        return ipaddress.ip_network(NET_SUBNET, strict=False)
    except ValueError:
        return ipaddress.ip_network("78.23.0.0/24")


NETWORK = _network()
NET_PREFIX = str(NETWORK.network_address).rsplit(".", 1)[0]
NET_GATEWAY = _str("NET_GATEWAY", str(NETWORK.network_address + 1))


def net_mask():
    return str(NETWORK.netmask)
