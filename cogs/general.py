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
                    f"{counts.get('running', 0)} running / {counts.get('off', 0)} off / "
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
                f"{icon('gem')} Premium KVM machines, controlled from Discord.\n"
                f"{RULE}\n"
                f"Prefix `{prefix}` · `<>` required · `[]` optional\n"
                f"**Default machine:** {settings.spec_line} · change it with `spec`\n"
                "-# One access method only: sshx browser terminals · no SSH, no web panel.\n"
                "-# Terminal links are only ever sent by DM."
            ),
            color=COLOR_BRAND,
        )
        embed.add_field(
            name=f"{icon('laptop')} Your machines",
            value=(
                f"`{prefix}vps` - every machine you own (no limit)\n"
                f"`{prefix}manage [@user|name]` - control panel with buttons\n"
                f"`{prefix}myvps` - pick a machine and open its panel\n"
                f"`{prefix}info [@user|name]` - full details\n"
                f"`{prefix}spec [ram] [core] [disk]` - resize it, disk kept\n"
                f"`{prefix}sshx start [name]` - open a NEW terminal (unlimited)\n"
                f"`{prefix}sshx stop [name]` - close every terminal\n"
                f"`{prefix}sshx restart [name]` - close them and open a fresh one\n"
                f"`{prefix}sessions [@user|name]` - every terminal open\n"
                f"`{prefix}endsession <id>` - close one terminal\n"
                f"`{prefix}usage [@user|name]` - live CPU, RAM and disk\n"
                f"`{prefix}start [@user|name]` - boot a stopped machine\n"
                f"`{prefix}restart [@user|name]` - reboot it\n"
                f"`{prefix}repair [@user|name]` - bring it back and reinstall sshx"
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{icon('crown')} Staff",
            value=(
                f"`{prefix}staff help` - the full staff page\n"
                f"`{prefix}create @user [ram] [cpu] [disk]` - deploy (pick OS + node)\n"
                f"`{prefix}spec @user [ram] [cpu] [disk]` - resize someone's machine\n"
                f"`{prefix}reinstall @user` - wipe and rebuild\n"
                f"`{prefix}delete vps @user|name|all` - delete machines\n"
                f"`{prefix}vpslist` - the whole fleet\n"
                f"`{prefix}nodes` - nodes and their Docker version\n"
                f"`{prefix}logs [all]` - one machine's output, or the main log + fleet\n"
                f"`{prefix}doctor` - self-check before blaming the code"
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{icon('shield')} Protection",
            value=(
                f"{icon('shield')} **exit detector** - if the machine goes down from inside, "
                "it is started again on the same disk.\n"
                f"{icon('lock')} **no SSH, no web panel** - sshx terminals are the only way in."
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{icon('gear')} Staff defaults",
            value=(
                f"`{prefix}default hostname <name>` - hostname for every new machine\n"
                f"`{prefix}default` - show the current defaults"
            ),
            inline=False,
        )
        embed.add_field(
            name="Panel buttons",
            value="**SSHX START** · **SSHX STOP** · **SSHX RESTART** · **STATS** · **REFRESH**",
            inline=False,
        )
        embed.set_author(name=settings.bot_name)
        embed.set_footer(text=f"{settings.bot_name} · {settings.footer_text}")
        await ctx.reply(embed=embed, mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(General(bot))
