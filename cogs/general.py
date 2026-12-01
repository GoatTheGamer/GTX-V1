"""Utility commands: help, ping and uptime."""

from __future__ import annotations

import discord
from discord.ext import commands

from core.ui import RULE, info_embed, progress_bar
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
        embed = info_embed("⏱️ Uptime", f"How long Miracle VM1 has been running.\n{RULE}")
        embed.add_field(
            name="🤖 Bot", value=human_delta(discord.utils.utcnow() - self.bot.started_at), inline=True
        )
        embed.add_field(name="🐳 Docker", value=f"`{self.bot.engine_version}`", inline=True)
        embed.add_field(name="⌨️ Prefix", value=f"`{self.bot.settings.prefix}`", inline=True)

        vps_list = self.bot.store.all()
        if vps_list:
            counts = self.bot.store.counts()
            embed.add_field(
                name="🛰️ Fleet",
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
            title="✦ Miracle VM1",
            description=(
                "Premium KVM virtual machines, controlled from Discord.\n"
                f"{RULE}\n"
                f"Prefix `{prefix}` • `<>` required • `[]` optional\n"
                f"**Every machine:** {settings.spec_line}\n"
                "-# Credentials and links are only ever sent by DM."
            ),
            color=0x8B5CF6,
        )
        embed.add_field(
            name="🎛️ Your machine",
            value=(
                f"`{prefix}manage [@user]` — control panel with buttons\n"
                f"`{prefix}myvps` — quick status\n"
                f"`{prefix}info [@user]` — full details\n"
                f"`{prefix}ssh [@user]` — SSH credentials in DM\n"
                f"`{prefix}sshx [@user]` — browser terminal (sshx) link in DM\n"
                f"`{prefix}password [@user]` — rotate the root password\n"
                f"`{prefix}suspend [@user]` — freeze it in place (memory kept)\n"
                f"`{prefix}resume [@user]` — continue a suspended machine\n"
                f"`{prefix}restart [@user]` — reboot it\n"
                f"`{prefix}repair [@user]` — bring it back and reinstall sshx"
            ),
            inline=False,
        )
        embed.add_field(
            name="🛡️ Staff",
            value=(
                f"`{prefix}create @user` — deploy the standard machine (pick the OS)\n"
                f"`{prefix}reinstall @user` — wipe it and rebuild with a new password\n"
                f"`{prefix}stop [@user]` — power it down gently (disk kept)\n"
                f"`{prefix}logs [@user]` — last container output\n"
                f"`{prefix}delete vps @user|all` — delete one machine or everything\n"
                f"`{prefix}renew @user <y|n>` — toggle auto-renew, reset the timer\n"
                f"`{prefix}vpslist` — every machine with live state\n"
                f"`{prefix}images` — configured OS images\n"
                f"`{prefix}stats` — engine and fleet status"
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
            name="🛡️ Exit detector",
            value=(
                "Every machine is watched. If it is powered off from inside, killed or crashes, "
                "the bot **freezes** it instead of losing it — then you can resume it."
            ),
            inline=False,
        )
        embed.add_field(
            name="🔘 Panel buttons",
            value="**SSH** • **SSHX** • **SUSPEND** • **RESUME** • **RESTART** • **REFRESH**",
            inline=False,
        )
        embed.set_author(name="Miracle VM1")
        embed.set_footer(text="Miracle VM1 · Docker + KVM · premium virtual machines")
        await ctx.reply(embed=embed, mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(General(bot))
