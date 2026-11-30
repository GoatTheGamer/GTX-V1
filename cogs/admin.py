"""Staff and owner commands: admin list, delete, renew, listing and stats."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

import discord
from discord.ext import commands

from core.checks import is_staff
from core.docker_manager import VPSRuntimeError
from core.ui import ConfirmView, delete_summary, error_embed, info_embed, ok_embed
from core.utils import human_bytes, human_delta, iso, parse_bool, truncate, utcnow

log = logging.getLogger("miracle.admin")


class Admin(commands.Cog):
    """Administration commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # ------------------------------------------------------------------ admin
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
            await ctx.reply(embed=error_embed("Invalid member", "Bots can't be bot admins."), mention_author=False)
            return
        if member.id == self.bot.settings.owner_id:
            await ctx.reply(
                embed=info_embed("Already in charge", "That's you — the bot owner always has full access."),
                mention_author=False,
            )
            return
        if await self.bot.store.add_admin(member.id):
            await ctx.reply(
                embed=ok_embed("Admin added", f"{member.mention} can now deploy and manage VPS instances."),
                mention_author=False,
            )
        else:
            await ctx.reply(
                embed=info_embed("Already an admin", f"{member.mention} is already on the staff list."),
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
            lines.append("No extra admins yet. Add one with `{}admin add @user`.".format(ctx.prefix))
        embed = info_embed("Staff list", truncate("\n".join(lines), 2000))
        await ctx.reply(embed=embed, mention_author=False)

    # ----------------------------------------------------------------- delete
    @commands.group(name="delete", aliases=["destroy"], invoke_without_command=True)
    @commands.guild_only()
    @is_staff()
    async def delete_group(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        if target is None:
            await ctx.reply(
                embed=info_embed(
                    "Delete a VPS",
                    f"`{ctx.prefix}delete vps @user` — delete one member's VPS\n"
                    f"`{ctx.prefix}delete vps all` — delete every VPS (asks to confirm)",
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
            label = "**every VPS**"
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
            label = f"{member.mention}'s VPS"

        if not vps_list:
            await ctx.reply(
                embed=error_embed("Nothing to delete", "No matching VPS was found."), mention_author=False
            )
            return

        confirm = ConfirmView(ctx.author.id)
        embed = error_embed(
            "⚠️ Confirm deletion",
            f"This deletes {label} together with the disk volume. It cannot be undone.\n\n"
            f"{delete_summary(vps_list, self.bot.settings)}",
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
                await self.bot.docker.remove(vps.name, volume=vps.volume)
            except VPSRuntimeError as exc:
                failed.append(f"`{vps.name}`: {exc}")
                continue
            await self.bot.store.remove(vps.name)
            removed.append(vps.name)
            try:
                owner = self.bot.get_user(vps.owner_id) or await self.bot.fetch_user(vps.owner_id)
                await owner.send(
                    embed=info_embed(
                        "Your VPS was deleted",
                        f"`{vps.name}` was removed by staff. Contact them if you need a new one.",
                    )
                )
            except (discord.HTTPException, AttributeError):
                pass

        description = ""
        if removed:
            description += "**Deleted:**\n" + "\n".join(f"• `{name}`" for name in removed)
        if failed:
            description += ("\n\n" if description else "") + "**Failed:**\n" + "\n".join(f"• {line}" for line in failed)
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
                embed=error_embed("No VPS found", f"{member.mention} doesn't own a VPS."),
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
    @commands.command(name="vpslist", aliases=["servers", "fleet"])
    @commands.guild_only()
    @is_staff()
    async def vpslist(self, ctx: commands.Context) -> None:
        vps_list = self.bot.store.all()
        if not vps_list:
            await ctx.reply(
                embed=info_embed("No VPS yet", "Deploy the first one with `{}create`.".format(ctx.prefix)),
                mention_author=False,
            )
            return

        lines: list[str] = []
        for vps in sorted(vps_list, key=lambda item: item.created_at):
            status = await self.bot.docker.status(vps.name)
            icon = "🟢" if status == "running" else "🔴" if status in {"exited", "dead"} else "⚪"
            renew = "auto-renew" if vps.renew else "expires " + (
                f"<t:{int(vps.expires_dt().timestamp())}:R>" if vps.expires_dt() else "unknown"
            )
            lines.append(
                f"{icon} `{vps.name}` — <@{vps.owner_id}> • {vps.ram} MB / {vps.cores} vCPU / {vps.disk} GB • {renew}"
            )
        embed = info_embed(f"🖥️ {len(vps_list)} VPS deployed", truncate("\n".join(lines), 3900))
        await ctx.reply(embed=embed, mention_author=False)

    # ------------------------------------------------------------------ stats
    @commands.command(name="stats", aliases=["host", "sysinfo"])
    @commands.guild_only()
    @is_staff()
    async def stats(self, ctx: commands.Context) -> None:
        try:
            info = await self.bot.docker.info()
        except VPSRuntimeError as exc:
            await ctx.reply(embed=error_embed("Docker unavailable", str(exc)), mention_author=False)
            return
        vps_list = self.bot.store.all()
        embed = info_embed("📊 Host & bot stats")
        embed.add_field(
            name="Docker engine",
            value=f"v{info['version']}\n{info['driver']} storage",
            inline=True,
        )
        embed.add_field(
            name="Containers",
            value=f"{info['containers_running']} running / {info['containers']} total",
            inline=True,
        )
        embed.add_field(name="Images", value=str(info["images"]), inline=True)
        embed.add_field(name="Host CPUs", value=str(info["cpus"]), inline=True)
        embed.add_field(name="Host RAM", value=human_bytes(info["mem_total"]), inline=True)
        embed.add_field(
            name="Bot uptime", value=human_delta(discord.utils.utcnow() - self.bot.started_at), inline=True
        )
        embed.add_field(
            name="Managed VPS",
            value=f"{len(vps_list)} deployed • {sum(v.ram for v in vps_list)} MB RAM committed",
            inline=False,
        )
        embed.add_field(name="Host OS", value=truncate(info["engine_os"], 200), inline=False)
        await ctx.reply(embed=embed, mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Admin(bot))
