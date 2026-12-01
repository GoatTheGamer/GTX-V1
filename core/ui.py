"""Branded embeds and interactive views for Miracle VM1."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Optional

import discord

from core.docker_manager import VPSRuntimeError
from core.distros import distro_label
from core.store import VPS
from core.utils import truncate, utcnow

if TYPE_CHECKING:  # pragma: no cover
    from core.config import Settings
    from bot import MiracleVM

# ---------------------------------------------------------------------------
# Brand
# ---------------------------------------------------------------------------
COLOR_BRAND = 0x6C5CE7
COLOR_OK = 0x2ECC71
COLOR_WARN = 0xF1C40F
COLOR_ERROR = 0xE74C3C
COLOR_IDLE = 0x95A5A6

DIVIDER = "━━━━━━━━━━━━━━━━━━━━━━━━"
BRAND_ICON: Optional[str] = None

STATUS_ICONS = {
    "running": "🟢",
    "exited": "🔴",
    "created": "🟡",
    "paused": "🟠",
    "restarting": "🔁",
    "dead": "⚫",
    "missing": "⚪",
    "unknown": "⚪",
}

STATUS_WORDS = {
    "running": "ONLINE",
    "exited": "OFFLINE",
    "created": "BOOTING",
    "paused": "PAUSED",
    "restarting": "RESTARTING",
    "dead": "OFFLINE",
    "missing": "MISSING",
    "unknown": "UNKNOWN",
}


def set_brand_icon(url: Optional[str]) -> None:
    """Remember the bot avatar so every embed can carry it."""
    global BRAND_ICON
    BRAND_ICON = url or None


def _brand(embed: discord.Embed, *, thumbnail: bool = True) -> discord.Embed:
    embed.set_author(name="Miracle VM1", icon_url=BRAND_ICON)
    embed.set_footer(text="Miracle VM1 • Premium KVM VPS")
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


def _timestamp(value, style: str = "R") -> str:
    if value is None:
        return "unknown"
    return f"<t:{int(value.timestamp())}:{style}>"


def progress_bar(used: float, total: float, width: int = 12) -> str:
    if total <= 0:
        return "▱" * width
    ratio = min(max(used / total, 0.0), 1.0)
    filled = round(ratio * width)
    return "▰" * filled + "▱" * (width - filled) + f" {ratio * 100:.0f}%"


def _ram(vps: VPS) -> str:
    if vps.ram % 1024 == 0:
        return f"{vps.ram // 1024} GB"
    return f"{vps.ram} MB"


def renewal_text(vps: VPS) -> str:
    expires = vps.expires_dt()
    if vps.renew:
        return "♾️ Auto-renew **on**" + (
            f"\nchecked {_timestamp(expires)}" if expires is not None else ""
        )
    if expires is None:
        return "⏸️ Auto-renew **off**"
    suffix = "\n⛔ **expired**" if vps.is_expired() else ""
    return f"⏸️ Auto-renew **off**\nexpires {_timestamp(expires)}{suffix}"


def plan_line(vps: VPS) -> str:
    return f"{_ram(vps)} • {vps.cores} vCPU • {vps.disk} GB NVMe"


def ssh_command(vps: VPS, settings: "Settings") -> str:
    return f"ssh -p {vps.ssh_port} root@{settings.display_host}"


def vnc_address(vps: VPS, settings: "Settings") -> str:
    return f"http://{settings.display_host}:{vps.vnc_port}/vnc.html"


# ---------------------------------------------------------------------------
# Embeds
# ---------------------------------------------------------------------------
def vps_manage_embed(vps: VPS, status: str, settings: "Settings") -> discord.Embed:
    icon = STATUS_ICONS.get(status, "⚪")
    word = STATUS_WORDS.get(status, status.upper())
    color = (
        COLOR_OK
        if status == "running"
        else COLOR_WARN
        if status in {"created", "restarting", "paused"}
        else COLOR_ERROR
    )
    embed = discord.Embed(
        title=f"{icon} {vps.name}",
        description=(
            f"### {word}\n"
            f"> **{distro_label(vps.distro)}** · KVM hardware virtualisation\n"
            f"{DIVIDER}\n"
            "-# Control this machine with the buttons below."
        ),
        color=color,
    )
    embed.add_field(name="👤 Owner", value=f"<@{vps.owner_id}>", inline=True)
    embed.add_field(
        name="⚙️ Plan",
        value=f"**{_ram(vps)}** RAM\n**{vps.cores}** vCPU\n**{vps.disk}** GB disk",
        inline=True,
    )
    embed.add_field(
        name="🛰️ Node",
        value=f"`{settings.node(vps.node).label}`\n🌍 `{settings.display_host}`",
        inline=True,
    )
    embed.add_field(
        name="🌐 Ports",
        value=f"SSH `{vps.ssh_port}`\nVNC `{vps.vnc_port}`\nWeb `{vps.web_port}`",
        inline=True,
    )
    embed.add_field(name="🔄 Renewal", value=renewal_text(vps), inline=True)
    embed.add_field(name="📅 Created", value=_timestamp(vps.created_dt()), inline=True)
    embed.add_field(
        name="🔐 Quick connect",
        value=f"```bash\n{ssh_command(vps, settings)}\n```",
        inline=False,
    )
    vnc_value = vnc_address(vps, settings)
    if vps.vnc_url:
        vnc_value = f"[open in your browser]({vps.vnc_url}) · tunnel"
    embed.add_field(name="🖥️ Console", value=vnc_value, inline=False)
    return _brand(embed)


def credentials_embed(vps: VPS, settings: "Settings") -> discord.Embed:
    embed = discord.Embed(
        title="🔐 Your VM credentials",
        description=(
            f"Private delivery for `{vps.name}`.\n"
            f"{DIVIDER}\n"
            "-# Delete this message once the passwords are saved."
        ),
        color=COLOR_BRAND,
    )
    embed.add_field(
        name="🖥️ SSH",
        value=f"```bash\n{ssh_command(vps, settings)}\n```",
        inline=False,
    )
    embed.add_field(
        name="🔗 SSH login",
        value=f"```yaml\nhost: {settings.display_host}\nport: {vps.ssh_port}\nuser: root\npassword: {vps.root_pass}\n```",
        inline=False,
    )
    embed.add_field(
        name="🖥️ VNC console",
        value=f"```yaml\nurl: {vnc_address(vps, settings)}\nport: {vps.vnc_port}\nuser: (none)\npassword: {vps.vnc_pass}\n```",
        inline=False,
    )
    embed.add_field(name="⚙️ Plan", value=plan_line(vps), inline=False)
    embed.add_field(name="💿 Software", value=distro_label(vps.distro), inline=True)
    embed.add_field(name="🛰️ Node", value=f"`{settings.node(vps.node).label}`", inline=True)
    embed.add_field(name="🔒 Isolation", value="own kernel, own disk", inline=True)
    return _brand(embed)


def vnc_embed(vps: VPS, url: str, settings: "Settings") -> discord.Embed:
    embed = discord.Embed(
        title="🖥️ VNC console ready",
        description=(
            f"Secure browser console for `{vps.name}`.\n"
            f"{DIVIDER}\n"
            "-# Anyone with this link can use the screen — keep it private.\n"
            "-# Quick tunnels are temporary: press **VNC** again for a fresh link."
        ),
        color=COLOR_OK,
    )
    embed.add_field(name="Console link", value=f"[Open VNC]({url})\n`{url}`", inline=False)
    embed.add_field(name="VNC password", value=f"`{vps.vnc_pass}`", inline=True)
    embed.add_field(name="Local console", value=vnc_address(vps, settings), inline=True)
    return _brand(embed)


def vps_ready_embed(vps: VPS, settings: "Settings") -> discord.Embed:
    embed = discord.Embed(
        title="✨ Your VM is fully ready",
        description=(
            f"`{vps.name}` booted Debian 13 and is accepting connections.\n"
            f"{DIVIDER}"
        ),
        color=COLOR_BRAND,
    )
    embed.add_field(name="⚙️ Plan", value=plan_line(vps), inline=True)
    embed.add_field(name="💿 Software", value=distro_label(vps.distro), inline=True)
    embed.add_field(name="🔄 Renewal", value=renewal_text(vps), inline=True)
    embed.add_field(
        name="🔐 SSH",
        value=f"```bash\n{ssh_command(vps, settings)}\n```",
        inline=False,
    )
    embed.add_field(
        name="🖥️ VNC",
        value=f"`{vnc_address(vps, settings)}` — password `{vps.vnc_pass}`",
        inline=False,
    )
    embed.add_field(
        name="Next steps",
        value="`>manage` for the control panel • **VNC** for a public console link",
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
    ram_text = f"{ram // 1024} GB" if ram % 1024 == 0 else f"{ram} MB"
    embed = discord.Embed(
        title="✦ New virtual machine",
        description=(
            f"Deploying for {member.mention}\n"
            f"{DIVIDER}\n"
            "**1** Pick a node  ·  **2** Set the specs  ·  **3** Deploy\n"
            "-# Debian 13 · KVM · own kernel, own disk, root access."
        ),
        color=COLOR_BRAND,
    )
    embed.add_field(name="🛰️ Node", value=f"`{node}`", inline=True)
    embed.add_field(name="💿 Software", value=f"**{distro_label(distro)}**", inline=True)
    embed.add_field(
        name="📐 This plan",
        value=f"**{ram_text}** RAM\n**{cores}** vCPU\n**{disk}** GB disk",
        inline=True,
    )
    embed.add_field(
        name="🔄 Renewal",
        value="auto-renew **on**" if renew else "auto-renew **off**",
        inline=True,
    )
    embed.add_field(name="👤 Owner", value=member.mention, inline=True)
    if limits is not None:
        ram_max, cpu_max, disk_max = limits
        embed.add_field(
            name="📊 Limits",
            value=(
                f"up to **{ram_max // 1024} GB** RAM · **{cpu_max}** cores · "
                f"**{disk_max} GB** disk"
            ),
            inline=True,
        )
    embed.add_field(name="🖥️ Access", value="SSH + VNC console (own port)", inline=True)
    return _brand(embed)


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------
class LinkView(discord.ui.View):
    """A single link button (no callback, works forever)."""

    def __init__(self, url: str, label: str = "Open console") -> None:
        super().__init__(timeout=None)
        self.add_item(discord.ui.Button(label=label, emoji="🖥️", url=url))


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9-]", "-", name.lower())


class ManageView(discord.ui.View):
    """The premium control panel: VNC / SSH / START / STOP / RESTART.

    Custom ids are stable and the bot registers one view per stored VPS at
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
                "This VM no longer exists. Run `manage` again.", ephemeral=True
            )
            return False
        if not self.bot.can_manage(interaction.user, vps):
            await interaction.response.send_message(
                "Only the owner of this VM or a bot admin can use these buttons.", ephemeral=True
            )
            return False
        return True

    async def _refresh(self, interaction: discord.Interaction) -> None:
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            return
        status = await self.bot.docker.status(vps.name, vps.node)
        embed = vps_manage_embed(vps, status, self.bot.settings)
        try:
            await interaction.message.edit(embed=embed, view=self)
        except discord.HTTPException:
            pass

    async def _dm(self, user: discord.abc.User, embed: discord.Embed) -> bool:
        try:
            await user.send(embed=embed)
            return True
        except discord.Forbidden:
            return False

    async def _dm_owner(self, vps: VPS, embed: discord.Embed) -> bool:
        owner = self.bot.get_user(vps.owner_id)
        if owner is None:
            try:
                owner = await self.bot.fetch_user(vps.owner_id)
            except discord.HTTPException:
                return False
        return await self._dm(owner, embed)

    async def _deliver(self, interaction: discord.Interaction, vps: VPS, embed: discord.Embed) -> None:
        """DM the embed to the owner (or to the staff member acting for them)."""
        if interaction.user.id == vps.owner_id:
            if await self._dm(interaction.user, embed):
                await interaction.followup.send("📬 Link sent to your DMs.", ephemeral=True)
            else:
                await interaction.followup.send(
                    embed=error_embed(
                        "DMs are closed",
                        "Enable DMs from this server and press the button again. "
                        "Links are never posted in a channel.",
                    ),
                    ephemeral=True,
                )
            return
        if await self._dm_owner(vps, embed):
            await interaction.followup.send("📬 Link sent to the owner's DMs.", ephemeral=True)
        else:
            await interaction.followup.send(
                "The owner has DMs closed, so the link could not be delivered.", ephemeral=True
            )

    # ------------------------------------------------------------------- VNC
    @discord.ui.button(label="VNC", emoji="🖥️", style=discord.ButtonStyle.primary, row=0)
    async def vnc_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This VM no longer exists.", ephemeral=True)
            return
        await interaction.followup.send(
            "🛰️ Installing cloudflared and opening a secure tunnel to the console…",
            ephemeral=True,
        )
        try:
            url = await self.bot.docker.start_vnc_tunnel(vps.name, vps.node)
        except VPSRuntimeError as exc:
            await interaction.followup.send(
                embed=error_embed("VNC tunnel failed", str(exc)), ephemeral=True
            )
            return
        await self.bot.store.update(vps.name, vnc_url=url, vnc_url_at=utcnow().isoformat())
        vps.vnc_url = url
        await self._deliver(interaction, vps, vnc_embed(vps, url, self.bot.settings))
        await self._refresh(interaction)

    # ------------------------------------------------------------------- SSH
    @discord.ui.button(label="SSH", emoji="🔐", style=discord.ButtonStyle.secondary, row=0)
    async def ssh_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This VM no longer exists.", ephemeral=True)
            return
        embed = credentials_embed(vps, self.bot.settings)
        if not await self._dm(interaction.user, embed):
            await interaction.followup.send(
                embed=error_embed(
                    "DMs are closed",
                    "Enable DMs from this server and press SSH again. Credentials are never posted in a channel.",
                ),
                ephemeral=True,
            )
            return
        note = "📬 Credentials sent to your DMs."
        if interaction.user.id != vps.owner_id:
            note = "📬 Credentials sent to your DMs (you are staff, so this is allowed)."
        await interaction.followup.send(note, ephemeral=True)

    # -------------------------------------------------------------- lifecycle
    @discord.ui.button(label="START", emoji="▶️", style=discord.ButtonStyle.success, row=1)
    async def start_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._lifecycle(interaction, "start")

    @discord.ui.button(label="STOP", emoji="⏹️", style=discord.ButtonStyle.danger, row=1)
    async def stop_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._lifecycle(interaction, "stop")

    @discord.ui.button(label="RESTART", emoji="🔄", style=discord.ButtonStyle.secondary, row=1)
    async def restart_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._lifecycle(interaction, "restart")

    async def _lifecycle(self, interaction: discord.Interaction, action: str) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This VM no longer exists.", ephemeral=True)
            return
        try:
            await getattr(self.bot.docker, action)(vps.name, vps.node)
        except VPSRuntimeError as exc:
            await interaction.followup.send(embed=error_embed(f"Could not {action}", str(exc)), ephemeral=True)
            return
        await self._refresh(interaction)
        messages = {
            "start": "▶️ VM started. Give it about 30 seconds to finish booting.",
            "stop": "⏹️ VM stopped. The disk stays intact.",
            "restart": "🔄 VM restarted.",
        }
        await interaction.followup.send(messages.get(action, "Done."), ephemeral=True)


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


def delete_summary(vps_list: list[VPS], settings: "Settings") -> str:
    if not vps_list:
        return "Nothing to delete."
    lines = [
        f"• `{vps.name}` — <@{vps.owner_id}> ({_ram(vps)} / {vps.cores} vCPU / {vps.disk} GB)"
        for vps in vps_list
    ]
    return truncate("\n".join(lines), 1800)


__all__ = [
    "COLOR_BRAND",
    "COLOR_OK",
    "COLOR_WARN",
    "COLOR_ERROR",
    "COLOR_IDLE",
    "DIVIDER",
    "STATUS_ICONS",
    "ManageView",
    "ConfirmView",
    "LinkView",
    "create_prompt_embed",
    "credentials_embed",
    "delete_summary",
    "error_embed",
    "info_embed",
    "ok_embed",
    "plan_line",
    "progress_bar",
    "set_brand_icon",
    "ssh_command",
    "vnc_address",
    "vnc_embed",
    "vps_manage_embed",
    "vps_ready_embed",
]
