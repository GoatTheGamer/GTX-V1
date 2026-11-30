"""Embeds and interactive views shared by the commands."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

import discord

from core.docker_manager import VPSRuntimeError
from core.store import VPS
from core.utils import truncate

if TYPE_CHECKING:  # pragma: no cover
    from core.config import Settings
    from bot import MiracleVM

COLOR_BRAND = 0x5865F2
COLOR_OK = 0x57F287
COLOR_WARN = 0xFEE75C
COLOR_ERROR = 0xED4245
COLOR_IDLE = 0x99AAB5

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


def ok_embed(title: str, description: str | None = None) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=COLOR_OK)
    embed.set_footer(text="Miracle VM1")
    return embed


def error_embed(title: str, description: str | None = None) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=COLOR_ERROR)
    embed.set_footer(text="Miracle VM1")
    return embed


def info_embed(title: str, description: str | None = None) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=COLOR_BRAND)
    embed.set_footer(text="Miracle VM1")
    return embed


def _timestamp(value: Optional[datetime], style: str = "R") -> str:
    if value is None:
        return "unknown"
    return f"<t:{int(value.timestamp())}:{style}>"


def renewal_text(vps: VPS) -> str:
    expires = vps.expires_dt()
    if vps.renew:
        return f"Auto-renew **enabled**\nnext check {_timestamp(expires)}"
    if expires is None:
        return "Auto-renew **disabled**"
    suffix = " (expired)" if vps.is_expired() else ""
    return f"Auto-renew **disabled**\nexpires {_timestamp(expires)}{suffix}"


def vps_manage_embed(vps: VPS, status: str, settings: "Settings") -> discord.Embed:
    icon = STATUS_ICONS.get(status, "⚪")
    color = COLOR_OK if status == "running" else COLOR_WARN if status in {"created", "restarting"} else COLOR_ERROR
    embed = discord.Embed(
        title=f"{icon} {vps.name}",
        description=f"Control panel for {vps.brand_name} {vps.brand_version} • status **{status}**",
        color=color,
    )
    embed.add_field(name="Owner", value=f"<@{vps.owner_id}>", inline=True)
    embed.add_field(
        name="Resources",
        value=f"**{vps.ram}** MB RAM\n**{vps.cores}** vCPU\n**{vps.disk}** GB disk",
        inline=True,
    )
    embed.add_field(name="Renewal", value=renewal_text(vps), inline=True)
    embed.add_field(
        name="Ports",
        value=f"SSH `{vps.ssh_port}`\nnoVNC `{vps.novnc_port}`\nweb `{vps.web_port}`",
        inline=True,
    )
    embed.add_field(name="Image", value=f"`{vps.image}`", inline=True)
    embed.add_field(name="Created", value=_timestamp(vps.created_dt()), inline=True)
    embed.add_field(
        name="Quick connect",
        value=f"`ssh -p {vps.ssh_port} root@{settings.display_host}`",
        inline=False,
    )
    if vps.sshx_url:
        embed.add_field(name="Last sshx link", value=f"[open]({vps.sshx_url})", inline=False)
    embed.set_footer(text=f"Miracle VM1 • volume {vps.volume}")
    return embed


def credentials_embed(vps: VPS, settings: "Settings") -> discord.Embed:
    embed = discord.Embed(
        title="🔐 Your VPS credentials",
        description="Keep this message private. Change the password after your first login.",
        color=COLOR_BRAND,
    )
    embed.add_field(name="Name", value=f"`{vps.name}`", inline=False)
    embed.add_field(name="Host", value=f"`{settings.display_host}`", inline=False)
    embed.add_field(
        name="SSH",
        value=f"```ssh -p {vps.ssh_port} root@{settings.display_host}```",
        inline=False,
    )
    embed.add_field(
        name="Credentials",
        value=f"```\nuser: root\npassword: {vps.root_pass}\n```",
        inline=False,
    )
    embed.add_field(name="noVNC", value=f"`{settings.display_host}:{vps.novnc_port}`", inline=True)
    embed.add_field(
        name="Web console",
        value=f"`http://{settings.display_host}:{vps.web_port}/`",
        inline=True,
    )
    embed.add_field(name="VNC password", value=f"`{vps.vnc_pass}`", inline=True)
    embed.add_field(
        name="Resources",
        value=f"{vps.ram} MB RAM • {vps.cores} vCPU • {vps.disk} GB disk",
        inline=False,
    )
    embed.set_footer(text="Miracle VM1")
    return embed


def sshx_embed(vps: VPS, url: str) -> discord.Embed:
    embed = discord.Embed(
        title="🔗 sshx session ready",
        description=(
            f"Browser terminal for **{vps.name}**. Anyone with this link can use that shell, "
            "so do not share it publicly."
        ),
        color=COLOR_OK,
    )
    embed.add_field(name="Link", value=f"[{url}]({url})", inline=False)
    embed.add_field(name="Note", value="The link stays alive while sshx runs inside the VPS.", inline=False)
    embed.set_footer(text="Miracle VM1")
    return embed


class ManageView(discord.ui.View):
    """The button panel created by `manage`."""

    def __init__(self, bot: "MiracleVM", vps_name: str, *, timeout: float | None = 900) -> None:
        super().__init__(timeout=timeout)
        self.bot = bot
        self.vps_name = vps_name

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.response.send_message(
                "This VPS no longer exists. Run the manage command again.", ephemeral=True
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

    async def _dm_owner(self, vps: VPS, embed: discord.Embed) -> bool:
        owner = self.bot.get_user(vps.owner_id)
        if owner is None:
            try:
                owner = await self.bot.fetch_user(vps.owner_id)
            except discord.HTTPException:
                return False
        try:
            await owner.send(embed=embed)
            return True
        except discord.Forbidden:
            return False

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
        await self.bot.store.update(vps.name, sshx_url=url)
        embed = sshx_embed(vps, url)
        if interaction.user.id == vps.owner_id:
            try:
                await interaction.user.send(embed=embed)
                await interaction.followup.send("📬 Link sent to your DMs.", ephemeral=True)
            except discord.Forbidden:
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

    @discord.ui.button(label="SSH", emoji="🖥️", style=discord.ButtonStyle.secondary, row=0)
    async def ssh_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        vps = self.bot.store.get(self.vps_name)
        if vps is None:
            await interaction.followup.send("This VPS no longer exists.", ephemeral=True)
            return
        embed = credentials_embed(vps, self.bot.settings)
        target = interaction.user
        try:
            await target.send(embed=embed)
        except discord.Forbidden:
            await interaction.followup.send(
                embed=error_embed(
                    "DMs are closed",
                    "Enable DMs from this server and press SSH again. Credentials are never posted in a channel.",
                ),
                ephemeral=True,
            )
            return
        note = "📬 Credentials sent to your DMs."
        if target.id != vps.owner_id:
            note = "📬 Credentials sent to your DMs (you are staff, so this is allowed)."
        await interaction.followup.send(note, ephemeral=True)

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

    def __init__(self, author_id: int, *, timeout: float = 90) -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.value: bool | None = None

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

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.value = False
        self._finish()
        await interaction.response.edit_message(view=self)


def delete_summary(vps_list: list[VPS], settings: "Settings") -> str:
    if not vps_list:
        return "Nothing to delete."
    lines = [f"• `{vps.name}` — <@{vps.owner_id}> ({vps.ram} MB / {vps.cores} vCPU / {vps.disk} GB)" for vps in vps_list]
    text = "\n".join(lines)
    return truncate(text, 1800)
