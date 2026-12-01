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
        embed = info_embed("⏱️ Uptime", f"How long Miracle VM1 has been running.\n{DIVIDER}")
        embed.add_field(name="🤖 Bot", value=human_delta(discord.utils.utcnow() - self.bot.started_at), inline=True)
        embed.add_field(name="🐳 Docker", value=f"`v{self.bot.docker_version}`", inline=True)
        embed.add_field(name="⌨️ Prefix", value=f"`{self.bot.settings.prefix}`", inline=True)

        vps_list = self.bot.store.all()
        if vps_list:
            running = 0
            for vps in vps_list:
                if await self.bot.docker.status(vps.name, vps.node) == "running":
                    running += 1
            bar = progress_bar(running, len(vps_list))
            embed.add_field(
                name="🖥️ Fleet",
                value=f"{running} running / {len(vps_list)} deployed\n`{bar}`",
                inline=False,
            )
        await ctx.reply(embed=embed, mention_author=False)

    @commands.command(name="help", aliases=["commands", "h"])
    async def help_command(self, ctx: commands.Context) -> None:
        prefix = ctx.prefix
        embed = discord.Embed(
            title="🖥️ Miracle VM1",
            description=(
                f"Premium KVM virtual machines, controlled from Discord.\n{DIVIDER}\n"
                f"Prefix `{prefix}` • `<>` required • `[]` optional\n"
                "-# Credentials and links are only ever sent by DM."
            ),
            color=0x6C5CE7,
        )
        embed.add_field(
            name="🎛️ Your VM",
            value=(
                f"`{prefix}manage [@user]` — control panel with buttons\n"
                f"`{prefix}myvps` — quick status of your VM\n"
                f"`{prefix}vnc [@user]` — public VNC console link in DM\n"
                f"`{prefix}ssh [@user]` — SSH + VNC credentials in DM\n"
                f"`{prefix}start` / `{prefix}stop` / `{prefix}restart` — power actions"
            ),
            inline=False,
        )
        embed.add_field(
            name="🛡️ Staff",
            value=(
                f"`{prefix}create @user` — deployment wizard (node → specs → deploy)\n"
                f"`{prefix}reinstall @user` — wipe a VM and rebuild it fresh\n"
                f"`{prefix}repair [@user]` — check a VM and rebuild its console tunnel\n"
                f"`{prefix}delete vps @user|all` — delete one VM or everything\n"
                f"`{prefix}renew @user <y|n>` — toggle auto-renew, reset the timer\n"
                f"`{prefix}vpslist` — every VM with live status"
            ),
            inline=False,
        )
        embed.add_field(
            name="👑 Bot owner",
            value=(
                f"`{prefix}admin add @user` — grant staff access\n"
                f"`{prefix}admin remove @user` — revoke staff access\n"
                f"`{prefix}admin list` — current staff\n"
                f"`{prefix}stats` — engine status"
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
            value="**VNC** console link • **SSH** credentials • **START / STOP / RESTART**",
            inline=False,
        )
        embed.set_author(name="Miracle VM1")
        embed.set_footer(text="Miracle VM1 • Premium VPS")
        await ctx.reply(embed=embed, mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(General(bot))
