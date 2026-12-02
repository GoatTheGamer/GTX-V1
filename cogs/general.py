"""Utility commands: help, ping and uptime."""

from __future__ import annotations

import discord
from discord.ext import commands

from core.emoji import icon
from core.ui import COLOR_BRAND, RULE, info_embed, progress_bar
from core.utils import human_delta


class General(commands.Cog):
    """Small informational commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.command(name="ping", aliases=["latency"])
    async def ping(self, ctx: commands.Context) -> None:
        latency = round(self.bot.latency * 1000)
        await ctx.reply(
            embed=info_embed("Pong", f"Gateway latency: **{latency} ms**"), mention_author=False
        )

    @commands.command(name="uptime", aliases=["up"])
    async def uptime(self, ctx: commands.Context) -> None:
        embed = info_embed(f"{icon('clock')} Uptime", f"How long Miracle VM1 has been running.\n{RULE}")
        embed.add_field(
            name="Bot", value=human_delta(discord.utils.utcnow() - self.bot.started_at), inline=True
        )
        embed.add_field(name="Docker", value=f"`{self.bot.engine_version}`", inline=True)
        embed.add_field(name="Prefix", value=f"`{self.bot.settings.prefix}`", inline=True)

        vps_list = self.bot.store.all()
        if vps_list:
            counts = self.bot.store.counts()
            embed.add_field(
                name="Fleet",
                value=(
                    f"{counts.get('running', 0)} running / {counts.get('suspended', 0)} suspended / "
                    f"{len(vps_list)} deployed\n"
                    f"`{progress_bar(counts.get('running', 0), len(vps_list))}`"
                ),
                inline=False,
            )
        await ctx.reply(embed=embed, mention_author=False)

    @commands.command(name="help", aliases=["commands", "h"])
    async def help_command(self, ctx: commands.Context) -> None:
        prefix = ctx.prefix
        settings = self.bot.settings
        embed = discord.Embed(
            title=f"{icon('spark')} Miracle VM1",
            description=(
                "Premium KVM machines, controlled from Discord.\n"
                f"{RULE}\n"
                f"Prefix `{prefix}` · `<>` required · `[]` optional\n"
                f"**Every machine:** {settings.spec_line}\n"
                "-# Access is an sshx browser terminal - no SSH, no VNC.\n"
                "-# Credentials and links are only ever sent by DM."
            ),
            color=COLOR_BRAND,
        )
        embed.add_field(
            name=f"{icon('laptop')} Your machine",
            value=(
                f"`{prefix}manage [@user]` - control panel with buttons\n"
                f"`{prefix}myvps` - quick status\n"
                f"`{prefix}info [@user]` - full details\n"
                f"`{prefix}sshx [@user]` - open a NEW browser terminal (unlimited)\n"
                f"`{prefix}sessions [@user]` - every terminal currently open\n"
                f"`{prefix}endsession <id>` - close one terminal\n"
                f"`{prefix}endall` - close all of them\n"
                f"`{prefix}usage [@user]` - live CPU, RAM and disk\n"
                f"`{prefix}suspend [@user]` - freeze it in place (memory kept)\n"
                f"`{prefix}resume [@user]` - continue a suspended machine\n"
                f"`{prefix}restart [@user]` - reboot it\n"
                f"`{prefix}repair [@user]` - bring it back and reinstall sshx"
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{icon('crown')} Staff",
            value=(
                f"`{prefix}staff help` - the full staff page\n"
                f"`{prefix}create @user` - deploy (pick the OS and the node)\n"
                f"`{prefix}reinstall @user` - wipe and rebuild\n"
                f"`{prefix}delete vps @user|all` - delete machines\n"
                f"`{prefix}vpslist` - the whole fleet\n"
                f"`{prefix}nodes` - nodes and their Docker version"
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{icon('shield')} Two guards",
            value=(
                f"{icon('shield')} **exit detector** - powering off from inside, a crash or a kill "
                "freezes the machine instead of losing it.\n"
                f"{icon('shield')} **qemu guard** - installing or running QEMU inside a machine "
                "suspends it immediately."
            ),
            inline=False,
        )
        embed.add_field(
            name="Panel buttons",
            value="**NEW TERMINAL** · **STATS** · **SESSIONS** · **SUSPEND / RESUME** · "
            "**RESTART** · **REFRESH**",
            inline=False,
        )
        embed.set_author(name="Miracle VM1")
        embed.set_footer(text="Miracle VM1 · Docker + KVM · premium machines")
        await ctx.reply(embed=embed, mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(General(bot))
