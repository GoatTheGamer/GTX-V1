"""Embeds, permission checks and text helpers shared by all cogs."""
import math
from datetime import datetime, timezone

import discord
from discord.ext import commands

import config

# Standard Discord emojis only. Custom emojis need an upload, so they would
# break on other servers.
EMOJI = {
    "check": "\u2705",
    "cross": "\u274c",
    "warn": "\u26a0\ufe0f",
    "info": "\u2139\ufe0f",
    "vps": "\U0001f5a5\ufe0f",
    "ram": "\U0001f9e0",
    "cpu": "\u2699\ufe0f",
    "disk": "\U0001f4be",
    "net": "\U0001f310",
    "user": "\U0001f464",
    "key": "\U0001f511",
    "rocket": "\U0001f680",
    "play": "\u25b6\ufe0f",
    "stop": "\u23f9\ufe0f",
    "restart": "\U0001f504",
    "trash": "\U0001f5d1\ufe0f",
    "crown": "\U0001f451",
    "shield": "\U0001f6e1\ufe0f",
    "ping": "\U0001f4e1",
    "stats": "\U0001f4ca",
    "clock": "\u23f0",
    "link": "\U0001f517",
    "sparkle": "\u2728",
    "lock": "\U0001f512",
    "unlock": "\U0001f513",
    "list": "\U0001f4cb",
    "plus": "\u2795",
    "minus": "\u2796",
    "mail": "\U0001f4e9",
    "settings": "\u2699\ufe0f",
    "star": "\u2b50",
    "zap": "\u26a1",
    "host": "\U0001f6f0\ufe0f",
    "os": "\U0001f427",
    "heart": "\U0001f493",
    "arrow": "\u27a1\ufe0f",
    "wave": "\U0001f44b",
    "terminal": "\U0001f4bb",
    "kvm": "\u26a1",
}

GREEN = 0x57F287
RED = 0xED4245
YELLOW = 0xFEE75C
BLUE = 0x5865F2
GREY = 0x2B2D31

STATUS_EMOJI = {
    "running": "\U0001f7e2",
    "stopped": "\U0001f534",
    "suspended": "\U0001f7e0",
    "expired": "\U0001f7e4",
    "creating": "\U0001f7e1",
    "missing": "\u26ab",
}

BACKEND_LABEL = {
    "qemu": "QEMU / KVM virtual machine",
    "docker": "Docker container",
}


# --------------------------------------------------------------- embeds
def card(title=None, description=None, color=None):
    embed = discord.Embed(
        title=title,
        description=description,
        color=config.EMBED_COLOR if color is None else color,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text=config.FOOTER_TEXT)
    return embed


def ok(description, title="Success"):
    return card("{0} {1}".format(EMOJI["check"], title), description, GREEN)


def fail(description, title="Error"):
    return card("{0} {1}".format(EMOJI["cross"], title), description, RED)


def warn(description, title="Warning"):
    return card("{0} {1}".format(EMOJI["warn"], title), description, YELLOW)


def note(description, title=None):
    return card(title, description, config.EMBED_COLOR)


