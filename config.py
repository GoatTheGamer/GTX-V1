"""NovaVPS configuration.

Values come from the environment, or from the .env file next to this file.
auto.sh writes the .env file for you.
"""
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


def _color(name, default="0x5865F2"):
    raw = _str(name, default)
    try:
        return int(raw.replace("#", "").replace("0x", ""), 16)
    except ValueError:
        return int(default, 16)


TOKEN = _str("TOKEN") or _str("DISCORD_TOKEN")
OWNER_ID = _int("OWNER_ID", 0)

BOT_NAME = _str("BOT_NAME", "NovaVPS")
PREFIX = _str("PREFIX", "<") or "<"
EMBED_COLOR = _color("EMBED_COLOR", "0x5865F2")
FOOTER_TEXT = _str("FOOTER_TEXT", "NovaVPS | Premium VPS Hosting")
SUPPORT_URL = _str("SUPPORT_URL", "")
LOG_CHANNEL_ID = _int("LOG_CHANNEL_ID", 0)
INVITE_PERMISSIONS = _int("INVITE_PERMISSIONS", 8)

# Storage
DB_PATH = Path(_str("DB_PATH", str(BASE_DIR / "data" / "novavps.db")))

# Node / network
PUBLIC_IP = _str("PUBLIC_IP", "")
SSH_CONTAINER_PORT = _int("SSH_CONTAINER_PORT", 2222)
PORT_RANGE_LOW = _int("PORT_RANGE_LOW", 21000)
PORT_RANGE_HIGH = _int("PORT_RANGE_HIGH", 29999)

# Default plan
DEFAULT_RAM = _int("DEFAULT_RAM", 1024)          # megabytes
DEFAULT_CORES = _int("DEFAULT_CORES", 1)         # cpus
DEFAULT_DISK = _int("DEFAULT_DISK", 10)          # gigabytes
DEFAULT_USER = _str("DEFAULT_USER", "root")
DOCKER_IMAGE = _str("DOCKER_IMAGE", "lscr.io/linuxserver/openssh-server:latest")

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
