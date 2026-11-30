"""Background work: renewals, expiry handling and tool maintenance."""

from __future__ import annotations

import logging
from datetime import timedelta

import discord
from discord.ext import commands, tasks

from core.docker_manager import VPSRuntimeError
from core.provisioning import provision_vps
from core.store import VPS
from core.ui import error_embed, info_embed
from core.utils import iso, utcnow

log = logging.getLogger("miracle.tasks")


class Renewals(commands.Cog):
    """Keeps expiry dates honest and makes sure every VPS has its tools."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._notified: set[tuple[str, str]] = set()
        self.renew_loop.start()
        self.maintain_loop.start()

    def cog_unload(self) -> None:
        self.renew_loop.cancel()
        self.maintain_loop.cancel()

    # ------------------------------------------------------------- renewals
    @tasks.loop(minutes=30)
    async def renew_loop(self) -> None:
        await self._tick()

    @renew_loop.before_loop
    async def _wait_until_ready(self) -> None:
        await self.bot.wait_until_ready()

    @renew_loop.error
    async def _on_error(self, error: Exception) -> None:
        log.error("Renewal loop crashed: %s", error, exc_info=error)

    async def _tick(self) -> None:
        settings = self.bot.settings
        ttl_days = settings.vps_ttl_days
        now = utcnow()
        live_names = {vps.name for vps in self.bot.store.all()}
        self._notified = {key for key in self._notified if key[0] in live_names}

        for vps in self.bot.store.all():
            expires = vps.expires_dt()
            if expires is None:
                await self.bot.store.update(vps.name, expires_at=iso(now + timedelta(days=ttl_days)))
                continue

            if vps.renew:
                if expires < now + timedelta(days=max(1, ttl_days // 2)):
                    await self.bot.store.update(
                        vps.name, expires_at=iso(now + timedelta(days=ttl_days))
                    )
                continue

            remaining = expires - now
            if remaining.total_seconds() <= 0:
                key = (vps.name, "expired")
                if key in self._notified:
                    continue
                self._notified.add(key)
                try:
                    await self.bot.docker.stop(vps.name, vps.node)
                except VPSRuntimeError:
                    log.warning("Could not stop expired VPS %s", vps.name, exc_info=True)
                await self._notify(
                    vps,
                    error_embed(
                        "Your VPS expired",
                        f"`{vps.name}` reached its expiry date and was stopped. "
                        "The disk is kept. Ask staff to run the renew command to bring it back.",
                    ),
                )
            elif remaining <= timedelta(days=3):
                key = (vps.name, "soon")
                if key in self._notified:
                    continue
                self._notified.add(key)
                await self._notify(
                    vps,
                    info_embed(
                        "Your VPS expires soon",
                        f"`{vps.name}` expires <t:{int(expires.timestamp())}:R>. "
                        "Ask staff to enable auto-renew if you want to keep it.",
                    ),
                )

    # ----------------------------------------------------------- maintenance
    @tasks.loop(minutes=15)
    async def maintain_loop(self) -> None:
        """Install sshx on any running VPS that is still missing it.

        This is what makes "sshx is not created after deployment" self-healing:
        the first attempt happens in the background right after `>create`, and
        anything that failed is retried here.
        """
        for vps in self.bot.store.all():
            if vps.sshx_url and vps.tools_ready:
                continue
            created = vps.created_dt()
            if created is not None and (utcnow() - created) < timedelta(minutes=2):
                continue
            status = await self.bot.docker.status(vps.name, vps.node)
            if status != "running":
                continue
            log.info("Maintenance: provisioning tools for %s", vps.name)
            try:
                await provision_vps(self.bot, vps, start_sshx=True, notify=True)
            except Exception:
                log.exception("Maintenance failed for %s", vps.name)

    @maintain_loop.before_loop
    async def _wait_maintain(self) -> None:
        await self.bot.wait_until_ready()

    @maintain_loop.error
    async def _maintain_error(self, error: Exception) -> None:
        log.error("Maintenance loop crashed: %s", error, exc_info=error)

    async def _notify(self, vps: VPS, embed: discord.Embed) -> None:
        try:
            user = self.bot.get_user(vps.owner_id) or await self.bot.fetch_user(vps.owner_id)
            await user.send(embed=embed)
        except (discord.HTTPException, AttributeError):
            log.info("Could not notify owner %s about %s", vps.owner_id, vps.name)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Renewals(bot))
