"""Every icon the bot shows, in one place, so nothing can break a message.

Only single-codepoint emoji with default emoji presentation are used here.  No
variation selectors (U+FE0F), no zero-width joiners, no skin-tone modifiers and
no custom `<:name:id>` syntax: those are exactly what makes a button, a select
option or an embed field fail to render (or fail to register at all) on some
Discord clients.

Use these names everywhere instead of pasting an emoji into the code, and call
`check()` once at startup: it logs anything that would not display.
"""

from __future__ import annotations

import logging

log = logging.getLogger("miracle.emoji")

# name -> (codepoint, meaning).  Keep this table short and boring on purpose.
_ICONS: dict[str, str] = {
    "ok": "\u2705",          # white heavy check mark
    "error": "\u274c",       # cross mark
    "warn": "\u2757",        # heavy exclamation (emoji presentation by default)
    "running": "\U0001f7e2",  # green circle
    "suspended": "\U0001f7e1",  # yellow circle
    "off": "\U0001f534",     # red circle
    "crashed": "\u26ab",     # black circle
    "unknown": "\u26aa",     # white circle
    "building": "\U0001f535",  # blue circle
    "node": "\U0001f310",    # globe with meridians
    "rocket": "\U0001f680",
    "chart": "\U0001f4ca",
    "laptop": "\U0001f4bb",
    "key": "\U0001f510",
    "refresh": "\U0001f504",
    "stop": "\u26d4",
    "bolt": "\u26a1",
    "crown": "\U0001f451",
    "disk": "\U0001f4be",
    "brain": "\U0001f9e0",
    "spark": "\u2728",
    "hourglass": "\u23f3",
    "package": "\U0001f4e6",
    "puzzle": "\U0001f9e9",
    "scroll": "\U0001f4dc",
    "tools": "\U0001f527",
    "star": "\u2b50",
    "lock": "\U0001f512",
    "unlock": "\U0001f513",
    "shield": "\U0001f512",   # lock (shield has no emoji presentation)
    "plus": "\u2795",
    "minus": "\u2796",
    "fire": "\U0001f525",
    "gear": "\U0001f527",     # wrench (gear is text presentation)
    "clock": "\U0001f550",
    "link": "\U0001f517",
    "dot": "\u2022",
    # premium set - all single codepoints with default emoji presentation
    "gem": "\U0001f48e",
    "trophy": "\U0001f3c6",
    "medal": "\U0001f3c5",
    "gift": "\U0001f381",
    "satellite": "\U0001f6f0",
    "bell": "\U0001f514",
    "bulb": "\U0001f4a1",
    "target": "\U0001f3af",
    "battery": "\U0001f50b",
    "signal": "\U0001f4f6",
    "handshake": "\U0001f91d",
    "wave": "\U0001f44b",
    "pushpin": "\U0001f4cc",
    "purple": "\U0001f49c",
}

# Characters that must never appear inside an icon.
_BANNED = "\ufe0f\ufe0e\u200d\u20e3"

# Codepoints Discord renders as a flat monochrome glyph (text presentation).
# They are legal, but they look broken next to the colour emoji, so `check()`
# reports them and the table above avoids them.
_TEXT_PRESENTATION = {
    0x2699,  # gear
    0x26A0,  # warning sign
    0x1F6E1,  # shield
    0x2702,  # scissors
    0x2764,  # heart
    0x2620,  # skull and crossbones
    0x2639,  # frowning face
    0x2665,  # black heart suit
}


def icon(name: str, default: str = "") -> str:
    """Return the safe emoji for `name`, or `default` when it is not known."""
    return _ICONS.get(name, default)


def check() -> list[str]:
    """Log and return every icon that could display badly."""
    problems: list[str] = []
    for name, value in _ICONS.items():
        if not value:
            problems.append(f"{name}: empty")
            continue
        if len(value) != 1:
            problems.append(f"{name}: {value!r} is {len(value)} codepoints (needs exactly one)")
            continue
        if value in _BANNED or any(char in value for char in _BANNED):
            problems.append(f"{name}: contains a variation selector or joiner")
        if 0xE000 <= ord(value) <= 0xF8FF:
            problems.append(f"{name}: private-use codepoint (custom emoji are not allowed)")
        if ord(value) in _TEXT_PRESENTATION:
            problems.append(
                f"{name}: text presentation (U+{ord(value):04X}) - it would show as a flat glyph"
            )
    for problem in problems:
        log.warning("Emoji problem - %s", problem)
    return problems


__all__ = ["icon", "check", "_ICONS"]
