"""Staff and owner commands: staff list, delete, renew, fleet, engine, images."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

import discord
from discord.ext import commands

from core.checks import is_staff
from core.distros import DISTRO_ORDER, distro_label, get_distro
from core.docker_manager import VPSRuntimeError
from core.ui import (
    ConfirmView,
    delete_summary,
    error_embed,
    info_embed,
    ok_embed,
    plan_line,
    progress_bar,
)
from core.utils import human_delta, iso, parse_bool, truncate, utcnow

log = logging.getLogger("miracle.admin")


class Admin(commands.Cog):
    """Administration commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # ------------------------------------------------------------------ staff
    @commands.group(name="admin", invoke_without_command=True)
    @commands.guild_only()
    @commands.is_owner()
    async def admin_group(self, ctx: commands.Context) -> None:
        await self._show_admins(ctx)

    @admin_group.command(name="add")
    @commands.guild_only()
    @commands.is_owner()
    async def admin_add(self, ctx: commands.Context, member: discord.Member) -> None:
        if member.bot:
            await ctx.reply(
                embed=error_embed("Invalid member", "Bots can't be bot admins."), mention_author=False
            )
            return
        if member.id == self.bot.settings.owner_id:
            await ctx.reply(
                embed=info_embed("Already in charge", "That's you — the owner always has full access."),
                mention_author=False,
            )
            return
        if await self.bot.store.add_admin(member.id):
            await ctx.reply(
                embed=ok_embed("Admin added", f"{member.mention} can now deploy and manage machines."),
                mention_author=False,
            )
        else:
            await ctx.reply(
                embed=info_embed("Already an admin", f"{member.mention} is already on staff."),
                mention_author=False,
            )

    @admin_group.command(name="remove")
    @commands.guild_only()
    @commands.is_owner()
    async def admin_remove(self, ctx: commands.Context, member: discord.Member) -> None:
        if await self.bot.store.remove_admin(member.id):
            await ctx.reply(
                embed=ok_embed("Admin removed", f"{member.mention} no longer has staff access."),
                mention_author=False,
            )
        else:
            await ctx.reply(
                embed=info_embed("Not an admin", f"{member.mention} wasn't on the staff list."),
                mention_author=False,
            )

    @admin_group.command(name="list")
    @commands.guild_only()
    @commands.is_owner()
    async def admin_list(self, ctx: commands.Context) -> None:
        await self._show_admins(ctx)

    async def _show_admins(self, ctx: commands.Context) -> None:
        admins = self.bot.store.admins()
        lines = [f"👑 <@{self.bot.settings.owner_id}> — owner (always has access)"]
        if admins:
            lines += [f"🛡️ <@{user_id}>" for user_id in admins]
        else:
            lines.append(f"No extra admins yet. Add one with `{ctx.prefix}admin add @user`.")
        await ctx.reply(
            embed=info_embed("Staff list", truncate("\n".join(lines), 2000)), mention_author=False
        )

    # ----------------------------------------------------------------- delete
    @commands.group(name="delete", aliases=["destroy"], invoke_without_command=True)
    @commands.guild_only()
    @is_staff()
    async def delete_group(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        if target is None:
            await ctx.reply(
                embed=info_embed(
                    "Delete a machine",
                    f"`{ctx.prefix}delete vps @user` — delete one member's machine\n"
                    f"`{ctx.prefix}delete vps all` — delete every machine (asks to confirm)",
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
            try:
                member = await commands.MemberConverter().convert(ctx, target)
            except commands.BadArgument:
                await ctx.reply(
                    embed=error_embed("Unknown target", "Use a member mention/ID, or `all`."),
                    mention_author=False,
                )
                return
            vps = self.bot.store.vps_for(member.id)
            vps_list = [vps] if vps else []
            label = f"{member.mention}'s machine"

        if not vps_list:
            await ctx.reply(
                embed=error_embed("Nothing to delete", "No matching machine was found."),
                mention_author=False,
            )
            return

        confirm = ConfirmView(ctx.author.id)
        embed = error_embed(
            "⚠️ Confirm deletion",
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
            description += "**Deleted:**\n" + "\n".join(f"• `{name}`" for name in removed)
        if failed:
            description += ("\n\n" if description else "") + "**Failed:**\n" + "\n".join(
                f"• {line}" for line in failed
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
        vps = self.bot.store.vps_for(member.id)
        if vps is None:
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
        await self.bot.store.update(vps.name, renew=value, expires_at=iso(expires_at))
        embed = ok_embed(
            "Renewal updated",
            f"`{vps.name}` now has auto-renew **{'enabled' if value else 'disabled'}**.\n"
            f"Expiry reset to <t:{int(expires_at.timestamp())}:R>.",
        )
        await ctx.reply(embed=embed, mention_author=False)
        try:
            owner = self.bot.get_user(vps.owner_id) or await self.bot.fetch_user(vps.owner_id)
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
            icon = {"running": "🟢", "suspended": "🟠", "shutdown": "🔴"}.get(state.runstate, "⚪")
            renew = "auto-renew" if vps.renew else (
                "expires <t:{}:R>".format(int(vps.expires_dt().timestamp())) if vps.expires_dt() else "unknown"
            )
            lines.append(
                f"{icon} `{vps.name}` — <@{vps.owner_id}> • {distro_label(vps.distro)} • "
                f"{plan_line(vps)} • SSH `{vps.ssh_port}` • {state.status} • {renew}"
            )
        await ctx.reply(
            embed=info_embed(f"🖥️ {len(vps_list)} machine(s) deployed", truncate("\n".join(lines), 3900)),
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
        embed = info_embed("📊 Engine status", "Only what the bot manages — host hardware stays private.")
        embed.add_field(name="Docker", value=f"`{info['version']}`", inline=True)
        embed.add_field(
            name="KVM",
            value="✅ available" if info["kvm"] else "❌ /dev/kvm missing",
            inline=True,
        )
        embed.add_field(name="Containers", value=f"**{info['running']}** live", inline=True)
        embed.add_field(
            name="Fleet",
            value=(
                f"🟢 {counts.get('running', 0)} running\n"
                f"🟠 {counts.get('suspended', 0)} suspended\n"
                f"⚪ {counts.get('off', 0)} off\n"
                f"`{progress_bar(counts.get('running', 0), total or 1)}`"
            ),
            inline=True,
        )
        embed.add_field(
            name="Watchdog",
            value=(
                f"exit detector {'**on**' if self.bot.settings.suspend_on_exit else '**off**'}\n"
                f"every **{self.bot.settings.watch_interval}s**"
            ),
            inline=True,
        )
        embed.add_field(
            name="Standard spec",
            value=self.bot.settings.spec_line,
            inline=True,
        )
        embed.add_field(
            name="Bot uptime",
            value=human_delta(discord.utils.utcnow() - self.bot.started_at),
            inline=True,
        )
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
            mark = "✅" if status.get(key) else "⬇️"
            lines.append(f"{mark} {distro.emoji} **{distro.label}** · `{self.bot.settings.image_for(key)}`")
        embed = info_embed(
            "🧩 Operating system images",
            truncate("\n".join(lines), 2000)
            + "\n\n-# ✅ pulled · ⬇️ pulls on first deploy. Override with `IMAGE_<NAME>` in `.env`.",
        )
        await ctx.reply(embed=embed, mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Admin(bot))
