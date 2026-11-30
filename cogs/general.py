"""Utility commands: help, ping and uptime."""

from __future__ import annotations

import discord
from discord.ext import commands

from core.ui import info_embed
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
        embed = info_embed("⏱️ Uptime", "How long Miracle VM1 has been running.")
        embed.add_field(name="Bot", value=human_delta(discord.utils.utcnow() - self.bot.started_at), inline=True)
        embed.add_field(name="Docker", value=f"`v{self.bot.docker_version}`", inline=True)
        embed.add_field(name="Prefix", value=f"`{settings.prefix}`", inline=True)
        if self.bot.is_staff(ctx.author):
            vpses = self.bot.store.all()
            running = 0
            for vps in vpses:
                if await self.bot.docker.status(vps.name) == "running":
                    running += 1
            embed.add_field(name="VPS fleet", value=f"{running} running / {len(vpses)} deployed", inline=False)
        await ctx.reply(embed=embed, mention_author=False)

    @commands.command(name="help", aliases=["commands", "h"])
    async def help_command(self, ctx: commands.Context) -> None:
        prefix = ctx.prefix
        embed = discord.Embed(
            title="🖥️ Miracle VM1",
            description=(
                "Docker-powered VPS control panel.\n"
                f"Every command uses the `{prefix}` prefix. Arguments in `<>` are required, `[]` optional.\n"
                "Arguments like `<@user>` mean a mention or a user ID."
            ),
            color=0x5865F2,
        )
        embed.add_field(
            name="Your VPS",
            value=(
                f"`{prefix}manage [@user]` — open the button panel (SSHX, SSH, START, STOP, RESTART)\n"
                f"`{prefix}sshx [@user]` — get a fresh sshx browser terminal link in DM\n"
                f"`{prefix}ssh [@user]` — get your SSH / noVNC credentials in DM\n"
                f"`{prefix}start [@user]` — boot the VPS\n"
                f"`{prefix}stop [@user]` — shut the VPS down (disk is kept)\n"
                f"`{prefix}restart [@user]` — reboot the VPS\n"
                f"`{prefix}myvps` — quick overview of your VPS"
            ),
            inline=False,
        )
        embed.add_field(
            name="Staff",
            value=(
                f"`{prefix}create @user <RAM> <cores> <disk> <y|n>` — deploy a new VPS\n"
                f"`{prefix}delete vps @user|all` — delete one VPS or everything (asks to confirm)\n"
                f"`{prefix}renew @user <y|n>` — toggle auto-renew and reset the expiry timer\n"
                f"`{prefix}vpslist` — list every deployed VPS\n"
                f"`{prefix}stats` — Docker host and bot statistics"
            ),
            inline=False,
        )
        embed.add_field(
            name="Bot owner",
            value=(
                f"`{prefix}admin add @user` — grant staff access\n"
                f"`{prefix}admin remove @user` — revoke staff access\n"
                f"`{prefix}admin list` — show current staff"
            ),
            inline=False,
        )
        embed.add_field(
            name="Everyone",
            value=f"`{prefix}help` • `{prefix}ping` • `{prefix}uptime`",
            inline=False,
        )
        embed.set_footer(text="Credentials are only ever sent in DMs.")
        await ctx.reply(embed=embed, mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(General(bot))
