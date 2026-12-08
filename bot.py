"""Miracle VM — Discord-managed Incus Linux system containers with SSHX.

Containers share the host kernel; they are not KVM virtual machines. Docker
and KVM are not used by the active VPS engine.
"""

from __future__ import annotations

import asyncio
import logging
import sys

import discord
from discord.ext import commands

from core import emoji
from core.config import Settings
from core.incus_manager import IncusManager, VPSRuntimeError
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
        self.docker = IncusManager(settings)
        self.started_at = utcnow()
        self.engine_version = "unavailable"
        self._recovery: set[asyncio.Task] = set()

    # ------------------------------------------------------------- lifecycle
    async def setup_hook(self) -> None:
        emoji.check()
        await self.store.load()
        self.engine_version = await self.docker.version()
        log.info("Incus engine: %s", self.engine_version)
        for problem in await self.docker.diagnose():
            log.warning("Engine problem: %s", problem)

        for extension in EXTENSIONS:
            await self.load_extension(extension)
        log.info("Loaded %d extension(s)", len(EXTENSIONS))

        # Persistent panels: one registered view per stored machine, so the
        # buttons keep working after a restart instead of "session expired".
        restored = 0
        for vps in self.store.all():
            try:
                view = ManageView(self, vps.name)
                view.apply_state(None, suspended=vps.is_suspended)
                self.add_view(view)
                restored += 1
            except ValueError:
                log.warning("Could not restore the panel for %s", vps.name)
        log.info("Restored %d control panel(s)", restored)

    async def on_ready(self) -> None:
        user = self.user
        log.info("Miracle VM1 online as %s (id=%s)", user, getattr(user, "id", "?"))
        if user is not None:
            set_brand_icon(self.store.meta_get("brand_logo") or user.display_avatar.url)
            from core.ui import set_brand_name
            set_brand_name(self.store.meta_get("brand_name") or "Miracle VM1")
        # A host reboot stops nothing (the container restarts itself), but the
        # guest still needs its hostname and sshx again.
        for vps in self.store.all():
            if vps.state == "running":
                self.schedule_recovery(vps.name)
        try:
            await self.change_presence(
                activity=discord.Activity(
                    type=discord.ActivityType.watching, name="the machine fleet · >help"
                )
            )
        except discord.HTTPException:
            pass

    # --------------------------------------------------------------- helpers
    def is_staff(self, user: discord.abc.User) -> bool:
        return user.id == self.settings.owner_id or self.store.is_admin(user.id)

    def can_manage(self, user: discord.abc.User, vps: VPS) -> bool:
        return user.id == vps.owner_id or self.is_staff(user)

    async def limit_sessions(self, vps: VPS) -> int:
        """Trim the oldest terminal when SSHX_MAX_SESSIONS is set.  0 = no limit."""
        limit = self.settings.sshx_max_sessions
        sessions = sorted(vps.sessions, key=lambda item: item.started_at)
        if not limit or len(sessions) <= limit:
            return 0
        doomed = sessions[: len(sessions) - limit]
        for session in doomed:
            try:
                await self.docker.stop_session(vps, session.pid)
            except VPSRuntimeError:
                log.debug("Could not stop session %s", session.id, exc_info=True)
        keep = [session for session in sessions if session not in doomed]
        await self.store.drop_sessions(vps.name, keep=keep)
        return len(doomed)

    # ------------------------------------------------------------------ panel
    @property
    def log_path(self):
        """The file the bot logs to (`data/miracle.log`)."""
        return self.settings.data_dir / "miracle.log"

    def default_hostname(self) -> str:
        """Hostname new machines get (`>default hostname <name>` sets it)."""
        return self.store.default_hostname.strip()

    async def close(self) -> None:
        await super().close()

    def schedule_recovery(self, name: str) -> None:
        """After a boot/resume, restore hostname + sshx once SSH is up."""
        task = asyncio.create_task(self._recover(name))
        self._recovery.add(task)
        task.add_done_callback(self._recovery.discard)

    async def _recover(self, name: str) -> None:
        from core.provisioning import provision_vps

        vps = self.store.get(name)
        if vps is None:
            return
        try:
            await provision_vps(self, vps, notify=False)
        except Exception:  # noqa: BLE001 - recovery is best effort
            log.warning("Guest recovery failed for %s", name, exc_info=True)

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
                    "Bad command", f"{error}\nUse `{ctx.prefix}help` to see the syntax."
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

    # A real log file, so `>logs all` in Discord can show what the bot did even
    # when it runs under systemd.  Rotated, so it can never fill the disk.
    try:
        from logging.handlers import RotatingFileHandler

        handler = RotatingFileHandler(
            settings.data_dir / "miracle.log",
            maxBytes=2_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)-8s %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        logging.getLogger().addHandler(handler)
    except OSError as exc:  # read-only data dir: keep logging to the console
        log.warning("Could not open the log file: %s", exc)

    bot = MiracleVM(settings)
    try:
        bot.run(settings.token, log_handler=None)
    except KeyboardInterrupt:
        log.info("Interrupted, shutting down")


if __name__ == "__main__":
    main()
