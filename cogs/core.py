"""General commands: help, ping, stats, bio, uptime, nodeinfo and invite."""
import os
import platform
import time

import discord
import psutil
from discord.ext import commands

import config
import utils
from utils import EMOJI, card, fail, note, ok, owner_only

BOOT_TIME = time.time()


def help_pages(is_admin):
    pages = {
        "overview": (
            EMOJI["star"], "Overview",
            (
                "**{b} v{v}** is a premium VPS manager.\n"
                "Prefix: `{p}`\n\n"
                "{s} KVM virtual machines with real IPv4 addresses\n"
                "{s} Build a VPS in about a minute\n"
                "{s} Start, stop and restart with buttons\n"
                "{s} One click terminal through sshx.io\n"
                "{s} Renewal and expiry control\n\n"
                "Use the menu below to browse commands."
            ).format(b=config.BOT_NAME, v=config.VERSION, p=config.PREFIX,
                     s=EMOJI["sparkle"]),
        ),
        "vps": (
            EMOJI["vps"], "VPS",
            (
                "`{p}vpslist`\n{C} List your VPS\n\n"
                "`{p}manage [@user]`\n{C} Buttons: start, stop, restart, SSHX\n\n"
                "`{p}sshx [@user]`\n{C} Open an sshx.io terminal link\n\n"
                "`{p}help`\n{C} This menu"
            ).format(p=config.PREFIX, C=EMOJI["arrow"]),
        ),
        "utility": (
            EMOJI["settings"], "Utility",
            (
                "`{p}ping`\n{C} Check bot latency\n\n"
                "`{p}uptime`\n{C} Bot and node uptime\n\n"
                "`{p}stats`\n{C} Bot statistics\n\n"
                "`{p}bio`\n{C} Live fleet panel: running, stopped and more\n\n"
                "`{p}invite`\n{C} Bot invite link (owner only)"
            ).format(p=config.PREFIX, C=EMOJI["arrow"]),
        ),
    }
    if not is_admin:
        return pages

    pages["admin"] = (
        EMOJI["shield"], "Admin",
        (
            "`{p}create @user [ram] [cores] [disk]`\n{C} Build a VPS (MB / vCPU / GB)\n\n"
            "`{p}delete @user`\n{C} Delete a VPS with confirmation\n\n"
            "`{p}renew [dm] @user`\n{C} Send a renewal DM to the user\n\n"
            "`{p}reinstall @user`\n{C} Fresh disk and new machine\n\n"
            "`{p}suspend @user` / `{p}resume @user`\n{C} Lock or unlock a VPS\n\n"
            "`{p}resetpw @user`\n{C} New root console password\n\n"
            "`{p}extend @user [days]`\n{C} Add days without the DM\n\n"
            "`{p}info @user`\n{C} Full VPS details\n\n"
            "`{p}admin add|remove|list`\n{C} Manage bot admins"
        ).format(p=config.PREFIX, C=EMOJI["arrow"]),
    )
    pages["node"] = (
        EMOJI["host"], "Node",
        (
            "`{p}nodeinfo`\n{C} CPU, RAM, disk, KVM and Docker specs\n\n"
            "`{p}stats`\n{C} VPS and user counts\n\n"
            "`{p}refresh`\n{C} Read the real machine state"
        ).format(p=config.PREFIX, C=EMOJI["arrow"]),
    )
    return pages


class HelpSelect(discord.ui.Select):
    def __init__(self, view):
        self.view_ref = view
        options = [
            discord.SelectOption(label=title, value=key, emoji=emoji,
                                 description=body.splitlines()[0][:100])
            for key, (emoji, title, body) in view.pages.items()
        ]
        super().__init__(placeholder="Choose a category", options=options,
                         min_values=1, max_values=1)

    async def callback(self, interaction):
        await interaction.response.edit_message(
            embed=self.view_ref.embed_for(self.values[0]), view=self.view_ref)


