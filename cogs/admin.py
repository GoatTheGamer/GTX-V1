"""Staff and owner commands: `>staff help`, staff list, nodes, delete, renew, fleet."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import timedelta
from typing import Optional

import aiohttp
import discord
from discord.ext import commands

from core.checks import is_staff
from core.distros import DISTRO_ORDER, distro_label, get_distro
from core.docker_manager import VPSRuntimeError
from core.emoji import icon
from core.ui import (
    COLOR_ACCENT,
    RULE,
    ConfirmView,
    delete_summary,
    error_embed,
    info_embed,
    ok_embed,
    plan_line,
    progress_bar,
    ram_text,
    set_brand_icon,
    set_brand_name,
    truncate,
)
from core.utils import human_delta, iso, parse_bool, utcnow

log = logging.getLogger("miracle.admin")


def staff_help_embed(prefix: str, settings) -> discord.Embed:
    embed = discord.Embed(
        title=f"{icon('crown')} Staff commands",
        description=(
            f"Everything staff can do, with prefix `{prefix}`.\n"
            f"{RULE}\n"
            f"-# members see only their own machine"
        ),
        color=COLOR_ACCENT,
    )
    embed.add_field(
        name=f"{icon('rocket')} Machines",
        value=(
            f"`{prefix}create @user` - deploy the standard machine (pick OS + node)\n"
            f"`{prefix}create @user <ram> <cpu> <disk>` - deploy with a custom size\n"
            f"`{prefix}spec @user <ram> <cpu> <disk>` - resize an existing machine\n"
            f"`{prefix}reinstall @user` - wipe it and rebuild with a new password\n"
            f"`{prefix}delete vps @user|name|all` - delete machines\n"
            f"`{prefix}stop [@user]` - power off, disk kept\n"
            f"`{prefix}vpslist` - every machine with live state\n"
            f"`{prefix}logs [@user]` - last container output\n"
            f"`{prefix}logs all` - the main bot log + the whole fleet\n"
            f"`{prefix}doctor` - self-check: Incus, storage, networking, nodes"
        ),
        inline=False,
    )
    embed.add_field(
        name=f"{icon('refresh')} Renewals",
        value=f"`{prefix}renew @user <y|n>` - toggle auto-renew and reset the timer",
        inline=False,
    )
    embed.add_field(
        name=f"{icon('shield')} Protection",
        value=(
            f"`{prefix}staff suspend @user` - freeze a machine immediately\n"
            f"`{prefix}staff resume @user` - unfreeze it"
        ),
        inline=False,
    )
    embed.add_field(
        name=f"{icon('gear')} Defaults",
        value=(
            f"`{prefix}default hostname <name>` - hostname every new machine gets\n"
            f"`{prefix}default hostname reset` - back to the generated name"
        ),
        inline=False,
    )
    embed.add_field(
        name=f"{icon('node')} Fleet",
        value=(
            f"`{prefix}nodes` - nodes, their Incus version and machine counts\n"
            f"`{prefix}stats` - engine status\n"
            f"`{prefix}images` - configured OS images"
        ),
        inline=False,
    )
    embed.add_field(
        name=f"{icon('crown')} Owner only",
        value=(
            f"`{prefix}staff add @user` - grant staff access\n"
            f"`{prefix}staff remove @user` - revoke it\n"
            f"`{prefix}staff list` - who is on staff"
        ),
        inline=False,
    )
    embed.add_field(
        name="Standard specification",
        value=(
            f"**{settings.spec_line}** unless a size is given · no SSH, no VNC, sshx only\n"
            "-# members can own any number of machines · `spec` resizes without losing the disk"
        ),
        inline=False,
    )
    return embed


class Admin(commands.Cog):
    """Administration commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # ------------------------------------------------------------------ staff
    @commands.group(name="staff", aliases=["admin"], invoke_without_command=True)
    @commands.guild_only()
    @is_staff()
    async def staff_group(self, ctx: commands.Context) -> None:
        await ctx.reply(
            embed=staff_help_embed(ctx.prefix or ">", self.bot.settings), mention_author=False
        )

    @staff_group.command(name="help")
    @commands.guild_only()
    @is_staff()
    async def staff_help(self, ctx: commands.Context) -> None:
        """Every staff command, in one page."""
        await ctx.reply(
            embed=staff_help_embed(ctx.prefix or ">", self.bot.settings), mention_author=False
        )

    @staff_group.command(name="list")
    @commands.guild_only()
    @is_staff()
    async def staff_list(self, ctx: commands.Context) -> None:
        await self._show_admins(ctx)

    @staff_group.command(name="add")
    @commands.guild_only()
    @commands.is_owner()
    async def staff_add(self, ctx: commands.Context, member: discord.Member) -> None:
        if member.bot:
            await ctx.reply(
                embed=error_embed("Invalid member", "Bots can't be on staff."), mention_author=False
            )
            return
        if member.id == self.bot.settings.owner_id:
            await ctx.reply(
                embed=info_embed("Already in charge", "That's you - the owner always has full access."),
                mention_author=False,
            )
            return
        if await self.bot.store.add_admin(member.id):
            await ctx.reply(
                embed=ok_embed("Staff added", f"{member.mention} can now deploy and manage machines."),
                mention_author=False,
            )
        else:
            await ctx.reply(
                embed=info_embed("Already staff", f"{member.mention} is already on the list."),
                mention_author=False,
            )

    @staff_group.command(name="remove")
    @commands.guild_only()
    @commands.is_owner()
    async def staff_remove(self, ctx: commands.Context, member: discord.Member) -> None:
        if await self.bot.store.remove_admin(member.id):
            await ctx.reply(
                embed=ok_embed("Staff removed", f"{member.mention} no longer has staff access."),
                mention_author=False,
            )
        else:
            await ctx.reply(
                embed=info_embed("Not on staff", f"{member.mention} wasn't on the staff list."),
                mention_author=False,
            )

    @staff_group.command(name="suspend")
    @commands.guild_only()
    @is_staff()
    async def staff_suspend(self, ctx: commands.Context, member: discord.Member) -> None:
        owned = self.bot.store.vps_all_for(member.id)
        if not owned:
            await ctx.reply(
                embed=error_embed("No machine", f"{member.mention} doesn't own a machine."),
                mention_author=False,
            )
            return
        done: list[str] = []
        failed: list[str] = []
        for vps in owned:
            try:
                await self.bot.docker.suspend(vps)
            except VPSRuntimeError as exc:
                failed.append(f"`{vps.name}`: {exc}")
                continue
            await self.bot.store.update(
                vps.name,
                state="suspended",
                suspend_reason=f"suspended by staff ({ctx.author})",
                suspended_at=iso(utcnow()),
            )
            done.append(vps.name)
        lines = [f"{icon('suspended')} `{name}` frozen" for name in done]
        lines += [f"{icon('error')} {line}" for line in failed]
        await ctx.reply(
            embed=ok_embed(
                "Machines suspended" if done else "Could not suspend",
                "\n".join(lines) or "Nothing changed.",
            ),
            mention_author=False,
        )

    @staff_group.command(name="resume")
    @commands.guild_only()
    @is_staff()
    async def staff_resume(self, ctx: commands.Context, member: discord.Member) -> None:
        owned = self.bot.store.vps_all_for(member.id)
        if not owned:
            await ctx.reply(
                embed=error_embed("No machine", f"{member.mention} doesn't own a machine."),
                mention_author=False,
            )
            return
        done: list[str] = []
        failed: list[str] = []
        for vps in owned:
            try:
                await self.bot.docker.resume(vps)
            except VPSRuntimeError as exc:
                failed.append(f"`{vps.name}`: {exc}")
                continue
            await self.bot.store.update(
                vps.name, state="running", suspend_reason="", suspended_at=None
            )
            self.bot.schedule_recovery(vps.name)
            done.append(vps.name)
        lines = [f"{icon('running')} `{name}` running" for name in done]
        lines += [f"{icon('error')} {line}" for line in failed]
        await ctx.reply(
            embed=ok_embed(
                "Machines resumed" if done else "Could not resume",
                "\n".join(lines) or "Nothing changed.",
            ),
            mention_author=False,
        )

    async def _show_admins(self, ctx: commands.Context) -> None:
        admins = self.bot.store.admins()
        lines = [f"{icon('crown')} <@{self.bot.settings.owner_id}> - owner (always has access)"]
        if admins:
            lines += [f"{icon('shield')} <@{user_id}>" for user_id in admins]
        else:
            lines.append(f"No extra staff yet. Add one with `{ctx.prefix}staff add @user`.")
        await ctx.reply(
            embed=info_embed("Staff list", truncate("\n".join(lines), 2000)), mention_author=False
        )

    # ------------------------------------------------------------------ nodes
    @commands.command(name="nodes", aliases=["hosts"])
    @commands.guild_only()
    @is_staff()
    async def nodes(self, ctx: commands.Context) -> None:
        """Every node the bot can deploy on."""
        async with ctx.typing():
            rows = await self.bot.docker.node_report()
        embed = info_embed(
            f"{icon('node')} Nodes",
            "This build uses the local Incus daemon and bridge.",
        )
        for row in rows:
            mine = self.bot.store.on_node(str(row["name"]))
            embed.add_field(
                name=f"{icon('ok') if row['online'] else icon('error')} {row['label']}",
                value=(
                    f"id `{row['name']}`\n"
                    f"endpoint `{row['endpoint']}`\n"
                    f"Incus `{row['version']}`\n"
                    f"**{len(mine)}** machine(s) here"
                ),
                inline=True,
            )
        await ctx.reply(embed=embed, mention_author=False)

    # ----------------------------------------------------------------- delete
    @commands.group(name="delete", aliases=["destroy"], invoke_without_command=True)
    @commands.guild_only()
    @is_staff()
    async def delete_group(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        if target is None:
            await ctx.reply(
                embed=info_embed(
                    "Delete a machine",
                    f"`{ctx.prefix}delete vps @user` - delete every machine that member owns\n"
                    f"`{ctx.prefix}delete vps MIRACLE123456` - delete one machine by name\n"
                    f"`{ctx.prefix}delete vps all` - delete every machine (asks to confirm)",
                ),
                mention_author=False,
            )
            return
        await self._delete_target(ctx, target)

    @delete_group.command(name="vps")
    @commands.guild_only()
    @is_staff()
    async def delete_vps(self, ctx: commands.Context, target: str) -> None:
        await self._delete_target(ctx, target)

    async def _delete_target(self, ctx: commands.Context, raw: str) -> None:
        target = raw.strip()
        if target.lower() in {"all", "*", "everything"}:
            vps_list = self.bot.store.all()
            label = "**every machine**"
        else:
            named = self.bot.store.get(target)
            if named is not None:
                vps_list = [named]
                label = f"`{named.name}`"
            else:
                try:
                    member = await commands.MemberConverter().convert(ctx, target)
                except commands.BadArgument:
                    await ctx.reply(
                        embed=error_embed(
                            "Unknown target",
                            "Use a machine name, a member mention/ID, or `all`.",
                        ),
                        mention_author=False,
                    )
                    return
                vps_list = self.bot.store.vps_all_for(member.id)
                label = f"{member.mention}'s **{len(vps_list)}** machine(s)"

        if not vps_list:
            await ctx.reply(
                embed=error_embed("Nothing to delete", "No matching machine was found."),
                mention_author=False,
            )
            return

        confirm = ConfirmView(ctx.author.id, confirm_label="Delete")
        embed = error_embed(
            f"{icon('warn')} Confirm deletion",
            f"This deletes {label} together with its disk. It cannot be undone.\n\n"
            f"{delete_summary(vps_list)}",
        )
        message = await ctx.reply(embed=embed, view=confirm, mention_author=False)
        await confirm.wait()
        if not confirm.value:
            try:
                await message.edit(embed=info_embed("Deletion cancelled"), view=None)
            except discord.HTTPException:
                pass
            return

        removed: list[str] = []
        failed: list[str] = []
        for vps in vps_list:
            for session in vps.live_sessions:
                await self.bot.docker.stop_session(vps, session.pid)
            try:
                await self.bot.docker.delete(vps)
            except VPSRuntimeError as exc:
                failed.append(f"`{vps.name}`: {exc}")
                continue
            await self.bot.store.remove(vps.name)
            removed.append(vps.name)
            try:
                owner = self.bot.get_user(vps.owner_id) or await self.bot.fetch_user(vps.owner_id)
                await owner.send(
                    embed=info_embed(
                        "Your machine was deleted",
                        f"`{vps.name}` was removed by staff. Contact them if you need a new one.",
                    )
                )
            except (discord.HTTPException, AttributeError):
                pass

        description = ""
        if removed:
            description += "**Deleted:**\n" + "\n".join(f"- `{name}`" for name in removed)
        if failed:
            description += ("\n\n" if description else "") + "**Failed:**\n" + "\n".join(
                f"- {line}" for line in failed
            )
        embed = ok_embed("Deletion finished", truncate(description, 2000) or "Nothing was deleted.")
        try:
            await message.edit(embed=embed, view=None)
        except discord.HTTPException:
            await ctx.reply(embed=embed, mention_author=False)

    # ------------------------------------------------------------------ renew
    @commands.command(name="renew")
    @commands.guild_only()
    @is_staff()
    async def renew(self, ctx: commands.Context, member: discord.Member, flag: str) -> None:
        owned = self.bot.store.vps_all_for(member.id)
        if not owned:
            await ctx.reply(
                embed=error_embed("No machine found", f"{member.mention} doesn't own a machine."),
                mention_author=False,
            )
            return
        try:
            value = parse_bool(flag)
        except ValueError:
            raise commands.BadArgument("renew must be `y` (auto-renew on) or `n` (auto-renew off).")

        expires_at = utcnow() + timedelta(days=self.bot.settings.vps_ttl_days)
        for vps in owned:
            await self.bot.store.update(vps.name, renew=value, expires_at=iso(expires_at))
        label = "**every machine they own**" if len(owned) > 1 else f"`{owned[0].name}`"
        embed = ok_embed(
            "Renewal updated",
            f"{label} now has auto-renew **{'enabled' if value else 'disabled'}**.\n"
            f"Expiry reset to <t:{int(expires_at.timestamp())}:R>.",
        )
        await ctx.reply(embed=embed, mention_author=False)
        try:
            owner = self.bot.get_user(member.id) or await self.bot.fetch_user(member.id)
            await owner.send(embed=embed)
        except (discord.HTTPException, AttributeError):
            pass

    # ------------------------------------------------------------------- list
    @commands.command(name="vpslist", aliases=["servers", "fleet", "list"])
    @commands.guild_only()
    @is_staff()
    async def vpslist(self, ctx: commands.Context) -> None:
        vps_list = self.bot.store.all()
        if not vps_list:
            await ctx.reply(
                embed=info_embed("No machines yet", f"Deploy the first one with `{ctx.prefix}create`."),
                mention_author=False,
            )
            return

        lines: list[str] = []
        for vps in sorted(vps_list, key=lambda item: item.created_at):
            state = await self.bot.docker.probe(vps)
            style = {
                "running": icon("running"),
                "suspended": icon("suspended"),
                "shutdown": icon("off"),
            }.get(state.runstate, icon("unknown"))
            if vps.is_suspended:
                style = icon("suspended")
            renew = (
                "auto-renew"
                if vps.renew
                else (
                    f"expires <t:{int(vps.expires_dt().timestamp())}:R>"
                    if vps.expires_dt()
                    else "unknown"
                )
            )
            lines.append(
                f"{style} `{vps.name}` - <@{vps.owner_id}> · {distro_label(vps.distro)} · "
                f"{plan_line(vps)} · {vps.node} · {len(vps.live_sessions)} term(s) · {renew}"
            )
        await ctx.reply(
            embed=info_embed(
                f"{icon('laptop')} {len(vps_list)} machine(s) deployed",
                truncate("\n".join(lines), 3900),
            ),
            mention_author=False,
        )

    # ------------------------------------------------------------------ stats
    @commands.command(name="stats", aliases=["engine", "sysinfo"])
    @commands.guild_only()
    @is_staff()
    async def stats(self, ctx: commands.Context) -> None:
        try:
            info = await self.bot.docker.info()
        except VPSRuntimeError as exc:
            await ctx.reply(embed=error_embed("Engine unavailable", str(exc)), mention_author=False)
            return

        counts = self.bot.store.counts()
        total = sum(counts.values())
        embed = info_embed(
            f"{icon('chart')} Engine status",
            "Only what the bot manages - host hardware stays private.",
        )
        embed.add_field(name="Incus", value=f"`{info['version']}`", inline=True)
        embed.add_field(
            name="Virtualization",
            value="Incus system containers (no Docker/KVM)",
            inline=True,
        )
        embed.add_field(name="Containers", value=f"**{info['running']}** live", inline=True)
        embed.add_field(
            name="Fleet",
            value=(
                f"{icon('running')} {counts.get('running', 0)} running\n"
                f"{icon('suspended')} {counts.get('suspended', 0)} suspended\n"
                f"{icon('unknown')} {counts.get('off', 0)} off\n"
                f"`{progress_bar(counts.get('running', 0), total or 1)}`"
            ),
            inline=True,
        )
        embed.add_field(
            name="Guards",
            value=(
                f"exit detector **{'on' if self.bot.settings.suspend_on_exit else 'off'}**\n"
            f"{ok} web panel removed; SSHX access only",
            ),
            inline=True,
        )
        embed.add_field(name="Standard spec", value=self.bot.settings.spec_line, inline=True)
        embed.add_field(
            name="Sessions",
            value=(
                f"**{sum(len(v.live_sessions) for v in self.bot.store.all())}** open · "
                + ("unlimited" if not self.bot.settings.sshx_max_sessions else str(self.bot.settings.sshx_max_sessions) + " max")
            ),
            inline=True,
        )
        embed.add_field(
            name="Bot uptime",
            value=human_delta(discord.utils.utcnow() - self.bot.started_at),
            inline=True,
        )
        await ctx.reply(embed=embed, mention_author=False)

    # ----------------------------------------------------------------- doctor
    @commands.command(name="doctor", aliases=["selfcheck", "checkup"])
    @commands.guild_only()
    @is_staff()
    async def doctor(self, ctx: commands.Context) -> None:
        """Every reason a deployment could fail, on one page."""
        async with ctx.typing():
            problems = await self.bot.docker.diagnose()
            info = await self.bot.docker.info()
            nodes = await self.bot.docker.node_report()
            images = await self.bot.docker.image_status()

        settings = self.bot.settings
        ok, warn = icon("ok"), icon("warn")
        built = sum(1 for value in images.values() if value)
        lines = [
            f"{ok if info['version'] != 'unavailable' else warn} Incus `{info['version']}`",
            f"{ok} Docker and KVM are not used; Incus containers share the host kernel",
            f"{ok} Debian/Ubuntu images are pulled by Incus on first VPS creation",
            f"{ok} web panel removed; SSHX access only",
            f"{ok} sshx sessions per machine: **unlimited**"
            if not settings.sshx_max_sessions
            else f"{warn} sshx sessions capped at **{settings.sshx_max_sessions}**",
            f"{ok} default spec **{settings.spec_line}**",
        ]
        embed = info_embed(
            f"{icon('brain')} Self-check",
            f"Run this before blaming the code: it shows exactly what is missing.\n"
            f"{RULE}\n" + "\n".join(lines),
        )
        if problems:
            embed.add_field(
                name="Engine problems",
                value=truncate("\n".join(f"{warn} {line}" for line in problems), 1200),
                inline=False,
            )
        else:
            embed.add_field(name="Engine problems", value=f"{ok} none", inline=False)
        embed.add_field(
            name="Nodes",
            value=truncate(
                "\n".join(
                    f"{icon('node')} `{row['name']}` · "
                    + (f"Incus `{row['version']}`" if row["online"] else "unreachable")
                    for row in nodes
                ),
                800,
            ),
            inline=False,
        )
        embed.set_footer(text="fix what is red, then >create @user again")
        await ctx.reply(embed=embed, mention_author=False)

    # ----------------------------------------------------------------- images
    @commands.command(name="images", aliases=["os", "distros"])
    @commands.guild_only()
    @is_staff()
    async def images(self, ctx: commands.Context) -> None:
        """Which OS images are configured, and whether they are pulled."""
        status = await self.bot.docker.image_status()
        lines = []
        for key in DISTRO_ORDER:
            distro = get_distro(key)
            mark = icon("ok") if status.get(key) else icon("hourglass")
            candidates = self.bot.settings.candidate_images(key)
            extra = f" (+{len(candidates) - 1} fallback)" if len(candidates) > 1 else ""
            lines.append(
                f"{mark} {distro.label} · Incus image · {ram_text(self.bot.settings.vps_ram)}"
            )
        embed = info_embed(
            f"{icon('puzzle')} Operating system images",
            truncate("\n".join(lines), 2000)
            + "\n\n-# Incus downloads the selected Debian/Ubuntu image on first launch",
        )
        await ctx.reply(embed=embed, mention_author=False)


    # --------------------------------------------------------------- branding
    @commands.command(name="botname")
    @commands.guild_only()
    async def botname(self, ctx: commands.Context, *, name: str = "") -> None:
        """Set the Discord bot username and embed brand name (owner only)."""
        if ctx.author.id != self.bot.settings.owner_id:
            await ctx.reply(embed=error_embed("Owner only", "Only the configured bot owner can change branding."), mention_author=False)
            return
        name = name.strip()
        if not name or len(name) > 32:
            await ctx.reply(embed=error_embed("Invalid name", f"Usage: `{ctx.prefix}botname <name>` (1–32 characters)."), mention_author=False)
            return
        try:
            if self.bot.user is None:
                raise RuntimeError("Bot user is not ready yet.")
            await self.bot.user.edit(username=name)
            await self.bot.store.meta_set("brand_name", name)
            set_brand_name(name)
        except (discord.HTTPException, RuntimeError) as exc:
            await ctx.reply(embed=error_embed("Could not change bot name", str(exc)[:900]), mention_author=False)
            return
        await ctx.reply(embed=ok_embed("Bot name updated", f"Brand name set to **{name}**. Discord may rate-limit username changes."), mention_author=False)

    @commands.command(name="botlogo")
    @commands.guild_only()
    async def botlogo(self, ctx: commands.Context, url: str = "") -> None:
        """Set the Discord bot avatar and embed logo from an image URL (owner only)."""
        if ctx.author.id != self.bot.settings.owner_id:
            await ctx.reply(embed=error_embed("Owner only", "Only the configured bot owner can change branding."), mention_author=False)
            return
        url = url.strip()
        if not url.startswith(("https://", "http://")):
            await ctx.reply(embed=error_embed("Invalid URL", f"Usage: `{ctx.prefix}botlogo <image-url>`"), mention_author=False)
            return
        try:
            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, allow_redirects=True) as response:
                    if response.status != 200:
                        raise ValueError(f"Image URL returned HTTP {response.status}.")
                    if not response.headers.get("Content-Type", "").lower().startswith("image/"):
                        raise ValueError("The URL must return an image.")
                    data = await response.content.read(8 * 1024 * 1024 + 1)
                    if len(data) > 8 * 1024 * 1024:
                        raise ValueError("Image must be 8 MB or smaller.")
            if self.bot.user is None:
                raise RuntimeError("Bot user is not ready yet.")
            await self.bot.user.edit(avatar=data)
            await self.bot.store.meta_set("brand_logo", url)
            set_brand_icon(url)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, discord.HTTPException, RuntimeError) as exc:
            await ctx.reply(embed=error_embed("Could not change bot logo", str(exc)[:900]), mention_author=False)
            return
        await ctx.reply(embed=ok_embed("Bot logo updated", "The bot avatar and embed logo have been updated."), mention_author=False)

    # --------------------------------------------------------------- defaults
    @commands.group(name="default", aliases=["defaults"], invoke_without_command=True)
    @commands.guild_only()
    @is_staff()
    async def default_group(self, ctx: commands.Context) -> None:
        """Show what every new machine starts with."""
        settings = self.bot.settings
        host = self.bot.default_hostname() or "generated (MIRACLE123456)"
        await ctx.reply(
            embed=info_embed(
                f"{icon('gear')} Defaults",
                f"**Hostname** `{host}`\n"
                f"**Spec** {settings.spec_line}\n"
                f"**OS** {distro_label(settings.default_distro)}\n"
                f"{RULE}\n"
                f"`{ctx.prefix}default hostname <name>` - hostname for new machines\n"
                f"`{ctx.prefix}default hostname reset` - go back to generated names\n"
                f"`{ctx.prefix}botname <name>` / `{ctx.prefix}botlogo <url>` - change bot branding",
            ),
            mention_author=False,
        )

    @default_group.command(name="hostname", aliases=["host", "name"])
    @commands.guild_only()
    @is_staff()
    async def default_hostname(self, ctx: commands.Context, *, value: str = "") -> None:
        """Set the hostname every new machine gets: `>default hostname vps-node`."""
        raw = (value or "").strip().strip("`\"'")
        if not raw:
            await ctx.reply(
                embed=info_embed(
                    f"{icon('gear')} Default hostname",
                    f"Current: `{self.bot.default_hostname() or 'generated'}`\n"
                    f"Use `{ctx.prefix}default hostname vps-node` to change it, or "
                    f"`{ctx.prefix}default hostname reset`.",
                ),
                mention_author=False,
            )
            return

        if raw.lower() in {"reset", "clear", "none", "off", "auto", "default"}:
            await self.bot.store.meta_set("default_hostname", None)
            await ctx.reply(
                embed=ok_embed(
                    "Default hostname cleared",
                    "New machines get their generated name again (`MIRACLE123456`).",
                ),
                mention_author=False,
            )
            return

        name = raw.lower()
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", name):
            await ctx.reply(
                embed=error_embed(
                    "Invalid hostname",
                    "Use letters, digits and dashes only (max 63 characters), "
                    "for example `vps-node` or `debian01`.",
                ),
                mention_author=False,
            )
            return

        await self.bot.store.meta_set("default_hostname", name)

        # Apply it to the machines that already exist too, so "the default vps"
        # really changes instead of only future ones.
        renamed: list[str] = []
        for vps in self.bot.store.all():
            await self.bot.store.update(vps.name, hostname=name)
            fresh = self.bot.store.get(vps.name) or vps
            if fresh.state != "running" or fresh.is_suspended:
                continue
            try:
                if await self.bot.docker.set_identity(fresh):
                    renamed.append(fresh.name)
                await self.bot.docker.install_banner(fresh)
            except VPSRuntimeError:
                log.info("Could not rename %s", fresh.name, exc_info=True)

        embed = ok_embed(
            f"{icon('ok')} Default hostname set",
            f"New machines boot as **`{name}`**.\n"
            + (
                f"Renamed live: " + ", ".join(f"`{item}`" for item in renamed)
                if renamed
                else "No running machine needed a rename."
            )
            + f"\n-# prompt becomes `root@{name}:~#`",
        )
        await ctx.reply(embed=embed, mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Admin(bot))
