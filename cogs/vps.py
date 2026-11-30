"""VPS lifecycle commands: create, manage, ssh, sshx, start, stop, restart."""

from __future__ import annotations

import logging
import secrets
import string
from datetime import timedelta
from typing import Optional

import discord
from discord.ext import commands

from core.checks import is_staff
from core.config import Settings
from core.docker_manager import VPSRuntimeError
from core.store import Store, VPS
from core.ui import (
    ManageView,
    credentials_embed,
    error_embed,
    ok_embed,
    sshx_embed,
    vps_manage_embed,
)
from core.utils import iso, parse_bool, slugify, utcnow

log = logging.getLogger("miracle.vps")


def random_password(length: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def validate_resources(settings: Settings, ram: int, cores: int, disk: int) -> list[str]:
    problems: list[str] = []
    if not settings.ram_min <= ram <= settings.ram_max:
        problems.append(f"RAM must be between **{settings.ram_min}** and **{settings.ram_max}** MB.")
    if not settings.cpu_min <= cores <= settings.cpu_max:
        problems.append(f"Cores must be between **{settings.cpu_min}** and **{settings.cpu_max}**.")
    if not settings.disk_min <= disk <= settings.disk_max:
        problems.append(f"Disk must be between **{settings.disk_min}** and **{settings.disk_max}** GB.")
    return problems


def build_container_name(member: discord.Member, store: Store) -> str:
    base = f"gtx-{slugify(member.display_name)}-{member.id % 10000:04d}"
    name = base
    counter = 1
    while store.get(name) is not None:
        counter += 1
        name = f"{base}-{counter}"
    return name


class VPSCog(commands.Cog):
    """Everything a VPS owner needs."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # ---------------------------------------------------------------- helpers
    async def _resolve_vps(self, ctx: commands.Context, member: Optional[discord.Member]) -> VPS | None:
        target = member or ctx.author
        if member is not None and member.id != ctx.author.id and not self.bot.is_staff(ctx.author):
            await ctx.reply(
                embed=error_embed("Not allowed", "Only staff can target another member's VPS."),
                mention_author=False,
            )
            return None
        vps = self.bot.store.vps_for(target.id)
        if vps is None:
            if target.id == ctx.author.id:
                message = "You don't own a VPS yet. Ask the staff team to deploy one for you."
            else:
                message = f"{target.mention} doesn't own a VPS."
            await ctx.reply(embed=error_embed("No VPS found", message), mention_author=False)
            return None
        return vps

    async def _cleanup_failed(self, name: str, volume: str) -> None:
        try:
            await self.bot.docker.remove(name, volume=volume)
        except VPSRuntimeError:
            log.warning("Could not clean up failed deployment %s", name, exc_info=True)

    async def _dm(self, ctx: commands.Context, target: discord.Member, embed: discord.Embed) -> bool:
        try:
            await target.send(embed=embed)
            return True
        except discord.Forbidden:
            await ctx.reply(
                embed=error_embed(
                    "DM could not be delivered",
                    f"{target.mention} has DMs closed (or has blocked the bot). "
                    "They need to enable **DMs from server members** and try again. "
                    "Credentials are never posted in a channel.",
                ),
                mention_author=False,
            )
            return False

    # ---------------------------------------------------------------- create
    @commands.command(
        name="create",
        aliases=["deploy", "new"],
        usage="@user <RAM> <cores> <disk> <y|n>",
        help="Deploy a new VPS for a member.",
    )
    @is_staff()
    @commands.guild_only()
    @commands.cooldown(2, 90, commands.BucketType.user)
    async def create(
        self,
        ctx: commands.Context,
        member: discord.Member,
        ram: int,
        cores: int,
        disk: int,
        renew: str,
    ) -> None:
        settings = self.bot.settings

        if member.bot:
            await ctx.reply(embed=error_embed("Invalid owner", "Bots can't own a VPS."), mention_author=False)
            return
        try:
            auto_renew = parse_bool(renew)
        except ValueError:
            raise commands.BadArgument("renew must be `y` (auto-renew on) or `n` (auto-renew off).")

        problems = validate_resources(settings, ram, cores, disk)
        if problems:
            await ctx.reply(embed=error_embed("Resource limits", "\n".join(problems)), mention_author=False)
            return

        existing = self.bot.store.vps_for(member.id)
        if existing is not None:
            await ctx.reply(
                embed=error_embed(
                    "Already deployed",
                    f"{member.mention} already owns `{existing.name}`. "
                    f"Use `{ctx.prefix}delete vps {member.mention}` first.",
                ),
                mention_author=False,
            )
            return

        container_name = build_container_name(member, self.bot.store)
        volume = f"{container_name}-data"
        created_at = utcnow()
        expires_at = created_at + timedelta(days=settings.vps_ttl_days)

        vps = VPS(
            name=container_name,
            owner_id=member.id,
            ram=ram,
            cores=cores,
            disk=disk,
            renew=auto_renew,
            root_pass=random_password(20),
            vnc_pass=random_password(8),
            ssh_port=0,
            novnc_port=0,
            web_port=0,
            image=settings.image,
            volume=volume,
            created_at=iso(created_at),
            expires_at=iso(expires_at),
            brand_name=settings.brand_name,
            brand_version=settings.brand_version,
        )

        async with ctx.typing():
            try:
                vps.ssh_port, vps.novnc_port, vps.web_port = await self.bot.docker.allocate_ports()
                await self.bot.docker.create(vps)
            except VPSRuntimeError as exc:
                await self._cleanup_failed(container_name, volume)
                await ctx.reply(embed=error_embed("Deployment failed", str(exc)), mention_author=False)
                return
            except Exception:
                await self._cleanup_failed(container_name, volume)
                log.exception("Unexpected failure while creating %s", container_name)
                await ctx.reply(
                    embed=error_embed("Deployment failed", "Unexpected error. Check the bot logs."),
                    mention_author=False,
                )
                return
            await self.bot.store.add(vps)

        dm_note = f"Credentials were sent to {member.mention}'s DMs."
        try:
            await member.send(embed=credentials_embed(vps, settings))
        except discord.Forbidden:
            dm_note = (
                f"I couldn't DM {member.mention} (DMs closed). "
                f"Use `{ctx.prefix}ssh {member.mention}` once they enable DMs."
            )

        embed = ok_embed("✅ VPS deployed", f"`{vps.name}` is booting for {member.mention}.")
        embed.add_field(name="Owner", value=member.mention, inline=True)
        embed.add_field(
            name="Resources", value=f"**{ram}** MB • **{cores}** vCPU • **{disk}** GB", inline=True
        )
        embed.add_field(
            name="Renewal",
            value="Auto-renew **enabled**" if auto_renew else f"Expires <t:{int(expires_at.timestamp())}:R>",
            inline=True,
        )
        embed.add_field(
            name="Ports",
            value=f"SSH `{vps.ssh_port}` • noVNC `{vps.novnc_port}` • web `{vps.web_port}`",
            inline=True,
        )
        embed.add_field(name="Boot time", value="~30 seconds before SSH answers", inline=True)
        embed.set_footer(text=dm_note)
        await ctx.reply(embed=embed, view=ManageView(self.bot, vps.name), mention_author=False)

    # ---------------------------------------------------------------- manage
    @commands.command(name="manage", aliases=["panel", "control"])
    @commands.guild_only()
    async def manage(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        status = await self.bot.docker.status(vps.name)
        embed = vps_manage_embed(vps, status, self.bot.settings)
        embed.description = (embed.description or "") + "\nUse the buttons below to control this VPS."
        await ctx.reply(embed=embed, view=ManageView(self.bot, vps.name), mention_author=False)

    @commands.command(name="myvps", aliases=["mine", "vpsinfo"])
    @commands.guild_only()
    async def myvps(self, ctx: commands.Context) -> None:
        vps = self.bot.store.vps_for(ctx.author.id)
        if vps is None:
            await ctx.reply(
                embed=error_embed("No VPS found", "You don't own a VPS yet. Ask the staff team to deploy one."),
                mention_author=False,
            )
            return
        status = await self.bot.docker.status(vps.name)
        await ctx.reply(
            embed=vps_manage_embed(vps, status, self.bot.settings),
            view=ManageView(self.bot, vps.name),
            mention_author=False,
        )

    # ------------------------------------------------------------------- ssh
    @commands.command(name="ssh", aliases=["creds", "credentials"])
    @commands.guild_only()
    @commands.cooldown(3, 60, commands.BucketType.user)
    async def ssh(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        target = member or ctx.author
        if await self._dm(ctx, target, credentials_embed(vps, self.bot.settings)):
            await ctx.reply(
                embed=ok_embed("📬 Sent", f"SSH and console credentials were sent to {target.mention}'s DMs."),
                mention_author=False,
            )

    @commands.command(name="sshx", aliases=["share", "terminal"])
    @commands.guild_only()
    @commands.cooldown(2, 60, commands.BucketType.user)
    async def sshx(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        target = member or ctx.author
        async with ctx.typing():
            try:
                url = await self.bot.docker.start_sshx(vps.name)
            except VPSRuntimeError as exc:
                await ctx.reply(embed=error_embed("sshx failed", str(exc)), mention_author=False)
                return
            await self.bot.store.update(vps.name, sshx_url=url)
        if await self._dm(ctx, target, sshx_embed(vps, url)):
            await ctx.reply(
                embed=ok_embed("🔗 sshx ready", f"The browser terminal link was sent to {target.mention}'s DMs."),
                mention_author=False,
            )

    # -------------------------------------------------------------- lifecycle
    async def _lifecycle(self, ctx: commands.Context, member: Optional[discord.Member], action: str) -> None:
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            try:
                await getattr(self.bot.docker, action)(vps.name)
            except VPSRuntimeError as exc:
                await ctx.reply(embed=error_embed(f"Could not {action}", str(exc)), mention_author=False)
                return
        done = {"start": "started", "stop": "stopped", "restart": "restarted"}.get(action, action)
        notes = {
            "start": "Give it ~30 seconds before connecting.",
            "stop": "The disk is kept, so data stays intact.",
            "restart": "It should be reachable again in ~30 seconds.",
        }
        embed = ok_embed(f"✅ VPS {done}", f"`{vps.name}` was {done}. {notes.get(action, '')}")
        await ctx.reply(embed=embed, mention_author=False)

    @commands.command(name="start", aliases=["boot"])
    @commands.guild_only()
    async def start(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        await self._lifecycle(ctx, member, "start")

    @commands.command(name="stop", aliases=["shutdown"])
    @commands.guild_only()
    async def stop(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        await self._lifecycle(ctx, member, "stop")

    @commands.command(name="restart", aliases=["reboot"])
    @commands.guild_only()
    async def restart(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        await self._lifecycle(ctx, member, "restart")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(VPSCog(bot))
