"""Admin commands: add, remove and list bot admins."""
import discord
from discord.ext import commands

import config
import utils
from utils import EMOJI, fail, note, ok, warn


class Admin(commands.Cog):
    """Bot admin management."""

    def __init__(self, bot):
        self.bot = bot

    @commands.group(name="admin", aliases=["admins"], invoke_without_command=True)
    @utils.admin_only()
    async def admin(self, ctx):
        """Manage bot admins. Use add, remove or list."""
        embed = note(
            "`{p}admin add @user` {C} give admin access\n"
            "`{p}admin remove @user` {C} take admin access\n"
            "`{p}admin list` {C} show all admins".format(
                p=config.PREFIX, C=EMOJI["arrow"]),
            "{0} Admin Manager".format(EMOJI["shield"]))
        await ctx.send(embed=embed)

    @admin.command(name="add")
    async def add(self, ctx, member: discord.Member):
        """Give a user admin access."""
        if member.id == config.OWNER_ID:
            return await ctx.send(embed=warn(
                "{0} is the bot owner and always has access.".format(
                    member.mention)))
        if self.bot.db.is_admin(member.id):
            return await ctx.send(embed=warn(
                "{0} is already an admin.".format(member.mention)))
        self.bot.db.add_admin(member.id, ctx.author.id)
        await ctx.send(embed=ok(
            "{0} is now a bot admin.".format(member.mention), "Admin added"))
        await self.bot.log_action("{0} added admin {1}".format(ctx.author,
                                                               member))
        try:
            await member.send(embed=utils.card(
                "{0} You are now an admin".format(EMOJI["shield"]),
                "You can now create and manage VPS on **{0}**.\n"
                "Use `{1}help` to see the admin commands.".format(
                    config.BOT_NAME, config.PREFIX), utils.GREEN))
        except discord.Forbidden:
            pass

    @admin.command(name="remove", aliases=["del", "delete"])
    async def remove(self, ctx, member: discord.Member):
        """Take admin access away from a user."""
        if member.id == config.OWNER_ID:
            return await ctx.send(embed=fail("The bot owner cannot be removed."))
        if not self.bot.db.is_admin(member.id):
            return await ctx.send(embed=warn(
                "{0} is not an admin.".format(member.mention)))
        self.bot.db.remove_admin(member.id)
        await ctx.send(embed=ok(
            "{0} is no longer an admin.".format(member.mention),
            "Admin removed"))
        await self.bot.log_action("{0} removed admin {1}".format(ctx.author,
                                                                 member))

    @admin.command(name="list", aliases=["show"])
    async def list_admins(self, ctx):
        """Show every bot admin."""
        rows = self.bot.db.admins()
        owner_line = "<@{0}> \u2022 owner".format(config.OWNER_ID)
        lines = [owner_line]
        for row in rows:
            lines.append("<@{0}> \u2022 added by <@{1}>".format(
                row["user_id"], row["added_by"]))
        embed = utils.card("{0} Bot Admins".format(EMOJI["crown"]),
                           "\n".join(lines[:40]))
        embed.set_footer(text="{0} admins".format(len(rows) + 1))
        await ctx.send(embed=embed)


async def setup(bot):
    await bot.add_cog(Admin(bot))
