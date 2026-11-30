"""VPS lifecycle commands: create, reinstall, manage, ssh, sshx, tmate, power."""

from __future__ import annotations

import asyncio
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
from core.provisioning import provision_vps
from core.store import Store, VPS
from core.ui import (
    ConfirmView,
    ManageView,
    credentials_embed,
    error_embed,
    info_embed,
    ok_embed,
    plan_line,
    sshx_embed,
    tmate_embed,
    vps_manage_embed,
)
from core.utils import iso, parse_bool, slugify, truncate, utcnow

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
        self._tasks: set[asyncio.Task] = set()

    # ---------------------------------------------------------------- helpers
    def spawn(self, coro) -> None:
        """Run provisioning in the background and keep a reference to it."""
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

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

    def _new_vps(
        self,
        *,
        name: str,
        member: discord.Member,
        ram: int,
        cores: int,
        disk: int,
        renew: bool,
    ) -> VPS:
        settings = self.bot.settings
        created_at = utcnow()
        return VPS(
            name=name,
            owner_id=member.id,
            ram=ram,
            cores=cores,
            disk=disk,
            renew=renew,
            root_pass=random_password(20),
            vnc_pass=random_password(8),
            ssh_port=0,
            novnc_port=0,
            web_port=0,
            image=settings.image,
            volume=f"{name}-data",
            created_at=iso(created_at),
            expires_at=iso(created_at + timedelta(days=settings.vps_ttl_days)),
            brand_name=settings.brand_name,
            brand_version=settings.brand_version,
        )

    async def _boot(self, vps: VPS) -> tuple[bool, str]:
        """Allocate ports + create the container. Returns (ok, error)."""
        try:
            vps.ssh_port, vps.novnc_port, vps.web_port = await self.bot.docker.allocate_ports()
            await self.bot.docker.create(vps)
        except VPSRuntimeError as exc:
            await self._cleanup_failed(vps.name, vps.volume)
            return False, str(exc)
        except Exception:
            await self._cleanup_failed(vps.name, vps.volume)
            log.exception("Unexpected failure while creating %s", vps.name)
            return False, "Unexpected error. Check the bot logs."
        await self.bot.store.add(vps)
        return True, ""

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
                    f"{member.mention} already owns `{existing.name}`.\n"
                    f"Use `{ctx.prefix}reinstall {member.mention}` to wipe and rebuild it, "
                    f"or `{ctx.prefix}delete vps {member.mention}` first.",
                ),
                mention_author=False,
            )
            return

        vps = self._new_vps(
            name=build_container_name(member, self.bot.store),
            member=member,
            ram=ram,
            cores=cores,
            disk=disk,
            renew=auto_renew,
        )

        async with ctx.typing():
            ok, error = await self._boot(vps)
        if not ok:
            await ctx.reply(embed=error_embed("Deployment failed", error), mention_author=False)
            return

        dm_note = f"Credentials were sent to {member.mention}'s DMs."
        try:
            await member.send(embed=credentials_embed(vps, settings))
        except discord.Forbidden:
            dm_note = (
                f"I couldn't DM {member.mention} (DMs closed). "
                f"Use `{ctx.prefix}ssh {member.mention}` once they enable DMs."
            )

        embed = ok_embed("✅ VPS deployed", f"`{vps.name}` is booting for {member.mention}.")
        embed.add_field(name="👤 Owner", value=member.mention, inline=True)
        embed.add_field(name="⚙️ Plan", value=plan_line(vps), inline=True)
        embed.add_field(
            name="🔄 Renewal",
            value="Auto-renew **enabled**" if auto_renew else f"Expires {_when(vps)}",
            inline=True,
        )
        embed.add_field(
            name="🌐 Ports",
            value=f"SSH `{vps.ssh_port}`\nnoVNC `{vps.novnc_port}`\nweb `{vps.web_port}`",
            inline=True,
        )
        embed.add_field(name="⏳ Booting", value="~30 seconds", inline=True)
        embed.add_field(
            name="🛠️ Tools",
            value="sshx + tmate installing in the background",
            inline=True,
        )
        embed.set_footer(text=dm_note)
        await ctx.reply(embed=embed, view=ManageView(self.bot, vps.name), mention_author=False)

        if settings.tools_auto_install:
            self.spawn(provision_vps(self.bot, vps, start_sshx=True, notify=True))

    # ------------------------------------------------------------- reinstall
    @commands.command(name="reinstall", aliases=["rebuild", "reset"])
    @commands.guild_only()
    @is_staff()
    @commands.cooldown(2, 120, commands.BucketType.user)
    async def reinstall(self, ctx: commands.Context, member: discord.Member) -> None:
        """Wipe a VPS and give the same member a brand new one."""
        vps = self.bot.store.vps_for(member.id)
        if vps is None:
            await ctx.reply(
                embed=error_embed("No VPS found", f"{member.mention} doesn't own a VPS."),
                mention_author=False,
            )
            return

        confirm = ConfirmView(ctx.author.id, confirm_label="Reinstall")
        embed = error_embed(
            "♻️ Reinstall this VPS?",
            f"`{vps.name}` will be deleted **with all of its data** and rebuilt from scratch "
            "with new passwords and new ports.\n\n"
            f"**Owner:** {member.mention}\n"
            f"**Plan:** {plan_line(vps)}\n"
            f"**Renewal:** {'auto-renew on' if vps.renew else 'auto-renew off'}\n\n"
            "This cannot be undone.",
        )
        message = await ctx.reply(embed=embed, view=confirm, mention_author=False)
        await confirm.wait()
        if not confirm.value:
            await message.edit(embed=info_embed("Reinstall cancelled"), view=None)
            return

        await message.edit(embed=info_embed("♻️ Reinstalling", f"Rebuilding `{vps.name}`…"), view=None)

        try:
            await self.bot.docker.remove(vps.name, volume=vps.volume)
        except VPSRuntimeError as exc:
            await message.edit(embed=error_embed("Reinstall failed", str(exc)), view=None)
            return

        fresh = self._new_vps(
            name=vps.name,
            member=member,
            ram=vps.ram,
            cores=vps.cores,
            disk=vps.disk,
            renew=vps.renew,
        )
        async with ctx.typing():
            ok, error = await self._boot(fresh)
        if not ok:
            await message.edit(
                embed=error_embed("Reinstall failed", f"{error}\nThe old VPS is already gone."),
                view=None,
            )
            return

        dm_ok = True
        try:
            await member.send(
                embed=info_embed("♻️ Your VPS was reinstalled", f"`{fresh.name}` is fresh and booting.")
            )
            await member.send(embed=credentials_embed(fresh, self.bot.settings))
        except discord.Forbidden:
            dm_ok = False

        embed = ok_embed(
            "♻️ Reinstall finished",
            f"`{fresh.name}` was rebuilt for {member.mention} with new ports and passwords.",
        )
        embed.add_field(name="⚙️ Plan", value=plan_line(fresh), inline=True)
        embed.add_field(
            name="🌐 Ports",
            value=f"SSH `{fresh.ssh_port}` • noVNC `{fresh.novnc_port}` • web `{fresh.web_port}`",
            inline=True,
        )
        embed.add_field(
            name="📬 Credentials",
            value="sent by DM" if dm_ok else "could not be delivered (DMs closed)",
            inline=True,
        )
        await message.edit(embed=embed, view=ManageView(self.bot, fresh.name))

        if self.bot.settings.tools_auto_install:
            self.spawn(provision_vps(self.bot, fresh, start_sshx=True, notify=True))

    # ---------------------------------------------------------------- manage
    @commands.command(name="manage", aliases=["panel", "control"])
    @commands.guild_only()
    async def manage(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        status = await self.bot.docker.status(vps.name)
        embed = vps_manage_embed(vps, status, self.bot.settings)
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
    @commands.cooldown(2, 45, commands.BucketType.user)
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
            await self.bot.store.update(vps.name, sshx_url=url, tools_ready=True)
        if await self._dm(ctx, target, sshx_embed(vps, url)):
            await ctx.reply(
                embed=ok_embed("🔗 sshx ready", f"The browser terminal link was sent to {target.mention}'s DMs."),
                mention_author=False,
            )

    @commands.command(name="tmate", aliases=["shared", "session"])
    @commands.guild_only()
    @commands.cooldown(2, 45, commands.BucketType.user)
    async def tmate(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Start a shared SSH session (tmate) and DM the connection details."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        target = member or ctx.author
        async with ctx.typing():
            try:
                session = await self.bot.docker.start_tmate(vps.name)
            except VPSRuntimeError as exc:
                await ctx.reply(embed=error_embed("tmate failed", str(exc)), mention_author=False)
                return
            await self.bot.store.update(
                vps.name, tmate_ssh=session.get("ssh"), tmate_web=session.get("web")
            )
        embed = tmate_embed(
            vps, session.get("ssh", ""), session.get("web", ""), session.get("read_only", "")
        )
        if await self._dm(ctx, target, embed):
            await ctx.reply(
                embed=ok_embed("🛰️ tmate ready", f"The session details were sent to {target.mention}'s DMs."),
                mention_author=False,
            )

    @commands.command(name="repair", aliases=["fix", "fixsshx", "reinstalltools"])
    @commands.guild_only()
    @is_staff()
    @commands.cooldown(2, 60, commands.BucketType.user)
    async def repair(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Reinstall sshx + tmate inside a VPS (the fix for 'sshx not creating')."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            result = await provision_vps(self.bot, vps, start_sshx=True, notify=False)
        if result.installed and not result.errors:
            embed = ok_embed(
                "🛠️ Tools repaired",
                f"sshx and tmate were reinstalled inside `{vps.name}`.",
            )
            if result.sshx_url:
                embed.add_field(name="sshx link", value=f"[open]({result.sshx_url})", inline=False)
        else:
            lines = result.errors or ["the installer produced no result"]
            embed = error_embed("Repair did not finish", truncate("\n".join(lines), 1500))
        await ctx.reply(embed=embed, mention_author=False)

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


def _when(vps: VPS) -> str:
    expires = vps.expires_dt()
    if expires is None:
        return "unknown"
    return f"<t:{int(expires.timestamp())}:R>"


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(VPSCog(bot))
