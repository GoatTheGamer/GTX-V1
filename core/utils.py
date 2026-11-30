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


def truncate(text: str, limit: int = 1000) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"