class HelpView(discord.ui.View):
    def __init__(self, author, is_admin):
        super().__init__(timeout=240)
        self.author = author
        self.pages = help_pages(is_admin)
        self.add_item(HelpSelect(self))

    def embed_for(self, key):
        emoji, title, body = self.pages[key]
        embed = card("{0} {1} \u2022 Help".format(emoji, title), body)
        embed.set_footer(text="{0} | Prefix {1}".format(config.BOT_NAME,
                                                       config.PREFIX))
        return embed

    async def interaction_check(self, interaction):
        if interaction.user.id != self.author.id:
            await interaction.response.send_message(
                embed=fail("This menu belongs to {0}.".format(
                    self.author.display_name)), ephemeral=True)
            return False
        return True


class Core(commands.Cog):
    """Help, latency, bio and node information."""

    def __init__(self, bot):
        self.bot = bot

    @commands.command(name="help", aliases=["h", "cmds", "commands"])
    async def help_cmd(self, ctx, *, command: str = None):
        """Show the command menu, or details of one command."""
        admin = await utils.is_admin(self.bot, ctx.author.id)

        if command:
            target = self.bot.get_command(command.strip().lstrip(config.PREFIX))
            if target is None:
                return await ctx.send(embed=fail(
                    "No command named `{0}`. See `{1}help`.".format(
                        command, config.PREFIX)))
            usage = target.usage or target.qualified_name
            embed = card("{0} Command \u2022 {1}".format(
                EMOJI["terminal"], target.qualified_name))
            embed.add_field(name="Usage",
                            value="`{0}{1}`".format(config.PREFIX, usage),
                            inline=False)
            embed.add_field(name="What it does",
                            value=target.help or "No description.",
                            inline=False)
            aliases = [a for a in target.aliases]
            if aliases:
                embed.add_field(name="Aliases",
                                value=", ".join("`{0}{1}`".format(
                                    config.PREFIX, a) for a in aliases),
                                inline=False)
            if target.checks:
                embed.add_field(name="Access", value="Restricted", inline=False)
            return await ctx.send(embed=embed)

        view = HelpView(ctx.author, admin)
        await ctx.send(embed=view.embed_for("overview"), view=view)

    @commands.command(name="ping")
    async def ping(self, ctx):
        """Check the bot latency."""
        started = time.perf_counter()
        message = await ctx.send(embed=note("{0} Checking latency...".format(
            EMOJI["ping"])))
        elapsed = (time.perf_counter() - started) * 1000
        embed = card("{0} Pong!".format(EMOJI["ping"]),
                     "**Websocket** `{0:.0f} ms`\n"
                     "**Round trip** `{1:.0f} ms`".format(
                         self.bot.latency * 1000, elapsed))
        await message.edit(embed=embed)

    @commands.command(name="uptime")
    async def uptime(self, ctx):
        """Show bot uptime and node uptime."""
        bot_up = time.time() - BOOT_TIME
        host_up = time.time() - psutil.boot_time()
        embed = card("{0} Uptime".format(EMOJI["clock"]))
        embed.add_field(name="Bot", value="`{0}`".format(
            utils.human_seconds(bot_up)), inline=True)
        embed.add_field(name="Node", value="`{0}`".format(
            utils.human_seconds(host_up)), inline=True)
        embed.add_field(name="Started", value="<t:{0}:R>".format(
            int(BOOT_TIME)), inline=True)
        await ctx.send(embed=embed)

    @commands.command(name="bio", aliases=["botinfo", "about", "fleet"])
    async def bio(self, ctx):
        """Live panel: how many VMs run, how many stopped, and more."""
        counts = self.bot.db.counts()
        summary = await self.bot.vps.node_summary()
        total = max(1, counts["total"])
        embed = card(
            "{0} {1} \u2022 Live Panel".format(EMOJI["crown"],
                                               config.BOT_NAME),
            "Everything about the fleet, updated live.")
        embed.add_field(
            name="{0} Running".format(utils.STATUS_EMOJI["running"]),
            value="`{0}`".format(counts["online"]), inline=True)
        embed.add_field(
            name="{0} Stopped".format(utils.STATUS_EMOJI["stopped"]),
            value="`{0}`".format(counts["stopped"]), inline=True)
        embed.add_field(
            name="{0} Suspended".format(utils.STATUS_EMOJI["suspended"]),
            value="`{0}`".format(counts["suspended"]), inline=True)
        embed.add_field(name="{0} Expired".format(EMOJI["clock"]),
                        value="`{0}`".format(counts["expired"]), inline=True)
        embed.add_field(name="{0} Total VPS".format(EMOJI["vps"]),
                        value="`{0}`".format(counts["total"]), inline=True)
        embed.add_field(name="{0} Owners".format(EMOJI["user"]),
                        value="`{0}`".format(counts["owners"]), inline=True)
        embed.add_field(
            name="{0} Online share".format(EMOJI["stats"]),
            value=utils.bar(counts["online"] * 100.0 / total),
            inline=False)
        embed.add_field(name="{0} Backend".format(EMOJI["kvm"]),
                        value="`{0}`\n{1}".format(
                            summary["title"],
                            "KVM ready" if summary["kvm"] else
                            (summary["reason"] or summary["detail"] or
                             "Docker fallback")),
                        inline=True)
        embed.add_field(name="{0} Servers".format(EMOJI["net"]),
                        value="`{0}`".format(len(self.bot.guilds)),
                        inline=True)
        embed.add_field(name="{0} Uptime".format(EMOJI["heart"]),
                        value="`{0}`".format(utils.human_seconds(
                            time.time() - BOOT_TIME)), inline=True)
        embed.add_field(name="{0} IPv4 pool".format(EMOJI["link"]),
                        value="`{0}`".format(str(config.NETWORK)),
                        inline=True)
        embed.add_field(name="{0} Prefix".format(EMOJI["terminal"]),
                        value="`{0}`".format(config.PREFIX), inline=True)
        embed.add_field(name="{0} Version".format(EMOJI["star"]),
                        value="`v{0}`".format(config.VERSION), inline=True)
        embed.add_field(name="{0} Commands".format(EMOJI["list"]),
                        value="`{0}`".format(len(set(
                            self.bot.walk_commands()))), inline=True)
        embed.add_field(name="Quick start",
                        value="`{0}create @user` \u2022 `{0}manage` \u2022 "
                              "`{0}sshx`".format(config.PREFIX),
                        inline=False)
        await ctx.send(embed=embed)

    @commands.command(name="stats", aliases=["statistics"])
    async def stats(self, ctx):
        """Show bot statistics."""
        counts = self.bot.db.counts()
        embed = card("{0} {1} Statistics".format(EMOJI["stats"],
                                                 config.BOT_NAME),
                     "Live numbers from the control panel.")
        embed.add_field(name="VPS", value="`{0}`".format(counts["total"]),
                        inline=True)
        embed.add_field(name="Running", value="`{0}`".format(
            counts["online"]), inline=True)
        embed.add_field(name="Stopped", value="`{0}`".format(
            counts["stopped"]), inline=True)
        embed.add_field(name="Owners", value="`{0}`".format(
            counts["owners"]), inline=True)
        embed.add_field(name="Admins", value="`{0}`".format(
            counts["admins"]), inline=True)
        embed.add_field(name="Expired", value="`{0}`".format(
            counts["expired"]), inline=True)
        embed.add_field(name="Servers", value="`{0}`".format(
            len(self.bot.guilds)), inline=True)
        embed.add_field(name="Users seen", value="`{0}`".format(
            sum(g.member_count or 0 for g in self.bot.guilds)), inline=True)
        embed.add_field(name="Latency", value="`{0:.0f} ms`".format(
            self.bot.latency * 1000), inline=True)
        await ctx.send(embed=embed)

    @commands.command(name="nodeinfo", aliases=["node", "specs"])
    @utils.admin_only()
    async def nodeinfo(self, ctx):
        """Show every spec of the node that runs the bot."""
        cpu_percent = psutil.cpu_percent(interval=0.4)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage("/")
        load1, load5, load15 = os.getloadavg() if hasattr(os, "getloadavg") else (
            0, 0, 0)
        summary = await self.bot.vps.node_summary()
        counts = self.bot.db.counts()

        embed = card("{0} Node Specifications".format(EMOJI["host"]),
                     "`{0}` \u2022 `{1}`".format(
                         platform.node() or "node",
                         " ".join(platform.uname()[2:4]) or "linux"))
        embed.add_field(
            name="{0} CPU".format(EMOJI["cpu"]),
            value="{0}\n`{1}` cores \u2022 {2}".format(
                platform.processor() or platform.machine() or "CPU",
                psutil.cpu_count(logical=True),
                utils.bar(cpu_percent)),
            inline=False)
        embed.add_field(
            name="{0} Memory".format(EMOJI["ram"]),
            value="`{0}` free of `{1}`\n{2}".format(
                utils.human_bytes(mem.available), utils.human_bytes(mem.total),
                utils.bar(mem.percent)),
            inline=False)
        embed.add_field(
            name="{0} Disk".format(EMOJI["disk"]),
            value="`{0}` free of `{1}`\n{2}".format(
                utils.human_bytes(disk.free), utils.human_bytes(disk.total),
                utils.bar(disk.percent)),
            inline=False)
        embed.add_field(name="{0} Load".format(EMOJI["stats"]),
                        value="`{0:.2f}` `{1:.2f}` `{2:.2f}`".format(
                            load1, load5, load15), inline=True)
        embed.add_field(name="{0} Node uptime".format(EMOJI["clock"]),
                        value="`{0}`".format(utils.human_seconds(
                            time.time() - psutil.boot_time())), inline=True)
        embed.add_field(name="{0} OS".format(EMOJI["os"]),
                        value="`{0}`".format(platform.platform()), inline=True)
        embed.add_field(
            name="{0} VPS backend".format(EMOJI["kvm"]),
            value="`{0}`\n{1}".format(
                summary["title"],
                summary["reason"] if not summary["ready"] else
                summary["detail"]),
            inline=False)
        embed.add_field(
            name="{0} KVM".format(EMOJI["zap"]),
            value="`{0}`".format("yes, hardware acceleration"
                                 if summary["kvm"] else "not used"),
            inline=True)
        embed.add_field(
            name="{0} Docker".format(EMOJI["vps"]),
            value="`{0}`".format("ready" if summary["docker_ready"]
                                 else "not available"),
            inline=True)
        embed.add_field(
            name="{0} Bot fleet".format(EMOJI["list"]),
            value="`{0}` VPS \u2022 `{1}` running \u2022 `{2}` stopped "
                  "\u2022 `{3}` owners".format(
                      counts["total"], counts["online"], counts["stopped"],
                      counts["owners"]),
            inline=False)
        embed.add_field(
            name="{0} IPv4 pool".format(EMOJI["net"]),
            value="`{0}` \u2022 `{1}` used".format(
                config.NETWORK, counts["total"]),
            inline=True)
        embed.add_field(
            name="{0} Runtime".format(EMOJI["settings"]),
            value="Python `{0}` \u2022 discord.py `{1}`".format(
                platform.python_version(), discord.__version__),
            inline=True)
        await ctx.send(embed=embed)

    @commands.command(name="invite", aliases=["inv"])
    @owner_only()
    async def invite(self, ctx):
        """Bot owner only: invite link for any server."""
        perms = config.INVITE_PERMISSIONS
        url = discord.utils.oauth_url(
            self.bot.application_id,
            permissions=discord.Permissions(perms),
            scopes=("bot", "applications.commands"),
        )
        embed = card("{0} Invite {1}".format(EMOJI["link"], config.BOT_NAME),
                     "{0}\n\nShare this link to add the bot to another "
                     "server.".format(url))
        embed.add_field(name="{0} Permissions".format(EMOJI["lock"]),
                        value="`{0}`".format(perms), inline=True)
        await ctx.send(embed=embed)

    @commands.command(name="support")
    async def support(self, ctx):
        """Show the support link."""
        if not config.SUPPORT_URL:
            return await ctx.send(embed=note(
                "No support link is set. Ask the owner to set `SUPPORT_URL`."))
        embed = card("{0} Support".format(EMOJI["info"]),
                     config.SUPPORT_URL)
        await ctx.send(embed=embed)


async def setup(bot):
    await bot.add_cog(Core(bot))