# ---------------------------------------------------------------- format
def human_bytes(value):
    value = float(value or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return "{0:.1f} {1}".format(value, unit)
        value /= 1024.0
    return "{0:.1f} TB".format(value)


def human_seconds(seconds):
    seconds = int(max(0, seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    parts = []
    if days:
        parts.append("{0}d".format(days))
    if hours:
        parts.append("{0}h".format(hours))
    if minutes:
        parts.append("{0}m".format(minutes))
    if not parts:
        parts.append("{0}s".format(secs))
    return " ".join(parts[:3])


def bar(percent, length=10):
    percent = max(0.0, min(100.0, float(percent)))
    filled = int(round(length * percent / 100.0))
    return "{0}{1} {2:.0f}%".format("\u25b0" * filled,
                                    "\u25b1" * (length - filled), percent)


def days_left(expires_at):
    moment = datetime.fromisoformat(expires_at)
    now = datetime.now(timezone.utc)
    seconds = (moment - now).total_seconds()
    if seconds <= 0:
        return 0
    return int(math.ceil(seconds / 86400.0))


def vps_card(row, show_owner=True):
    """Premium embed with all details of one VPS."""
    status = row["status"]
    emoji = STATUS_EMOJI.get(status, "\u26aa")
    backend = BACKEND_LABEL.get(row.get("backend", ""), "Docker container")
    embed = card("{0} VPS {1}".format(EMOJI["vps"], row["label"]),
                 "`{0}` \u2022 {1} **{2}**".format(row["container"], emoji,
                                                   status.title()))
    if show_owner:
        embed.add_field(name="{0} Owner".format(EMOJI["user"]),
                        value="<@{0}>{1}".format(
                            row["owner_id"],
                            "" if not row["owner_name"] else
                            "\n`{0}`".format(row["owner_name"])),
                        inline=True)
    embed.add_field(name="{0} Status".format(EMOJI["heart"]),
                    value="`{0}`".format(status.title()), inline=True)
    embed.add_field(name="{0} Expires".format(EMOJI["clock"]),
                    value="`{0}d` left".format(days_left(row["expires_at"])),
                    inline=True)
    embed.add_field(
        name="{0} Resources".format(EMOJI["stats"]),
        value="**RAM** `{0} MB`\n**CPU** `{1} vCore`\n**Disk** `{2} GB`".format(
            row["ram"], row["cores"], row["disk"]),
        inline=True)
    embed.add_field(
        name="{0} IPv4 address".format(EMOJI["net"]),
        value="`{0}`".format(row.get("ip") or "not set"), inline=True)
    embed.add_field(name="{0} Machine".format(EMOJI["kvm"]),
                    value="`{0}`".format(backend), inline=True)
    embed.add_field(
        name="{0} Access".format(EMOJI["link"]),
        value=("Open the link from `{0}sshx` in your browser.\n"
               "No SSH command needed.").format(config.PREFIX),
        inline=False)
    embed.add_field(name="{0} Created".format(EMOJI["sparkle"]),
                    value="<t:{0}:R>".format(
                        int(datetime.fromisoformat(row["created_at"]).timestamp())),
                    inline=True)
    embed.add_field(name="{0} Renews".format(EMOJI["restart"]),
                    value="<t:{0}:R>".format(
                        int(datetime.fromisoformat(row["expires_at"]).timestamp())),
                    inline=True)
    return embed


def sshx_card(row, link):
    """Embed with the sshx.io link: the only way into the VPS."""
    embed = card("{0} SSHX Access \u2022 {1}".format(EMOJI["link"],
                                                     row["label"]),
                 "**Your terminal link is ready.**")
    embed.add_field(name="Link", value="[Open your VPS]({0})\n`{0}`".format(
        link), inline=False)
    embed.add_field(name="IPv4", value="`{0}`".format(
        row.get("ip") or "not set"), inline=True)
    embed.add_field(name="Machine",
                    value="`{0}`".format(
                        BACKEND_LABEL.get(row.get("backend", ""), "Docker")),
                    inline=True)
    embed.add_field(name="Expires",
                    value="`{0}d` left".format(days_left(row["expires_at"])),
                    inline=True)
    embed.add_field(
        name="Tip",
        value=("The link is private and encrypted. Keep it for yourself.\n"
               "Make a new link with `{0}sshx` at any time.").format(
                   config.PREFIX), inline=False)
    return embed


# ---------------------------------------------------------------- checks
class NotAdmin(commands.CheckFailure):
    pass


class NotOwner(commands.CheckFailure):
    pass


async def is_admin(bot, user_id):
    if user_id == config.OWNER_ID:
        return True
    return bot.db.is_admin(user_id)


def admin_only():
    async def predicate(ctx):
        if await is_admin(ctx.bot, ctx.author.id):
            return True
        raise NotAdmin("You need admin access for this command.")

    return commands.check(predicate)


def owner_only():
    async def predicate(ctx):
        if ctx.author.id == config.OWNER_ID:
            return True
        raise NotOwner("Only the bot owner can use this command.")

    return commands.check(predicate)
