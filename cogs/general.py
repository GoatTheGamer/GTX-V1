"""Utility commands: help, ping and uptime."""

from __future__ import annotations

import discord
from discord.ext import commands

from core.ui import DIVIDER, info_embed, progress_bar
from core.utils import human_delta


class General(commands.Cog):
    """Small informational commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.command(name="ping", aliases=["latency"])
    async def ping(self, ctx: commands.Context) -> None:
        latency = round(self.bot.latency * 1000)
        await ctx.reply(
            embed=info_embed("🏓 Pong", f"Gateway latency: **{latency} ms**"), mention_author=False
        )

    @commands.command(name="uptime", aliases=["up"])
    async def uptime(self, ctx: commands.Context) -> None:
        settings = self.bot.settings
        embed = info_embed("⏱️ Uptime", f"How long Miracle VM1 has been running.\n{DIVIDER}")
        embed.add_field(name="🤖 Bot", value=human_delta(discord.utils.utcnow() - self.bot.started_at), inline=True)
        embed.add_field(name="🐳 Docker", value=f"`v{self.bot.docker_version}`", inline=True)
        embed.add_field(name="⌨️ Prefix", value=f"`{settings.prefix}`", inline=True)

        vps_list = self.bot.store.all()
        if vps_list:
            running = 0
            for vps in vps_list:
                if await self.bot.docker.status(vps.name) == "running":
                    running += 1
            bar = progress_bar(running, len(vps_list))
            value = f"{running} running / {len(vps_list)} deployed\n`{bar}`"
            if self.bot.is_staff(ctx.author):
                value += (
                    f"\n{sum(v.ram for v in vps_list)} MB RAM committed • "
                    f"{sum(v.disk for v in vps_list)} GB disk"
                )
            embed.add_field(name="🖥️ Fleet", value=value, inline=False)
        await ctx.reply(embed=embed, mention_author=False)

    @commands.command(name="help", aliases=["commands", "h"])
    async def help_command(self, ctx: commands.Context) -> None:
        prefix = ctx.prefix
        embed = discord.Embed(
            title="🖥️ Miracle VM1",
            description=(
                f"Premium Docker-powered VPS control panel.\n{DIVIDER}\n"
                f"Prefix `{prefix}` • `<>` required • `[]` optional\n"
                "-# Credentials and links are only ever sent by DM."
            ),
            color=0x6C5CE7,
        )
        embed.add_field(
            name="🎛️ Your VPS",
            value=(
                f"`{prefix}manage [@user]` — control panel with buttons\n"
                f"`{prefix}myvps` — quick status of your VPS\n"
                f"`{prefix}ssh [@user]` — SSH + console credentials in DM\n"
                f"`{prefix}sshx [@user]` — browser terminal link in DM\n"
                f"`{prefix}tmate [@user]` — shared SSH session in DM\n"
                f"`{prefix}start` / `{prefix}stop` / `{prefix}restart` — power actions"
            ),
            inline=False,
        )
        embed.add_field(
            name="🛡️ Staff",
            value=(
                f"`{prefix}create @user <RAM> <cores> <disk> <y|n>` — deploy a VPS\n"
                f"`{prefix}reinstall @user` — wipe a VPS and rebuild it fresh\n"
                f"`{prefix}repair [@user]` — reinstall sshx + tmate (fixes sshx)\n"
                f"`{prefix}delete vps @user|all` — delete one VPS or everything\n"
                f"`{prefix}renew @user <y|n>` — toggle auto-renew, reset the timer\n"
                f"`{prefix}vpslist` — every VPS with live status\n"
                f"`{prefix}stats` — Docker host + bot statistics"
            ),
            inline=False,
        )
        embed.add_field(
            name="👑 Bot owner",
            value=(
                f"`{prefix}admin add @user` — grant staff access\n"
                f"`{prefix}admin remove @user` — revoke staff access\n"
                f"`{prefix}admin list` — current staff"
            ),
            inline=False,
        )
        embed.add_field(
            name="✨ Extras",
            value=f"`{prefix}help` • `{prefix}ping` • `{prefix}uptime`",
            inline=False,
        )
        embed.add_field(
            name="🔘 Panel buttons",
            value="**SSHX** browser shell • **SSH** credentials • **TMATE** shared session • **START / STOP / RESTART**",
            inline=False,
        )
        embed.set_author(name="Miracle VM1")
        embed.set_footer(text="Miracle VM1 • Premium VPS")
        await ctx.reply(embed=embed, mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(General(bot))
