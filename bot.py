"""Miracle VM1 — a Discord front end for QEMU/KVM virtual machines.

Every machine is Debian 13 booted by `qemu-system-x86_64` on real hardware
virtualisation (`/dev/kvm`).  The bot runs directly on the host: it owns the
machine images, the qcow2 disks and the QMP control sockets, so it can suspend
and resume machines without a container runtime in the way.
"""

from __future__ import annotations

import logging
import sys

import discord
from discord.ext import commands

from core.config import Settings
from core.qemu_manager import QemuManager, VPSRuntimeError
from core.store import Store, VPS
from core.ui import ManageView, error_embed, set_brand_icon
from core.utils import utcnow

log = logging.getLogger("miracle")

EXTENSIONS = ("cogs.general", "cogs.vps", "cogs.admin", "cogs.tasks")


class MiracleVM(commands.Bot):
    def __init__(self, settings: Settings) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(
            command_prefix=commands.when_mentioned_or(settings.prefix),
            intents=intents,
            help_command=None,
            case_insensitive=True,
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
            owner_id=settings.owner_id,
        )
        self.settings = settings
        self.store = Store(settings.data_dir / "data.json")
        self.qemu = QemuManager(settings)
        self.started_at = utcnow()
        self.engine_version = "unavailable"

    # ------------------------------------------------------------- lifecycle
    async def setup_hook(self) -> None:
        await self.store.load()
        self.engine_version = await self.qemu.version()
        log.info("QEMU engine: %s", self.engine_version)
        for problem in await self.qemu.diagnose():
            log.warning("Engine problem: %s", problem)

        for extension in EXTENSIONS:
            await self.load_extension(extension)
        log.info("Loaded %d extension(s)", len(EXTENSIONS))

        # Persistent panels: one registered view per stored machine, so the
        # buttons keep working after a restart instead of "session expired".
        restored = 0
        for vps in self.store.all():
            try:
                self.add_view(ManageView(self, vps.name))
                restored += 1
            except ValueError:
                log.warning("Could not restore the panel for %s", vps.name)
        log.info("Restored %d control panel(s)", restored)

    async def on_ready(self) -> None:
        user = self.user
        log.info("Miracle VM1 online as %s (id=%s)", user, getattr(user, "id", "?"))
        if user is not None:
            set_brand_icon(user.display_avatar.url)
        try:
            await self.change_presence(
                activity=discord.Activity(
                    type=discord.ActivityType.watching, name="the machine fleet"
                )
            )
        except discord.HTTPException:
            pass

    # --------------------------------------------------------------- helpers
    def is_staff(self, user: discord.abc.User) -> bool:
        return user.id == self.settings.owner_id or self.store.is_admin(user.id)

    def can_manage(self, user: discord.abc.User, vps: VPS) -> bool:
        return user.id == vps.owner_id or self.is_staff(user)

    # ---------------------------------------------------------------- errors
    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, commands.CommandInvokeError):
            error = error.original  # type: ignore[assignment]

        if isinstance(error, commands.CommandNotFound):
            return
        if isinstance(error, commands.CommandOnCooldown):
            await ctx.reply(
                embed=error_embed("Slow down", f"Try again in **{error.retry_after:.0f}s**."),
                mention_author=False,
            )
            return
        if isinstance(error, commands.NoPrivateMessage):
            await ctx.reply(embed=error_embed("Server only", "This command only works inside a server."))
            return
        if isinstance(error, commands.CheckFailure):
            text = str(error) or "You don't have permission to use this command."
            await ctx.reply(embed=error_embed("Not allowed", text), mention_author=False)
            return
        if isinstance(
            error, (commands.MissingRequiredArgument, commands.BadArgument, commands.BadUnionArgument)
        ):
            await ctx.reply(
                embed=error_embed(
                    "Bad command",
                    f"{error}\nUse `{ctx.prefix}help` to see the syntax.",
                ),
                mention_author=False,
            )
            return
        if isinstance(error, VPSRuntimeError):
            await ctx.reply(embed=error_embed("Machine error", str(error)), mention_author=False)
            return

        log.error("Unhandled error in command %s", ctx.command, exc_info=error)
        await ctx.reply(
            embed=error_embed(
                "Something went wrong", "The error was logged. Ask a bot admin to check the logs."
            ),
            mention_author=False,
        )

    async def on_error(self, event_method: str, /, *args, **kwargs) -> None:
        log.exception("Unhandled error in event %s", event_method)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    try:
        settings = Settings.from_env()
    except RuntimeError as exc:
        log.critical("Configuration error: %s", exc)
        sys.exit(1)

    logging.getLogger().setLevel(getattr(logging, settings.log_level, logging.INFO))
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.vm_dir.mkdir(parents=True, exist_ok=True)
    settings.image_dir.mkdir(parents=True, exist_ok=True)

    bot = MiracleVM(settings)
    try:
        bot.run(settings.token, log_handler=None)
    except KeyboardInterrupt:
        log.info("Interrupted, shutting down")


if __name__ == "__main__":
    main()
