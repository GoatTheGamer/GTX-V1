"""Branded embeds and interactive views for Miracle VM1."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Optional

import discord

from core.docker_manager import VPSRuntimeError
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
    embed.set_footer(text="Miracle VM1 • Premium VPS")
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
            f"**{word}** · {vps.brand_name} {vps.brand_version}\n"
            f"{DIVIDER}\n"
            "-# Use the buttons below to control this VPS."
        ),
        color=color,
    )
    embed.add_field(name="👤 Owner", value=f"<@{vps.owner_id}>", inline=True)
    embed.add_field(
        name="⚙️ Resources",
        value=f"**{_ram(vps)}** RAM\n**{vps.cores}** vCPU\n**{vps.disk}** GB SSD",
        inline=True,
    )
    embed.add_field(name="🔄 Renewal", value=renewal_text(vps), inline=True)
    embed.add_field(
        name="🌐 Ports",
        value=f"SSH `{vps.ssh_port}`\nnoVNC `{vps.novnc_port}`\nweb `{vps.web_port}`",
        inline=True,
    )
    embed.add_field(
        name="🧩 Stack",
        value=f"`{vps.image}`\nvolume `{vps.volume}`",
        inline=True,
    )
    embed.add_field(name="📅 Created", value=_timestamp(vps.created_dt()), inline=True)
    embed.add_field(
        name="🔐 Quick connect",
        value=f"```bash\nssh -p {vps.ssh_port} root@{settings.display_host}\n```",
        inline=False,
    )
    links: list[str] = []
    if vps.sshx_url:
        links.append(f"[sshx browser terminal]({vps.sshx_url})")
    if vps.tmate_web:
        links.append(f"[tmate shared session]({vps.tmate_web})")
    if links:
        embed.add_field(name="🔗 Live sessions", value="\n".join(links), inline=False)
    return _brand(embed)


def credentials_embed(vps: VPS, settings: "Settings") -> discord.Embed:
    embed = discord.Embed(
        title="🔐 Your VPS credentials",
        description=(
            f"Private delivery for `{vps.name}`.\n"
            f"{DIVIDER}\n"
            "-# Delete this message once you have saved the password."
        ),
        color=COLOR_BRAND,
    )
    embed.add_field(
        name="🖥️ SSH",
        value=f"```bash\nssh -p {vps.ssh_port} root@{settings.display_host}\n```",
        inline=False,
    )
    embed.add_field(
        name="🗝️ Login",
        value=f"```yaml\nuser: root\npassword: {vps.root_pass}\n```",
        inline=False,
    )
    embed.add_field(name="🌐 noVNC", value=f"`{settings.display_host}:{vps.novnc_port}`", inline=True)
    embed.add_field(
        name="🖼️ Web console",
        value=f"`{settings.display_host}:{vps.web_port}`",
        inline=True,
    )
    embed.add_field(name="🔑 VNC password", value=f"`{vps.vnc_pass}`", inline=True)
    embed.add_field(
        name="⚙️ Plan",
        value=f"{_ram(vps)} RAM • {vps.cores} vCPU • {vps.disk} GB disk",
        inline=False,
    )
    if vps.tmate_ssh:
        embed.add_field(name="🛰️ tmate", value=f"`{vps.tmate_ssh}`", inline=False)
    return _brand(embed)


def sshx_embed(vps: VPS, url: str) -> discord.Embed:
    embed = discord.Embed(
        title="🔗 sshx terminal ready",
        description=(
            f"Browser shell for `{vps.name}`.\n"
            f"{DIVIDER}\n"
            "-# Anyone with this link can use this shell — keep it private."
        ),
        color=COLOR_OK,
    )
    embed.add_field(name="Terminal link", value=f"[Open sshx]({url})\n`{url}`", inline=False)
    return _brand(embed)


def tmate_embed(vps: VPS, ssh_command: str, web_url: str = "", read_only: str = "") -> discord.Embed:
    embed = discord.Embed(
        title="🛰️ tmate SSH session ready",
        description=(
            f"Shared SSH session for `{vps.name}`.\n"
            f"{DIVIDER}\n"
            "-# Paste the ssh command in any terminal, no password needed."
        ),
        color=COLOR_OK,
    )
    embed.add_field(name="SSH command", value=f"```bash\n{ssh_command}\n```", inline=False)
    if web_url:
        embed.add_field(name="Browser", value=f"[Open tmate]({web_url})", inline=True)
    if read_only:
        embed.add_field(name="Read-only", value=f"[Watch live]({read_only})", inline=True)
    return _brand(embed)


def vps_ready_embed(vps: VPS, url: str | None) -> discord.Embed:
    embed = discord.Embed(
        title="✨ Your VPS is fully ready",
        description=(
            f"`{vps.name}` finished booting and the remote tools are installed.\n"
            f"{DIVIDER}"
        ),
        color=COLOR_BRAND,
    )
    embed.add_field(
        name="⚙️ Plan",
        value=f"{_ram(vps)} RAM • {vps.cores} vCPU • {vps.disk} GB disk",
        inline=True,
    )
    embed.add_field(name="🔄 Renewal", value=renewal_text(vps), inline=True)
    if url:
        embed.add_field(name="🔗 Browser terminal", value=f"[Open sshx]({url})", inline=False)
    embed.add_field(
        name="Next steps",
        value="`>manage` for the control panel • `>ssh` for credentials • `>tmate` for a shared SSH session",
        inline=False,
    )
    return _brand(embed)


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------
class LinkView(discord.ui.View):
    """A single link button (no callback, works forever)."""

    def __init__(self, url: str, label: str = "Open terminal") -> None:
        super().__init__(timeout=None)
        self.add_item(discord.ui.Button(label=label, emoji="🌐", url=url))


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9-]", "-", name.lower())


class ManageView(discord.ui.View):
    """The premium control panel: SSHX / SSH / TMATE / START / STOP / RESTART.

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
                "This VPS no longer exists. Run `manage` again.", ephemeral=True
            )
            return False
        if not self.bot.can_manage(interaction.user, vps):
            await interaction.response.send_message(
                "Only the owner of this VPS or a bot admin can use these buttons.", ephemeral=True
            )
            return False
        return True

    async def _refresh(self, interaction: discord.Interaction) -> None:
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            return
        status = await self.bot.docker.status(vps.name)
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

    # ------------------------------------------------------------------ SSHX
    @discord.ui.button(label="SSHX", emoji="🔗", style=discord.ButtonStyle.primary, row=0)
    async def sshx_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This VPS no longer exists.", ephemeral=True)
            return
        try:
            url = await self.bot.docker.start_sshx(vps.name)
        except VPSRuntimeError as exc:
            await interaction.followup.send(embed=error_embed("sshx failed", str(exc)), ephemeral=True)
            return
        await self.bot.store.update(vps.name, sshx_url=url, tools_ready=True)
        embed = sshx_embed(vps, url)
        if interaction.user.id == vps.owner_id:
            if await self._dm(interaction.user, embed):
                await interaction.followup.send("📬 Link sent to your DMs.", ephemeral=True)
            else:
                await interaction.followup.send(
                    embed=error_embed(
                        "DMs are closed",
                        "Enable DMs from this server and press SSHX again. The terminal link is never posted in a channel.",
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

    # ------------------------------------------------------------------- SSH
    @discord.ui.button(label="SSH", emoji="🖥️", style=discord.ButtonStyle.secondary, row=0)
    async def ssh_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This VPS no longer exists.", ephemeral=True)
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

    # ----------------------------------------------------------------- TMATE
    @discord.ui.button(label="TMATE", emoji="🛰️", style=discord.ButtonStyle.primary, row=0)
    async def tmate_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This VPS no longer exists.", ephemeral=True)
            return
        try:
            session = await self.bot.docker.start_tmate(vps.name)
        except VPSRuntimeError as exc:
            await interaction.followup.send(embed=error_embed("tmate failed", str(exc)), ephemeral=True)
            return
        await self.bot.store.update(
            vps.name, tmate_ssh=session.get("ssh"), tmate_web=session.get("web")
        )
        embed = tmate_embed(
            vps, session.get("ssh", ""), session.get("web", ""), session.get("read_only", "")
        )
        if interaction.user.id == vps.owner_id:
            if await self._dm(interaction.user, embed):
                await interaction.followup.send("📬 tmate session sent to your DMs.", ephemeral=True)
            else:
                await interaction.followup.send(
                    embed=error_embed(
                        "DMs are closed",
                        "Enable DMs from this server and press TMATE again.",
                    ),
                    ephemeral=True,
                )
            return
        if await self._dm_owner(vps, embed):
            await interaction.followup.send("📬 Session sent to the owner's DMs.", ephemeral=True)
        else:
            await interaction.followup.send(
                "The owner has DMs closed, so the session could not be delivered.", ephemeral=True
            )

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
            await interaction.followup.send("This VPS no longer exists.", ephemeral=True)
            return
        try:
            await getattr(self.bot.docker, action)(vps.name)
        except VPSRuntimeError as exc:
            await interaction.followup.send(embed=error_embed(f"Could not {action}", str(exc)), ephemeral=True)
            return
        await self._refresh(interaction)
        messages = {
            "start": "▶️ VPS started. Give it about 30 seconds to finish booting.",
            "stop": "⏹️ VPS stopped. The disk stays intact.",
            "restart": "🔄 VPS restarted.",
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


def plan_line(vps: VPS) -> str:
    return f"{_ram(vps)} • {vps.cores} vCPU • {vps.disk} GB"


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
    "credentials_embed",
    "delete_summary",
    "error_embed",
    "info_embed",
    "ok_embed",
    "plan_line",
    "progress_bar",
    "set_brand_icon",
    "sshx_embed",
    "tmate_embed",
    "vps_manage_embed",
    "vps_ready_embed",
]

