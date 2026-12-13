"""Small helpers shared across the bot."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

_NAME_RE = re.compile(r"[^a-z0-9]+")

TRUE_VALUES = {"y", "yes", "true", "1", "on", "enabled", "enable"}
FALSE_VALUES = {"n", "no", "false", "0", "off", "disabled", "disable"}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_bool(value: str) -> bool:
    text = value.strip().lower()
    if text in TRUE_VALUES:
        return True
    if text in FALSE_VALUES:
        return False
    raise ValueError(value)


def slugify(text: str, limit: int = 12) -> str:
    slug = _NAME_RE.sub("-", text.lower()).strip("-")
    return (slug[:limit].strip("-") or "vps")


def human_delta(delta: timedelta) -> str:
    seconds = int(max(delta.total_seconds(), 0))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if not parts:
        parts.append(f"{seconds}s")
    return " ".join(parts[:2])


def human_bytes(num: float) -> str:
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    amount = float(num)
    for unit in units:
        if abs(amount) < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(amount)} B"
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{amount:.1f} TiB"


_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]*)\s*$")


def _parse_size(text: str, what: str) -> tuple[float, str]:
    match = _SIZE_RE.match(text or "")
    if not match:
        raise ValueError(f"{what} must be a number, for example `4G` or `40G`.")
    return float(match.group(1)), match.group(2).lower()


def parse_ram_mb(text: str) -> int:
    """`4G`, `4 GB`, `4096M` or a bare `4` (GB) -> megabytes."""
    value, unit = _parse_size(text, "RAM")
    if unit in {"g", "gb", "gib"}:
        mb = value * 1024
    elif unit in {"m", "mb", "mib"}:
        mb = value
    elif unit == "":
        # A bare 4 means 4 GB; a bare 4096 means 4096 MB.
        mb = value * 1024 if value < 128 else value
    else:
        raise ValueError("RAM must use `G` (gigabytes) or `M` (megabytes), for example `4G`.")
    result = int(round(mb))
    if result <= 0:
        raise ValueError("RAM must be greater than zero.")
    return result


def parse_disk_gb(text: str) -> int:
    """`40G`, `40` (GB) or `1T` -> gigabytes."""
    value, unit = _parse_size(text, "Disk")
    if unit in {"g", "gb", "gib", ""}:
        gb = value
    elif unit in {"t", "tb", "tib"}:
        gb = value * 1024
    elif unit in {"m", "mb", "mib"}:
        gb = max(value / 1024, 1)
    else:
        raise ValueError("Disk must use `G` (gigabytes) or `T` (terabytes), for example `40G`.")
    result = int(round(gb))
    if result <= 0:
        raise ValueError("Disk must be greater than zero.")
    return result


def parse_cores(text: str) -> int:
    """`2`, `2c`, `2 cores` -> 2."""
    cleaned = re.sub(r"(?i)\s*(v?cpu(s)?|cores?|c)\s*", "", (text or "").strip())
    try:
        value = int(float(cleaned))
    except ValueError as exc:
        raise ValueError("Cores must be a whole number, for example `2`.") from exc
    if value <= 0:
        raise ValueError("Cores must be greater than zero.")
    return value


def truncate(text: str, limit: int = 1000) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"
