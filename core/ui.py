"""Premium embeds, panels and animations for Miracle VM1.

Rules this file follows, because breaking them is what made the bot look broken:

* every icon comes from `core.emoji` - one codepoint, default presentation, no
  custom `:name:` syntax, no variation selectors;
* nothing shows the host's hardware, and there is no SSH access at all: the
  only way in is an sshx browser terminal started inside the guest.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Iterable, Optional

import discord

from core.distros import distro_label, get_distro
from core.emoji import icon
from core.store import VPS, Session
from core.utils import truncate, utcnow

if TYPE_CHECKING:  # pragma: no cover
    from bot import MiracleVM
    from core.config import Settings
    from core.docker_manager import VMState

# ---------------------------------------------------------------------------
# Brand
# ---------------------------------------------------------------------------
COLOR_BRAND = 0x8B5CF6
COLOR_OK = 0x22D3A6
COLOR_WARN = 0xF5A524
COLOR_ERROR = 0xF43F5E
COLOR_IDLE = 0x8A94A6
COLOR_ACCENT = 0x6366F1

RULE = "━" * 22
BAR_FULL = "▰"
BAR_EMPTY = "▱"
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
BRAND_ICON: Optional[str] = None
BOT_NAME = "MIRACLE VM1"
FOOTER_TEXT = "premium machines · Docker + KVM"
COLOR_CUSTOM = COLOR_BRAND


def configure(settings: "Settings") -> None:
    """Apply the branding from .env (BOT_NAME, FOOTER_TEXT, BRAND_COLOR)."""
    global BOT_NAME, FOOTER_TEXT, COLOR_CUSTOM
    BOT_NAME = getattr(settings, "bot_name", "") or BOT_NAME
    FOOTER_TEXT = getattr(settings, "footer_text", "") or ""
    COLOR_CUSTOM = getattr(settings, "brand_color", 0) or COLOR_CUSTOM


def accent() -> int:
    """The accent colour from .env."""
    return COLOR_CUSTOM


def set_brand_icon(url: Optional[str]) -> None:
    """Remember the bot avatar so every embed can carry it."""
    global BRAND_ICON
    BRAND_ICON = url or None


def _brand(embed: discord.Embed, *, thumbnail: bool = True) -> discord.Embed:
    embed.set_author(name=BOT_NAME, icon_url=BRAND_ICON)
    embed.set_footer(text=f"{BOT_NAME} · {FOOTER_TEXT}" if FOOTER_TEXT else BOT_NAME)
    embed.timestamp = utcnow()
    if thumbnail and BRAND_ICON:
        embed.set_thumbnail(url=BRAND_ICON)
    return embed


def ok_embed(title: str, description: str | None = None) -> discord.Embed:
    return _brand(discord.Embed(title=title, description=description, color=COLOR_OK), thumbnail=False)


def error_embed(title: str, description: str | None = None) -> discord.Embed:
    return _brand(discord.Embed(title=title, description=description, color=COLOR_ERROR), thumbnail=False)


def info_embed(title: str, description: str | None = None) -> discord.Embed:
    return _brand(discord.Embed(title=title, description=description, color=accent()), thumbnail=False)


def warn_embed(title: str, description: str | None = None) -> discord.Embed:
    return _brand(discord.Embed(title=title, description=description, color=COLOR_WARN), thumbnail=False)


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------
def _timestamp(value, style: str = "R") -> str:
    if value is None:
        return "unknown"
    return f"<t:{int(value.timestamp())}:{style}>"


def progress_bar(used: float, total: float, width: int = 10) -> str:
    if total <= 0:
        return BAR_EMPTY * width
    ratio = min(max(used / total, 0.0), 1.0)
    filled = round(ratio * width)
    return BAR_FULL * filled + BAR_EMPTY * (width - filled) + f" {ratio * 100:.0f}%"


def ram_text(mb: float) -> str:
    if mb >= 1024:
        return f"{mb / 1024:g} GB"
    return f"{mb:g} MB"


def disk_text(gb: float) -> str:
    if gb >= 1024:
        return f"{gb / 1024:.1f} TB"
    return f"{gb:.1f} GB"


def duration_text(seconds: float) -> str:
    seconds = int(max(seconds, 0))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def plan_line(vps: VPS) -> str:
    return f"{ram_text(vps.ram)} · {vps.cores} vCPU · {vps.disk} GB SSD"


def state_style(runstate: str) -> tuple[str, str, int, str]:
    if runstate == "running":
        return (
            icon("running"),
            "ONLINE",
            COLOR_OK,
            "Live and reachable. Open as many browser terminals as you like.",
        )
    if runstate == "shutdown":
        return (
            icon("off"),
            "POWERED OFF FROM INSIDE",
            COLOR_WARN,
            "The guest powered itself off. `restart` or the START button boots it again.",
        )
    if runstate == "crashed":
        return (
            icon("crashed"),
            "NEEDS ATTENTION",
            COLOR_ERROR,
            "The machine crashed or is restart-looping. RESTART is the safe next step.",
        )
    if runstate == "stopped":
        return (
            icon("unknown"),
            "OFFLINE",
            COLOR_IDLE,
            "No container is running for this machine. `restart` or the START button boots it.",
        )
    if runstate == "installing":
        return (
            icon("building"),
            "BUILDING",
            COLOR_BRAND,
            "The container is being created and the guest is booting for the first time.",
        )
    return (
        icon("unknown"),
        "UNKNOWN",
        COLOR_IDLE,
        "The engine has not answered yet. Press REFRESH.",
    )


def renewal_text(vps: VPS) -> str:
    expires = vps.expires_dt()
    if vps.renew:
        return f"{icon('ok')} auto-renew **on**"
    if expires is None:
        return f"{icon('suspended')} auto-renew **off**"
    suffix = "\nexpired" if vps.is_expired() else ""
    return f"{icon('suspended')} auto-renew **off**\nexpires {_timestamp(expires)}{suffix}"


# ---------------------------------------------------------------------------
# Embeds
# ---------------------------------------------------------------------------
def stats_block(stats: dict | None, vps: VPS) -> str:
    """CPU / RAM / disk / load, straight from inside the guest."""
    if not stats:
        return (
            f"`{BAR_EMPTY * 10}` no live data\n"
            "-# statistics need a running machine and a reachable sshd"
        )
    cpu = float(stats.get("cpu") or 0)
    ram_used = float(stats.get("ram_used") or 0)
    ram_total = float(stats.get("ram_total") or vps.ram)
    disk_used = float(stats.get("disk_used") or 0)
    disk_total = float(stats.get("disk_total") or vps.disk)
    lines = [
        f"**CPU**  `{progress_bar(cpu, 100)}` {cpu:.0f}% of {stats.get('cores', vps.cores)} vCPU",
        f"**RAM**  `{progress_bar(ram_used, ram_total)}` {ram_text(ram_used)} / {ram_text(ram_total)}",
        f"**Disk** `{progress_bar(disk_used, disk_total)}` {disk_text(disk_used)} / {disk_text(disk_total)}",
    ]
    extras: list[str] = []
    if stats.get("load"):
        extras.append(f"load `{stats['load']}`")
    if stats.get("uptime"):
        extras.append(f"up **{duration_text(float(stats['uptime']))}**")
    if stats.get("procs"):
        extras.append(f"**{stats['procs']}** processes")
    if stats.get("swap_total"):
        extras.append(f"swap {ram_text(float(stats['swap_used']))}")
    if extras:
        lines.append(" · ".join(extras))
    if stats.get("kernel"):
        lines.append(f"-# kernel `{stats['kernel']}`")
    return "\n".join(lines)


def session_lines(vps: VPS, limit: int = 5) -> str:
    sessions = vps.live_sessions
    if not sessions:
        return (
            "No terminal is open.\n"
            "-# press **NEW TERMINAL** - the machine accepts as many as you open"
        )
    ordered = sorted(sessions, key=lambda item: item.started_at, reverse=True)
    lines = [
        f"{icon('laptop')} [session {session.id}]({session.url}) "
        f"· opened {_timestamp(session.started_dt())}"
        for session in ordered[:limit]
    ]
    if len(ordered) > limit:
        lines.append(f"-# and {len(ordered) - limit} more - `sessions` lists them all")
    lines.append(f"-# **{len(ordered)}** open at the same time, no limit")
    return "\n".join(lines)


def vps_manage_embed(
    vps: VPS,
    state: "VMState | None",
    settings: "Settings",
    stats: dict | None = None,
) -> discord.Embed:
    runstate = getattr(state, "runstate", "unknown")
    if vps.state == "installing":
        runstate = "installing"
    icon_text, word, color, blurb = state_style(runstate)
    distro = get_distro(vps.distro)
    node = settings.node(vps.node)

    embed = discord.Embed(title=f"{icon_text}  {word}", color=color)
    embed.description = (
        f"# `{vps.name}`\n"
        f"{distro.emoji} **{distro.label}** · {distro.release} · "
        f"{icon('node')} **{node.label}**\n"
        f"{RULE}\n"
        f"{blurb}"
    )

    embed.add_field(
        name=f"{icon('star')} Specification",
        value=f"**{ram_text(vps.ram)}** RAM\n**{vps.cores}** vCPU\n**{vps.disk}** GB SSD",
        inline=True,
    )
    embed.add_field(
        name=f"{icon('chart')} Live usage",
        value=stats_block(stats, vps),
        inline=False,
    )
    embed.add_field(
        name=f"{icon('laptop')} Access",
        value=(
            "**sshx browser terminal only**\n"
            f"prompt `{vps.prompt}`\n"
            f"-# no SSH, no VNC - nothing else answers"
        ),
        inline=True,
    )
    embed.add_field(
        name=f"{icon('shield')} Protection",
        value=(
            "exit detector **armed**\n"
            f"caught **{vps.exit_events}** exit(s)"
        ),
        inline=True,
    )

    embed.add_field(
        name=f"{icon('laptop')} Terminals",
        value=session_lines(vps),
        inline=False,
    )

    embed.add_field(name=f"{icon('clock')} Created", value=_timestamp(vps.created_dt()), inline=True)
    embed.add_field(name=f"{icon('refresh')} Renewal", value=renewal_text(vps), inline=True)
    embed.add_field(
        name=f"{icon('node')} Node",
        value=f"`{node.label}`\n-# {node.name}",
        inline=True,
    )
    return _brand(embed)


def terminal_embed(vps: VPS, url: str, session: Session | None = None) -> discord.Embed:
    session_id = session.id if session else "new"
    count = len(vps.live_sessions)
    embed = discord.Embed(
        title=f"{icon('laptop')}  Terminal {session_id} is live",
        description=(
            f"A new sshx session is running **inside** `{vps.name}`.\n"
            f"{RULE}\n"
            f"[Open terminal {session_id}]({url})\n"
            f"`{url}`\n"
            "-# anyone with this link can type in this machine - keep it private"
        ),
        color=COLOR_OK,
    )
    embed.add_field(name="Shell", value=f"`{vps.prompt}`", inline=True)
    embed.add_field(name="Sessions open", value=f"**{count}** (no limit)", inline=True)
    embed.add_field(
        name="Want another one?",
        value=f"Run `sshx` again - every call opens a **new** session and leaves the others alone.",
        inline=False,
    )
    return _brand(embed)


def sessions_embed(vps: VPS) -> discord.Embed:
    sessions = sorted(vps.live_sessions, key=lambda item: item.started_at, reverse=True)
    embed = discord.Embed(
        title=f"{icon('laptop')}  Terminals on {vps.name}",
        description=(
            f"**{len(sessions)}** session(s) open.\n{RULE}\n"
            + (
                "\n".join(
                    f"{icon('link')} `{s.id}` · [open]({s.url}) · "
                    f"{_timestamp(s.started_dt())}"
                    for s in sessions
                )
                or "Nothing is open yet. Press **NEW TERMINAL**."
            )
        ),
        color=accent(),
    )
    embed.set_footer(text="Unlimited sessions · close one with `endsession <id>`")
    return _brand(embed, thumbnail=False)


def stats_embed(vps: VPS, stats: dict | None, state: "VMState | None") -> discord.Embed:
    runstate = getattr(state, "runstate", "unknown")
    icon_text, _, color, _ = state_style(runstate)
    embed = discord.Embed(
        title=f"{icon_text}  Live statistics · {vps.name}",
        description=f"Read from **inside** the guest, never from the host.\n{RULE}",
        color=color,
    )
    embed.add_field(
        name=f"{icon('chart')} Usage",
        value=stats_block(stats, vps),
        inline=False,
    )
    if stats:
        embed.add_field(
            name=f"{icon('disk')} Disk",
            value=f"**{disk_text(float(stats.get('disk_used') or 0))}** used of "
            f"**{disk_text(float(stats.get('disk_total') or vps.disk))}**",
            inline=True,
        )
        embed.add_field(
            name=f"{icon('hourglass')} Uptime",
            value=duration_text(float(stats.get("uptime") or 0)),
            inline=True,
        )
        embed.add_field(
            name=f"{icon('brain')} Kernel",
            value=f"`{stats.get('kernel') or 'unknown'}`",
            inline=True,
        )
        if stats.get("os"):
            embed.add_field(name="OS", value=str(stats["os"]), inline=False)
    else:
        embed.add_field(
            name="No data",
            value="The machine is still booting or offline - press SSHX START, then STATS again.",
            inline=False,
        )
    return _brand(embed)


def vps_ready_embed(vps: VPS, settings: "Settings") -> discord.Embed:
    distro = get_distro(vps.distro)
    node = settings.node(vps.node)
    embed = discord.Embed(
        title=f"{icon('spark')}  Your machine is ready",
        description=(
            f"`{vps.name}` finished booting **{distro.label}**.\n"
            f"{RULE}\n"
            f"Your prompt is `{vps.prompt}`\n"
            "Access is an **sshx browser terminal**: press the button on the panel, or "
            "run `sshx` - every run opens a new session and keeps the old ones."
        ),
        color=COLOR_OK,
    )
    embed.add_field(name="Spec", value=plan_line(vps), inline=True)
    embed.add_field(name="OS", value=f"{distro.emoji} {distro.label}", inline=True)
    embed.add_field(name="Node", value=node.label, inline=True)
    embed.add_field(name="Renewal", value=renewal_text(vps), inline=True)
    embed.add_field(name="Image", value=f"`{vps.image or distro.image}`", inline=True)
    embed.add_field(
        name="Next",
        value="`manage` opens the panel · `sshx` opens a terminal · `stats` shows live usage",
        inline=False,
    )
    return _brand(embed)


def recovered_embed(vps: VPS, reason: str, fixed: bool) -> discord.Embed:
    """The exit detector caught a machine going down - say what it did."""
    title = (
        f"{icon('refresh')}  Machine went down - restarted"
        if fixed
        else f"{icon('warn')}  Machine went down"
    )
    embed = discord.Embed(
        title=title,
        description=(
            f"`{vps.name}` stopped or crashed.\n"
            f"{RULE}\n"
            f"**Reason:** {reason}\n"
            + (
                "It is booting again on the same disk - your files are kept."
                if fixed
                else "Staff need to start it with `start`."
            )
        ),
        color=COLOR_OK if fixed else COLOR_WARN,
    )
    embed.add_field(
        name="Terminals",
        value=(
            "Old sshx sessions ended. Run `sshx` to open a new one."
            if fixed
            else "All terminals are closed while it is offline."
        ),
        inline=False,
    )
    return _brand(embed)


def deploy_embed(
    vps: VPS,
    *,
    step: str,
    percent: int,
    frame: int = 0,
    node_label: str = "Main",
    distro_key: str | None = None,
    action: str = "Deploying",
) -> discord.Embed:
    """The animated progress panel.  Editing this every second is the show.

    The same panel drives every long action: deploying, resizing with `spec`,
    reinstalling, repairing.
    """
    distro = get_distro(distro_key or vps.distro)
    spinner = SPINNER[frame % len(SPINNER)]
    total = max(0, min(100, percent))
    filled = round(total / 100 * 14)
    bar = f"{BAR_FULL * filled}{BAR_EMPTY * (14 - filled)}"
    embed = discord.Embed(
        title=f"{spinner}  {action} `{vps.name}`",
        description=(
            f"{distro.emoji} **{distro.label}** · {icon('node')} {node_label}\n"
            f"{RULE}\n"
            f"`{bar}` **{total}%**\n"
            f"{spinner} {step}"
        ),
        color=accent(),
    )
    checks = [
        ("image ready", 15),
        ("container running", 35),
        ("guest booted", 55),
        ("ssh reachable", 80),
        ("sshx installed", 95),
    ]
    embed.add_field(
        name="Pipeline",
        value="\n".join(
            f"{icon('ok') if total >= mark else (spinner if total >= mark - 12 else icon('unknown'))} "
            f"{label}"
            for label, mark in checks
        ),
        inline=True,
    )
    embed.add_field(
        name="Specification",
        value=f"**{ram_text(vps.ram)}** RAM\n**{vps.cores}** vCPU\n**{vps.disk}** GB SSD",
        inline=True,
    )
    embed.set_footer(text=f"{BOT_NAME} · your terminal links arrive by DM")
    embed.set_author(name=BOT_NAME, icon_url=BRAND_ICON)
    embed.timestamp = utcnow()
    return embed


def create_prompt_embed(
    member: discord.Member,
    *,
    settings: "Settings",
    distro: str,
    node: str,
    ram: int | None = None,
    cores: int | None = None,
    disk: int | None = None,
) -> discord.Embed:
    """The `>create @user` summary: pick the OS and the node, then deploy."""
    chosen = get_distro(distro)
    target = settings.node(node)
    ram = ram or settings.vps_ram
    cores = cores or settings.vps_cores
    disk = disk or settings.vps_disk
    embed = discord.Embed(
        title=f"{icon('rocket')}  New virtual machine",
        description=(
            f"Deploying for {member.mention}\n"
            f"{RULE}\n"
            f"**1** pick the OS · **2** pick the node · **3** Deploy\n"
            f"-# QEMU/KVM · real kernel · own disk · sshx browser access"
        ),
        color=accent(),
    )
    embed.add_field(
        name=f"{icon('star')} Specification",
        value=f"**{ram_text(ram)}** RAM\n**{cores}** vCPU\n**{disk}** GB SSD",
        inline=True,
    )
    embed.add_field(
        name=f"{icon('package')} Selected OS",
        value=f"{chosen.emoji} **{chosen.label}**\n{chosen.release}",
        inline=True,
    )
    embed.add_field(
        name=f"{icon('node')} Node",
        value=f"**{target.label}**\n-# {target.docker_host or 'local Docker'}",
        inline=True,
    )
    embed.add_field(
        name=f"{icon('shield')} Protection",
        value="exit detector **on**\nauto-recover **on**\nno SSH, no VNC",
        inline=True,
    )
    embed.add_field(
        name=f"{icon('laptop')} Access",
        value="unlimited sshx\nbrowser terminals",
        inline=True,
    )
    embed.add_field(
        name=f"{icon('refresh')} Renewal",
        value=f"auto-renew **on**\n{settings.vps_ttl_days} day cycles",
        inline=True,
    )
    embed.set_footer(text="Name and root password are generated randomly")
    return _brand(embed)


def delete_summary(vps_list: Iterable[VPS]) -> str:
    items = list(vps_list)
    if not items:
        return "Nothing to delete."
    lines = [
        f"- `{vps.name}` - <@{vps.owner_id}> ({plan_line(vps)}) · {distro_label(vps.distro)}"
        for vps in items
    ]
    return truncate("\n".join(lines), 1800)


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------
def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9-]", "-", name.lower())


class ManageView(discord.ui.View):
    """The control panel: sshx start, stop and restart - nothing else.

    Five fixed buttons with fixed custom ids, so the panel keeps working after
    a restart.  `apply_state` decides what is clickable: a machine that is not
    running cannot start a terminal, and a machine with no terminal cannot
    stop or restart one.
    """

    def __init__(self, bot: "MiracleVM", vps_name: str, *, timeout: float | None = None) -> None:
        super().__init__(timeout=timeout)
        self.bot = bot
        self.vps_name = vps_name
        slug = _slug(vps_name)
        order = ("start", "stats", "stop", "restart", "refresh")
        for index, child in enumerate(self.children):
            if isinstance(child, discord.ui.Button):
                key = order[index] if index < len(order) else f"button{index}"
                child.custom_id = f"miracle:{slug}:{key}"

    # ------------------------------------------------------------------ state
    def apply_state(self, state: "VMState | None", *, suspended: bool = False) -> None:
        running = getattr(state, "status", "unknown") == "running"
        vps = self.bot.store.get(self.vps_name)
        has_sessions = bool(vps.live_sessions) if vps is not None else False
        for child in self.children:
            if not isinstance(child, discord.ui.Button):
                continue
            key = (child.custom_id or "").rsplit(":", 1)[-1]
            if key in {"start", "stats"}:
                child.disabled = not running
            elif key in {"stop", "restart"}:
                child.disabled = not (running and has_sessions)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.response.send_message(
                "This machine no longer exists. Run `manage` again.", ephemeral=True
            )
            return False
        if not self.bot.can_manage(interaction.user, vps):
            await interaction.response.send_message(
                "Only the owner of this machine or a bot admin can use these buttons.",
                ephemeral=True,
            )
            return False
        return True

    async def refresh(self, interaction: discord.Interaction, stats: dict | None = None) -> None:
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            return
        state = await self.bot.docker.probe(vps)
        if stats is None and state.status == "running":
            try:
                stats = await self.bot.docker.guest_stats(vps)
            except Exception:  # noqa: BLE001 - stats are best effort
                stats = None
        embed = vps_manage_embed(vps, state, self.bot.settings, stats)
        self.apply_state(state)
        try:
            await interaction.message.edit(embed=embed, view=self)
        except (discord.HTTPException, AttributeError):
            pass

    async def _dm(self, user: discord.abc.User, embed: discord.Embed) -> bool:
        try:
            await user.send(embed=embed)
            return True
        except (discord.Forbidden, discord.HTTPException):
            return False

    async def _stop_all(self, vps: VPS) -> int:
        """Close every sshx session on the machine and forget them."""
        count = len(vps.live_sessions)
        for session in vps.live_sessions:
            try:
                await self.bot.docker.stop_session(vps, session.pid)
            except Exception:  # noqa: BLE001 - best effort
                pass
        await self.bot.store.drop_sessions(vps.name, keep=[])
        return count

    # -------------------------------------------------------------- terminal
    @discord.ui.button(
        label="SSHX START", emoji=icon("laptop"), style=discord.ButtonStyle.primary, row=0
    )
    async def new_terminal(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This machine no longer exists.", ephemeral=True)
            return
        try:
            session_id, url, pid = await self.bot.docker.start_session(
                vps, opened_by=interaction.user.id
            )
        except Exception as exc:  # noqa: BLE001 - surfaced to the user
            await interaction.followup.send(
                embed=error_embed("Terminal failed", str(exc)), ephemeral=True
            )
            return
        session = Session(
            id=session_id,
            url=url,
            started_at=utcnow().isoformat(),
            opened_by=interaction.user.id,
            pid=pid,
        )
        await self.bot.store.add_session(vps.name, session)
        await self.bot.limit_sessions(vps)
        fresh = self.bot.store.get(vps.name) or vps
        sent = await self._dm(interaction.user, terminal_embed(fresh, url, session))
        note = (
            f"{icon('ok')} Terminal `{session_id}` sent to your DMs."
            if sent
            else f"{icon('ok')} Terminal `{session_id}`: {url}\n-# your DMs are closed"
        )
        await interaction.followup.send(note, ephemeral=True)
        await self.refresh(interaction)

    # ----------------------------------------------------------------- stats
    @discord.ui.button(
        label="STATS", emoji=icon("chart"), style=discord.ButtonStyle.secondary, row=0
    )
    async def stats_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This machine no longer exists.", ephemeral=True)
            return
        try:
            stats = await self.bot.docker.guest_stats(vps)
        except Exception as exc:  # noqa: BLE001
            await interaction.followup.send(
                embed=error_embed("No statistics", str(exc)), ephemeral=True
            )
            return
        await interaction.followup.send(
            embed=stats_embed(vps, stats, await self.bot.docker.probe(vps))
        )
        await self.refresh(interaction, stats)

    # ------------------------------------------------------------- sshx stop
    @discord.ui.button(
        label="SSHX STOP", emoji=icon("stop"), style=discord.ButtonStyle.secondary, row=0
    )
    async def stop_terminals(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This machine no longer exists.", ephemeral=True)
            return
        count = await self._stop_all(vps)
        await interaction.followup.send(
            f"{icon('ok')} Closed **{count}** terminal(s).", ephemeral=True
        )
        await self.refresh(interaction, stats={})

    # ---------------------------------------------------------- sshx restart
    @discord.ui.button(
        label="SSHX RESTART", emoji=icon("refresh"), style=discord.ButtonStyle.primary, row=0
    )
    async def restart_terminals(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This machine no longer exists.", ephemeral=True)
            return
        await self._stop_all(vps)
        try:
            session_id, url, pid = await self.bot.docker.start_session(
                vps, opened_by=interaction.user.id
            )
        except Exception as exc:  # noqa: BLE001
            await interaction.followup.send(
                embed=error_embed("Restart failed", str(exc)), ephemeral=True
            )
            return
        session = Session(
            id=session_id,
            url=url,
            started_at=utcnow().isoformat(),
            opened_by=interaction.user.id,
            pid=pid,
        )
        await self.bot.store.add_session(vps.name, session)
        fresh = self.bot.store.get(vps.name) or vps
        sent = await self._dm(interaction.user, terminal_embed(fresh, url, session))
        note = (
            f"{icon('refresh')} Terminal restarted: `{session_id}` sent to your DMs."
            if sent
            else f"{icon('refresh')} Terminal restarted: {url}\n-# your DMs are closed"
        )
        await interaction.followup.send(note, ephemeral=True)
        await self.refresh(interaction)

    # --------------------------------------------------------------- refresh
    @discord.ui.button(
        label="REFRESH", emoji=icon("refresh"), style=discord.ButtonStyle.secondary, row=1
    )
    async def refresh_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.refresh(interaction)
        await interaction.followup.send("Panel refreshed.", ephemeral=True)


def machine_list_embed(vps_list: list[VPS], *, prefix: str, owner: discord.abc.User) -> discord.Embed:
    """Every machine one member owns - a member is never limited to one."""
    lines = []
    for index, vps in enumerate(vps_list, start=1):
        state = (
            f"{icon('off')} **{vps.name}** offline"
            if vps.state == "off"
            else f"{icon('running')} **{vps.name}**"
        )
        lines.append(
            f"`{index}.` {state} · {plan_line(vps)} · {distro_label(vps.distro)}\n"
            f"-# {len(vps.live_sessions)} terminal(s) · node `{vps.node}` · "
            f"`{prefix}manage {vps.name}`"
        )
    embed = discord.Embed(
        title=f"{icon('laptop')}  {owner.display_name} · {len(vps_list)} machine(s)",
        description=(
            f"You can deploy as many machines as you like - there is no limit.\n{RULE}\n"
            + "\n".join(lines)
        ),
        color=accent(),
    )
    embed.set_footer(text="Pick one from the menu below, or pass its name to manage")
    return _brand(embed, thumbnail=False)


def spec_change_embed(vps: VPS, ram: int, cores: int, disk: int) -> discord.Embed:
    """What `spec` is about to change, before it happens."""

    def arrow(old, new, unit: str = "") -> str:
        if old == new:
            return f"**{new}**{unit}"
        return f"~~{old}~~ → **{new}**{unit}"

    embed = discord.Embed(
        title=f"{icon('gear')}  New specification for `{vps.name}`",
        description=(
            f"The machine is rebuilt on the same disk, so files are kept.\n{RULE}"
        ),
        color=COLOR_ACCENT,
    )
    embed.add_field(name="RAM", value=arrow(vps.ram, ram, " MB"), inline=True)
    embed.add_field(name="vCPU", value=arrow(vps.cores, cores), inline=True)
    embed.add_field(name="Disk", value=arrow(vps.disk, disk, " GB"), inline=True)
    embed.add_field(
        name="Note",
        value=(
            "Terminals close while it resizes and it boots again. RAM and CPU apply on "
            "that boot; the disk is kept so files survive - run `reinstall` for a fresh "
            "disk at the new size."
        ),
        inline=False,
    )
    return _brand(embed, thumbnail=False)


class VPSPickerView(discord.ui.View):
    """Pick one of several machines - a member may own as many as they like."""

    def __init__(
        self, vps_list: list[VPS], *, author_id: int, timeout: float = 120
    ) -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.choice: str | None = None
        options = [
            discord.SelectOption(
                label=vps.name[:100],
                value=vps.name,
                description=f"{plan_line(vps)} · {distro_label(vps.distro)}"[:100],
                emoji=icon("off") if vps.state == "off" else icon("running"),
            )
            for vps in vps_list[:25]
        ]
        select = discord.ui.Select(placeholder="Choose a machine…", options=options, row=0)
        select.callback = self._pick
        self.add_item(select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "This menu isn't yours - run the command yourself.", ephemeral=True
            )
            return False
        return True

    async def _pick(self, interaction: discord.Interaction) -> None:
        self.choice = interaction.data["values"][0]  # type: ignore[index]
        self.stop()
        await interaction.response.edit_message(view=None)


class ConfirmView(discord.ui.View):
    """Yes/no guard for destructive actions."""

    def __init__(self, author_id: int, *, timeout: float = 120, confirm_label: str = "Confirm") -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.value: bool | None = None
        for child in self.children:
            if isinstance(child, discord.ui.Button) and child.style == discord.ButtonStyle.danger:
                child.label = confirm_label

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This confirmation isn't yours.", ephemeral=True)
            return False
        return True

    def _finish(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        self.stop()

    @discord.ui.button(label="Confirm", emoji=icon("error"), style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.value = True
        self._finish()
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Cancel", emoji=icon("ok"), style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.value = False
        self._finish()
        await interaction.response.edit_message(view=self)


class DeployAnimator:
    """Keeps one message ticking while a machine is built.

    The spinner, the bar and the pipeline are rewritten a few times a second,
    which is what makes the deployment look alive instead of frozen.
    """

    FRAMES_PER_SECOND = 2.0

    def __init__(
        self,
        message: discord.Message,
        vps: VPS,
        *,
        node_label: str = "Main",
        distro_key: str | None = None,
        action: str = "Deploying",
    ) -> None:
        self.message = message
        self.vps = vps
        self.node_label = node_label
        self.distro_key = distro_key
        self.action = action
        self.step = "queued"
        self.percent = 3
        self._frame = 0
        self._task: Optional[object] = None
        self._stopped = False
        self._last_edit = 0.0

    def set(self, step: str | None = None, percent: int | None = None) -> None:
        if step:
            self.step = step
        if percent is not None:
            self.percent = max(self.percent, min(100, percent))

    def _embed(self) -> discord.Embed:
        return deploy_embed(
            self.vps,
            step=self.step,
            percent=self.percent,
            frame=self._frame,
            node_label=self.node_label,
            distro_key=self.distro_key,
            action=self.action,
        )

    async def _loop(self) -> None:
        import asyncio

        while not self._stopped:
            self._frame += 1
            try:
                await self.message.edit(embed=self._embed())
            except discord.HTTPException:
                pass
            await asyncio.sleep(1.0 / self.FRAMES_PER_SECOND)

    def start(self) -> None:
        import asyncio

        self._task = asyncio.create_task(self._loop())

    async def stop(self, *, final: discord.Embed | None = None) -> None:
        import asyncio

        self._stopped = True
        task = self._task
        if task is not None:
            task.cancel()  # type: ignore[attr-defined]
            try:
                await task  # type: ignore[misc]
            except (asyncio.CancelledError, Exception):  # noqa: B014 - best effort
                pass
        if final is not None:
            try:
                await self.message.edit(embed=final, view=None)
            except discord.HTTPException:
                pass


__all__ = [
    "COLOR_ACCENT",
    "COLOR_BRAND",
    "COLOR_ERROR",
    "COLOR_IDLE",
    "COLOR_OK",
    "COLOR_WARN",
    "ConfirmView",
    "DeployAnimator",
    "accent",
    "configure",
    "ManageView",
    "RULE",
    "VPSPickerView",
    "create_prompt_embed",
    "delete_summary",
    "deploy_embed",
    "duration_text",
    "error_embed",
    "info_embed",
    "machine_list_embed",
    "ok_embed",
    "plan_line",
    "progress_bar",
    "recovered_embed",
    "ram_text",
    "sessions_embed",
    "spec_change_embed",
    "set_brand_icon",
    "state_style",
    "stats_block",
    "stats_embed",
    "terminal_embed",
    "vps_manage_embed",
    "vps_ready_embed",
    "warn_embed",
]
