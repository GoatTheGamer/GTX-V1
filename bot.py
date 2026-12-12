#!/usr/bin/env python3
"""NovaVPS - a premium Discord bot that deploys and manages VPS instances.

Run with:  python3 bot.py
Install with:  ./auto.sh
"""
import asyncio
import logging
import sys

import discord
from discord.ext import commands

import config
import utils
from database import Database
from vps_manager import VPSManager

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)-8s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("novavps")

EXTENSIONS = ("cogs.core", "cogs.vps", "cogs.admin")


class NovaVPS(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(
            command_prefix=commands.when_mentioned_or(config.PREFIX),
            intents=intents,
            help_command=None,
            case_insensitive=True,
            strip_after_prefix=True,
            allowed_mentions=discord.AllowedMentions(
                everyone=False, roles=False, users=True),
        )
        self.db = Database(config.DB_PATH)
        self.vps = VPSManager(self.db)
        self.launch_time = discord.utils.utcnow()

    # ------------------------------------------------------------- startup
    async def setup_hook(self):
        for extension in EXTENSIONS:
            await self.load_extension(extension)
            log.info("Loaded extension %s", extension)

        if await self.vps.available():
            log.info("Docker engine found. VPS provisioning is ready.")
            asyncio.create_task(self.vps.ensure_image())
        else:
            log.warning("Docker not found. Run ./auto.sh to install Docker.")

        asyncio.create_task(self.expiry_watcher())

    async def on_ready(self):
        log.info("Logged in as %s (ID %s)", self.user, self.user.id)
        log.info("Prefix: %s | Owner ID: %s", config.PREFIX,
                 config.OWNER_ID or "not set")
        log.info("Servers: %s", len(self.guilds))
        try:
            await self.change_presence(
                activity=discord.Activity(
                    type=discord.ActivityType.watching,
                    name="{0}help | VPS hosting".format(config.PREFIX)),
                status=discord.Status.online)
        except Exception:
            pass
        if not config.OWNER_ID:
            log.warning("OWNER_ID is empty. Owner-only commands will not work.")

    # ------------------------------------------------------------- helpers
    async def log_embed(self, embed):
        if not config.LOG_CHANNEL_ID:
            return
        channel = self.get_channel(config.LOG_CHANNEL_ID)
        if channel is None:
            try:
                channel = await self.fetch_channel(config.LOG_CHANNEL_ID)
            except Exception:
                return
        try:
            await channel.send(embed=embed)
        except Exception:
            pass

    async def log_action(self, text):
        log.info(text)
        await self.log_embed(utils.card(
            "{0} Action log".format(utils.EMOJI["sparkle"]), text))

    # -------------------------------------------------------------- expiry
    async def expiry_watcher(self):
        """Stop VPS that passed the expiry date and tell the owner."""
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                for row in self.db.expired_vps():
                    try:
                        await self.vps.stop(row)
                    except Exception:
                        pass
                    row = self.db.update(row["id"], status="expired")
                    try:
                        owner = self.get_user(row["owner_id"]) or \
                            await self.fetch_user(row["owner_id"])
                        await owner.send(embed=utils.warn(
                            "Your VPS `{0}` expired and is now stopped.\n"
                            "Contact an admin to renew it.".format(
                                row["label"]), "VPS expired"))
                    except Exception:
                        pass
            except Exception:
                log.exception("Expiry watcher failed")
            await asyncio.sleep(300)

    # -------------------------------------------------------------- errors
    async def on_command_error(self, ctx, error):
        if isinstance(error, commands.CommandNotFound):
            return
        if isinstance(error, (utils.NotAdmin, utils.NotOwner)):
            return await ctx.send(embed=utils.fail(str(error)))
        if isinstance(error, commands.MissingRequiredArgument):
            return await ctx.send(embed=utils.warn(
                "Missing `{0}`.\nUsage: `{1}{2}`".format(
                    error.param.name, config.PREFIX,
                    ctx.command.usage or ctx.command.qualified_name)))
        if isinstance(error, (commands.BadArgument, commands.BadUnionArgument)):
            return await ctx.send(embed=utils.warn(
                "{0}\nUsage: `{1}{2}`".format(
                    error, config.PREFIX,
                    ctx.command.usage or ctx.command.qualified_name)))
        if isinstance(error, commands.MemberNotFound):
            return await ctx.send(embed=utils.warn(
                "Member `{0}` not found. Mention the user.".format(
                    error.argument)))
        if isinstance(error, commands.CommandOnCooldown):
            return await ctx.send(embed=utils.warn(
                "Slow down. Try again in `{0:.1f}s`.".format(
                    error.retry_after)))
        if isinstance(error, commands.NoPrivateMessage):
            return await ctx.send(embed=utils.fail(
                "This command works in a server only."))
        if isinstance(error, commands.CommandInvokeError):
            log.exception("Command %s failed", ctx.command.qualified_name)
            reason = str(error.original)[:300]
            return await ctx.send(embed=utils.fail(
                "`{0}` failed.\n```\n{1}\n```".format(
                    ctx.command.qualified_name, reason)))
        if isinstance(error, commands.CommandError):
            return await ctx.send(embed=utils.fail(str(error)))
        log.error("Unhandled error: %s", error)


def main():
    if not config.TOKEN:
        print("No token found. Run ./auto.sh first, or set TOKEN in .env")
        sys.exit(1)
    if not config.OWNER_ID:
        print("Warning: OWNER_ID is not set. Owner commands will not work.")
    bot = NovaVPS()
    try:
        bot.run(config.TOKEN, log_handler=None)
    except discord.LoginFailure:
        print("Discord rejected the token. Check TOKEN in .env")
        sys.exit(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
