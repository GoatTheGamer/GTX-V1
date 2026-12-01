"""Ultra-premium embeds and interactive views for Miracle VM1."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Optional

import discord

from core.distros import distro_label
from core.qemu_manager import VPSRuntimeError
from core.store import VPS
from core.utils import truncate, utcnow

if TYPE_CHECKING:  # pragma: no cover
    from bot import MiracleVM
    from core.config import Settings
    from core.qemu_manager import VMState

# ---------------------------------------------------------------------------
# Brand
# ---------------------------------------------------------------------------
COLOR_BRAND = 0x8B5CF6
COLOR_OK = 0x22D3A6
COLOR_WARN = 0xF5A524
COLOR_ERROR = 0xF43F5E
COLOR_IDLE = 0x8A94A6

RULE = "━" * 20
DOT = "•"
BRAND_ICON: Optional[str] = None

# runstate -> (emoji, headline, colour, one-line story)
STATUS_STYLE: dict[str, tuple[str, str, int, str]] = {
    "running": (
        "🟢",
        "MACHINE ONLINE",
        COLOR_OK,
        "Live and reachable. SSH in any time — the watchdog is guarding it.",
    ),
    "suspended": (
        "🟠",
        "SUSPENDED",
        COLOR_WARN,
        "Frozen exactly where it stopped, memory intact. **RESUME** continues the same session.",
    ),
    "shutdown": (
        "🔴",
        "POWERED OFF FROM INSIDE",
        COLOR_WARN,
        "The guest tried to power itself off and was caught. **RESUME** boots it again.",
    ),
    "crashed": (
        "⚫",
        "NEEDS ATTENTION",
        COLOR_ERROR,
        "The guest crashed or panicked. **RESTART** is the safe next step.",
    ),
    "stopped": (
        "⚪",
        "OFFLINE",
        COLOR_IDLE,
        "No QEMU process is running for this machine. **RESUME** starts it.",
    ),
    "unknown": (
        "⚪",
        "UNKNOWN",
        COLOR_IDLE,
        "The engine has not answered yet. Press the refresh button.",
    ),
}


def set_brand_icon(url: Optional[str]) -> None:
    """Remember the bot avatar so every embed can carry it."""
    global BRAND_ICON
    BRAND_ICON = url or None


def _brand(embed: discord.Embed, *, thumbnail: bool = True) -> discord.Embed:
    embed.set_author(name="MIRACLE VM1", icon_url=BRAND_ICON)
    embed.set_footer(text="Miracle VM1 · QEMU/KVM · premium virtual machines")
    embed.timestamp = utcnow()
    if thumbnail and BRAND_ICON:
        embed.set_thumbnail(url=BRAND_ICON)
    return embed


def ok_embed(title: str, description: str | None = None) -> discord.Embed:
    return _brand(discord.Embed(title=title, description=description, color=COLOR_OK), thumbnail=False)


def error_embed(title: str, description: str | None = None) -> discord.Embed:
    return _brand(discord.Embed(title=title, description=description, color=COLOR_ERROR), thumbnail=False)


def info_embed(title: str, description: str | None = None) -> discord.Embed:
    return _brand(discord.Embed(title=title, description=description, color=COLOR_BRAND), thumbnail=False)


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------
def _timestamp(value, style: str = "R") -> str:
    if value is None:
        return "unknown"
    return f"<t:{int(value.timestamp())}:{style}>"


def progress_bar(used: float, total: float, width: int = 10) -> str:
    if total <= 0:
        return "▱" * width
    ratio = min(max(used / total, 0.0), 1.0)
    filled = round(ratio * width)
    return "▰" * filled + "▱" * (width - filled) + f" {ratio * 100:.0f}%"


def ram_text(mb: int) -> str:
    if mb >= 1024 and mb % 1024 == 0:
        return f"{mb // 1024} GB"
    return f"{mb} MB"


def plan_line(vps: VPS) -> str:
    return f"{ram_text(vps.ram)} · {vps.cores} vCPU · {vps.disk} GB NVMe"


def ssh_command(vps: VPS, settings: "Settings") -> str:
    return f"ssh -p {vps.ssh_port} root@{settings.display_host}"


def state_style(runstate: str) -> tuple[str, str, int, str]:
    return STATUS_STYLE.get(runstate, STATUS_STYLE["unknown"])


def renewal_text(vps: VPS) -> str:
    expires = vps.expires_dt()
    if vps.renew:
        return "♾️ Auto-renew **on**"
    if expires is None:
        return "⏸️ Auto-renew **off**"
    suffix = "\n⛔ **expired**" if vps.is_expired() else ""
    return f"⏸️ Auto-renew **off**\nexpires {_timestamp(expires)}{suffix}"


# ---------------------------------------------------------------------------
# Embeds
# ---------------------------------------------------------------------------
def vps_manage_embed(vps: VPS, state: "VMState | None", settings: "Settings") -> discord.Embed:
    runstate = getattr(state, "runstate", "unknown")
    icon, word, color, blurb = state_style(runstate)
    memory = getattr(state, "memory_mb", 0)
    pid = getattr(state, "pid", None)

    embed = discord.Embed(title=f"✦  {vps.name}", color=color)
    embed.description = (
        f"# {icon} {word}\n"
        f"**{distro_label(vps.distro)}** {DOT} QEMU/KVM {DOT} `{settings.node(vps.node).label}`\n"
        f"{RULE}\n"
        f"{blurb}"
    )

    embed.add_field(
        name="◈ Compute",
        value=f"**{ram_text(vps.ram)}** RAM\n**{vps.cores}** vCPU\n**{vps.disk}** GB NVMe",
        inline=True,
    )
    embed.add_field(
        name="◈ Live usage",
        value=(
            f"RAM `{progress_bar(memory, vps.ram, 8)}`\n"
            f"Guest {ram_text(memory) if memory else '—'}\n"
            f"Process `{pid if pid else '—'}`"
        ),
        inline=True,
    )
    embed.add_field(
        name="◈ Access",
        value=(
            f"SSH port **{vps.ssh_port}**\n"
            f"User **root**\n"
            f"`{settings.display_host}`"
        ),
        inline=True,
    )

    if vps.is_suspended:
        reason = vps.suspend_reason or "Suspended"
        embed.add_field(
            name="🛡️ Protection",
            value=(
                f"**Suspended** — {reason}\n"
                f"since {_timestamp(vps.suspended_dt())} · "
                f"{vps.exit_events} exit event(s) caught"
            ),
            inline=False,
        )
    else:
        embed.add_field(
            name="🛡️ Protection",
            value=(
                "Exit detector **armed** — leaving the machine is turned into a suspend, "
                f"never into data loss.\nEvents caught: **{vps.exit_events}**"
            ),
            inline=False,
        )

    if vps.sshx_url:
        embed.add_field(
            name="🖥️ Browser terminal",
            value=(
                f"[Open the sshx terminal]({vps.sshx_url})\n"
                f"opened {_timestamp(vps.sshx_dt())}"
            ),
            inline=False,
        )

    embed.add_field(name="📅 Created", value=_timestamp(vps.created_dt()), inline=True)
    embed.add_field(name="🔄 Renewal", value=renewal_text(vps), inline=True)
    embed.add_field(
        name="🖥️ Quick connect",
        value=f"```sh\n{ssh_command(vps, settings)}\n```",
        inline=True,
    )
    return _brand(embed)


def credentials_embed(vps: VPS, settings: "Settings") -> discord.Embed:
    embed = discord.Embed(
        title="🔐  Your machine credentials",
        description=(
            f"Private delivery for `{vps.name}`.\n"
            f"{RULE}\n"
            "-# Delete this message once the password is saved."
        ),
        color=COLOR_BRAND,
    )
    embed.add_field(
        name="Connect",
        value=f"```sh\n{ssh_command(vps, settings)}\n```",
        inline=False,
    )
    embed.add_field(
        name="Login",
        value=(
            f"```yaml\nhost: {settings.display_host}\n"
            f"port: {vps.ssh_port}\n"
            f"user: root\n"
            f"password: {vps.root_pass}```"
        ),
        inline=False,
    )
    embed.add_field(name="Plan", value=plan_line(vps), inline=True)
    embed.add_field(name="Image", value=distro_label(vps.distro), inline=True)
    embed.add_field(name="Isolation", value="own kernel, own disk", inline=True)
    return _brand(embed)


def terminal_embed(vps: VPS, url: str) -> discord.Embed:
    embed = discord.Embed(
        title="🖥️  Browser terminal ready",
        description=(
            f"An sshx session is running **inside** `{vps.name}`.\n"
            f"{RULE}\n"
            "-# Anyone with this link can type in the terminal — keep it private."
        ),
        color=COLOR_OK,
    )
    embed.add_field(name="Open terminal", value=f"[sshx terminal]({url})\n`{url}`", inline=False)
    embed.add_field(
        name="What you get",
        value="a full root shell in the guest, in your browser — no SSH client needed.",
        inline=False,
    )
    embed.add_field(
        name="Ending it",
        value=f"press **TERMINAL** again for a fresh link, or run `>sshx {vps.name}` again.",
        inline=False,
    )
    return _brand(embed)


def vps_ready_embed(vps: VPS, settings: "Settings") -> discord.Embed:
    embed = discord.Embed(
        title="✨  Your machine is ready",
        description=(
            f"`{vps.name}` finished booting Debian 13 and accepts SSH.\n"
            f"{RULE}"
        ),
        color=COLOR_OK,
    )
    embed.add_field(name="Plan", value=plan_line(vps), inline=True)
    embed.add_field(name="Image", value=distro_label(vps.distro), inline=True)
    embed.add_field(name="Renewal", value=renewal_text(vps), inline=True)
    embed.add_field(
        name="Connect",
        value=f"```sh\n{ssh_command(vps, settings)}\n```",
        inline=False,
    )
    embed.add_field(
        name="Next",
        value=(
            "`>manage` opens the control panel · `>ssh` resends the password · "
            "`>suspend` / `>resume` freeze and thaw the machine."
        ),
        inline=False,
    )
    return _brand(embed)


def suspended_embed(vps: VPS, reason: str, *, by_system: bool = True) -> discord.Embed:
    title = "🛡️  Exit caught — your machine is suspended" if by_system else "🟠  Machine suspended"
    embed = discord.Embed(
        title=title,
        description=(
            f"`{vps.name}` was suspended instead of being shut down.\n"
            f"{RULE}\n"
            f"**Reason:** {reason}\n"
            "Nothing was lost: the disk and the memory are intact."
        ),
        color=COLOR_WARN,
    )
    embed.add_field(
        name="What happens now",
        value=(
            "The machine stays frozen until it is resumed. Press **RESUME** on the panel "
            "or run `>resume` and it continues exactly where it stopped."
        ),
        inline=False,
    )
    return _brand(embed)


def create_prompt_embed(
    member: discord.Member,
    *,
    node: str,
    distro: str,
    ram: int,
    cores: int,
    disk: int,
    renew: bool,
    limits: tuple[int, int, int] | None = None,
) -> discord.Embed:
    """The live summary of the `>create` wizard."""
    embed = discord.Embed(
        title="✦  New virtual machine",
        description=(
            f"Building for {member.mention}\n"
            f"{RULE}\n"
            "**1** Node  ·  **2** Specs  ·  **3** Deploy\n"
            "-# QEMU/KVM · real kernel · own disk · root SSH access"
        ),
        color=COLOR_BRAND,
    )
    embed.add_field(name="◈ Node", value=f"`{node}`", inline=True)
    embed.add_field(name="◈ Image", value=f"**{distro_label(distro)}**", inline=True)
    embed.add_field(name="◈ Owner", value=member.mention, inline=True)
    embed.add_field(
        name="◈ Plan",
        value=f"**{ram_text(ram)}** RAM\n**{cores}** vCPU\n**{disk}** GB NVMe",
        inline=True,
    )
    embed.add_field(
        name="◈ Protection",
        value="exit detector **on**\nsuspend instead of shutdown",
        inline=True,
    )
    embed.add_field(
        name="◈ Renewal",
        value="auto-renew **on**" if renew else "auto-renew **off**",
        inline=True,
    )
    if limits is not None:
        ram_max, cpu_max, disk_max = limits
        embed.add_field(
            name="◈ Limits",
            value=(
                f"up to **{ram_text(ram_max)}** RAM · **{cpu_max}** cores · "
                f"**{disk_max} GB** disk"
            ),
            inline=False,
        )
    return _brand(embed)


def delete_summary(vps_list: list[VPS]) -> str:
    if not vps_list:
        return "Nothing to delete."
    lines = [
        f"• `{vps.name}` — <@{vps.owner_id}> ({ram_text(vps.ram)} / {vps.cores} vCPU / {vps.disk} GB)"
        for vps in vps_list
    ]
    return truncate("\n".join(lines), 1800)


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------
def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9-]", "-", name.lower())


class ManageView(discord.ui.View):
    """The control panel: SSH / SUSPEND / RESUME / RESTART / REFRESH.

    Custom ids are stable and the bot registers one view per stored machine at
    startup, so the buttons keep working after a restart.
    """

    def __init__(self, bot: "MiracleVM", vps_name: str, *, timeout: float | None = None) -> None:
        super().__init__(timeout=timeout)
        self.bot = bot
        self.vps_name = vps_name
        slug = _slug(vps_name)
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                suffix = (child.label or "button").lower()
                child.custom_id = f"miracle:{slug}:{suffix}"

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

    async def refresh(self, interaction: discord.Interaction) -> None:
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            return
        state = await self.bot.qemu.probe(vps)
        embed = vps_manage_embed(vps, state, self.bot.settings)
        try:
            await interaction.message.edit(embed=embed, view=self)
        except (discord.HTTPException, AttributeError):
            pass

    async def _dm(self, user: discord.abc.User, embed: discord.Embed) -> bool:
        try:
            await user.send(embed=embed)
            return True
        except discord.Forbidden:
            return False

    # ------------------------------------------------------------------- SSH
    @discord.ui.button(label="SSH", emoji="🔐", style=discord.ButtonStyle.secondary, row=0)
    async def ssh_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This machine no longer exists.", ephemeral=True)
            return
        if await self._dm(interaction.user, credentials_embed(vps, self.bot.settings)):
            note = "📬 Credentials sent to your DMs."
            if interaction.user.id != vps.owner_id:
                note = "📬 Credentials sent to your DMs (staff access)."
        else:
            note = "Your DMs are closed — enable DMs from this server and press SSH again."
        await interaction.followup.send(note, ephemeral=True)

    # --------------------------------------------------------------- suspend
    @discord.ui.button(label="SUSPEND", emoji="⏸️", style=discord.ButtonStyle.danger, row=0)
    async def suspend_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This machine no longer exists.", ephemeral=True)
            return
        await self.bot.qemu.suspend(vps)
        await self.bot.store.update(
            vps.name,
            state="suspended",
            suspend_reason=f"Suspended by {interaction.user}",
            suspended_at=utcnow().isoformat(),
        )
        await self.refresh(interaction)
        await interaction.followup.send(
            "⏸️ Machine frozen. Memory and disk are kept — press **RESUME** to continue.",
            ephemeral=True,
        )

    # ---------------------------------------------------------------- resume
    @discord.ui.button(label="RESUME", emoji="▶️", style=discord.ButtonStyle.success, row=0)
    async def resume_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This machine no longer exists.", ephemeral=True)
            return
        await self.bot.qemu.resume(vps)
        await self.bot.store.update(
            vps.name, state="running", suspend_reason="", suspended_at=None
        )
        await self.refresh(interaction)
        await interaction.followup.send("▶️ Machine running again.", ephemeral=True)

    # -------------------------------------------------------------- terminal
    @discord.ui.button(label="TERMINAL", emoji="🖥️", style=discord.ButtonStyle.primary, row=1)
    async def terminal_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This machine no longer exists.", ephemeral=True)
            return
        await interaction.followup.send(
            "🖥️ Installing sshx inside the machine and opening a browser terminal…",
            ephemeral=True,
        )
        try:
            url = await self.bot.qemu.start_terminal(vps)
        except VPSRuntimeError as exc:
            await interaction.followup.send(
                embed=error_embed("Terminal failed", str(exc)), ephemeral=True
            )
            return
        await self.bot.store.update(
            vps.name, sshx_url=url, sshx_url_at=utcnow().isoformat()
        )
        vps.sshx_url = url
        if await self._dm(interaction.user, terminal_embed(vps, url)):
            note = "📬 Terminal link sent to your DMs."
        else:
            note = "Your DMs are closed — enable DMs from this server and press TERMINAL again."
        await interaction.followup.send(note, ephemeral=True)
        await self.refresh(interaction)

    # --------------------------------------------------------------- restart
    @discord.ui.button(label="RESTART", emoji="🔄", style=discord.ButtonStyle.primary, row=1)
    async def restart_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This machine no longer exists.", ephemeral=True)
            return
        await self.bot.qemu.restart(vps)
        await self.bot.store.update(vps.name, state="running", suspend_reason="", suspended_at=None)
        await self.refresh(interaction)
        await interaction.followup.send("🔄 Machine restarted.", ephemeral=True)

    # --------------------------------------------------------------- refresh
    @discord.ui.button(label="REFRESH", emoji="⟳", style=discord.ButtonStyle.secondary, row=1)
    async def refresh_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.refresh(interaction)
        await interaction.followup.send("Panel refreshed.", ephemeral=True)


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

    @discord.ui.button(label="Confirm", emoji="🗑️", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.value = True
        self._finish()
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Cancel", emoji="✖️", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.value = False
        self._finish()
        await interaction.response.edit_message(view=self)


__all__ = [
    "COLOR_BRAND",
    "COLOR_ERROR",
    "COLOR_IDLE",
    "COLOR_OK",
    "COLOR_WARN",
    "ConfirmView",
    "ManageView",
    "RULE",
    "create_prompt_embed",
    "credentials_embed",
    "delete_summary",
    "error_embed",
    "info_embed",
    "ok_embed",
    "plan_line",
    "progress_bar",
    "ram_text",
    "set_brand_icon",
    "ssh_command",
    "state_style",
    "suspended_embed",
    "terminal_embed",
    "vps_manage_embed",
    "vps_ready_embed",
]
