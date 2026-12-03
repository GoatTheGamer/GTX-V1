"""Background work: the exit detector, the QEMU guard and renewals.

Two protections, both ending in the same place - a frozen machine:

* **exit detector** - if a machine that should be running stops (somebody typed
  `poweroff`, the guest crashed, the container was killed), it is paused and
  marked suspended instead of being left dead.
* **QEMU guard** - if QEMU is installed or running *inside* the guest (a nested
  hypervisor would eat the machine's own CPU and RAM), the machine is paused
  and staff are told.  Only QEMU is watched.

Detection is precise: Docker restarts an `unless-stopped` container after an
in-guest shutdown, which bumps `RestartCount`.  A jump in that counter is an
exit attempt.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import discord
from discord.ext import commands, tasks

from core.docker_manager import VPSRuntimeError
from core.store import STATE_RUNNING, STATE_SUSPENDED, VPS
from core.ui import error_embed, info_embed, qemu_suspended_embed, suspended_embed
from core.utils import iso, parse_dt, utcnow

log = logging.getLogger("miracle.tasks")

EXIT_REASONS = {
    "shutdown": "the guest was powered off from inside (shutdown, halt or poweroff)",
    "crashed": "the machine crashed or restarted itself",
    "stopped": "the container stopped",
    "suspended": "the machine was paused outside the panel",
}

# A freshly deployed machine needs a moment before being "down" counts.
GRACE_SECONDS = 240


class Protection(commands.Cog):
    """Keeps expiry dates honest, watches for exits and for QEMU."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._notified: set[tuple[str, str]] = set()
        self._qemu_seen_at: dict[str, float] = {}
        self._sshx_attempts: dict[str, float] = {}
        self.watch_loop.start()
        self.renew_loop.start()
        self.sshx_loop.start()
        if self.bot.settings.qemu_guard:
            self.qemu_loop.start()

    def cog_unload(self) -> None:
        self.watch_loop.cancel()
        self.renew_loop.cancel()
        self.sshx_loop.cancel()
        if self.qemu_loop.is_running():
            self.qemu_loop.cancel()

    # ------------------------------------------------------------ exit watch
    @tasks.loop(seconds=20)
    async def watch_loop(self) -> None:
        await self._watch_tick()

    @watch_loop.before_loop
    async def _wait_ready(self) -> None:
        while not self.bot.is_ready():
            await asyncio.sleep(5)
        self.watch_loop.change_interval(seconds=self.bot.settings.watch_interval)

    @watch_loop.error
    async def _watch_error(self, error: Exception) -> None:
        log.error("Watchdog crashed: %s", error, exc_info=error)

    async def _watch_tick(self) -> None:
        if not self.bot.settings.suspend_on_exit:
            return
        now = utcnow()
        for vps in self.bot.store.all():
            if vps.state != STATE_RUNNING:
                continue
            created = vps.created_dt()
            if created is not None and (now - created).total_seconds() < GRACE_SECONDS:
                continue
            state = await self.bot.docker.probe(vps)

            if state.status == "paused":
                await self.bot.store.update(
                    vps.name,
                    state=STATE_SUSPENDED,
                    suspend_reason="paused outside the panel",
                    suspended_at=vps.suspended_at or iso(now),
                )
                continue

            if state.status == "running" and state.restarts <= vps.restarts_seen:
                if state.restarts != vps.restarts_seen:
                    await self.bot.store.update(vps.name, restarts_seen=state.restarts)
                continue

            reason = EXIT_REASONS.get(state.runstate)
            if state.status == "running" and state.restarts > vps.restarts_seen:
                reason = (
                    "the guest tried to power off, was restarted by Docker and has been frozen"
                )
            if reason is None:
                continue
            await self._suspend(vps, reason, restarts=state.restarts)

    async def _suspend(self, vps: VPS, reason: str, *, restarts: int = 0) -> None:
        try:
            await self.bot.docker.suspend(vps)
        except VPSRuntimeError:
            log.warning("Could not freeze %s before suspending it", vps.name, exc_info=True)
        await self.bot.store.update(
            vps.name,
            state=STATE_SUSPENDED,
            suspend_reason=reason,
            suspended_at=iso(utcnow()),
            exit_events=vps.exit_events + 1,
            restarts_seen=max(restarts, vps.restarts_seen),
            last_state="suspended",
        )
        log.warning("Exit detected on %s (%s) - suspended", vps.name, reason)
        await self._alert(vps, suspended_embed(vps, reason), "exit detector triggered")

    # ------------------------------------------------------------- qemu guard
    @tasks.loop(seconds=90)
    async def qemu_loop(self) -> None:
        await self._qemu_tick()

    @qemu_loop.before_loop
    async def _wait_qemu(self) -> None:
        while not self.bot.is_ready():
            await asyncio.sleep(5)
        self.qemu_loop.change_interval(seconds=self.bot.settings.qemu_interval)

    @qemu_loop.error
    async def _qemu_error(self, error: Exception) -> None:
        log.error("QEMU guard crashed: %s", error, exc_info=error)

    def _guard_sleeping(self, vps: VPS, now) -> bool:
        """True while a machine is still inside its post-boot quiet window.

        This is the fix for "it gets suspended while it is being deployed":
        the deployment itself is QEMU running in the container, so the guard
        must not look at a machine until `QEMU_GRACE` seconds after it booted
        (or after it was resumed / resized).
        """
        until = parse_dt(vps.qemu_skip_until)
        if until is None:
            created = vps.created_dt()
            if created is not None:
                until = created + timedelta(seconds=self.bot.settings.qemu_grace)
        return bool(until and now < until)

    async def _qemu_tick(self) -> None:
        now = utcnow()
        for vps in self.bot.store.all():
            if vps.state != STATE_RUNNING or vps.is_suspended:
                continue
            if self._guard_sleeping(vps, now):
                continue
            state = await self.bot.docker.probe(vps)
            if state.status != "running":
                continue
            found = await self.bot.docker.qemu_check(vps)
            if not found:
                continue
            await self._qemu_found(vps, found)

    async def _qemu_found(self, vps: VPS, found: str) -> None:
        await self.bot.store.update(
            vps.name,
            qemu_flagged_at=iso(utcnow()),
            state=STATE_SUSPENDED,
            suspend_reason=f"qemu detected inside the guest ({found})",
            suspended_at=iso(utcnow()),
            last_state="suspended",
        )
        try:
            await self.bot.docker.suspend(vps)
        except VPSRuntimeError:
            log.warning("Could not freeze %s after the qemu guard fired", vps.name, exc_info=True)
        log.warning("QEMU (%s) found inside %s - suspended", found, vps.name)
        await self._alert(vps, qemu_suspended_embed(vps, found), "qemu guard triggered")

    async def _alert(self, vps: VPS, embed: discord.Embed, headline: str) -> None:
        try:
            owner = self.bot.get_user(vps.owner_id) or await self.bot.fetch_user(vps.owner_id)
            await owner.send(embed=embed)
        except (discord.HTTPException, AttributeError):
            log.info("Could not notify owner %s about %s", vps.owner_id, vps.name)

        channel_id = self.bot.settings.alert_channel
        if channel_id:
            channel = self.bot.get_channel(channel_id)
            if channel is not None:
                try:
                    await channel.send(content=f"<@{vps.owner_id}> - {headline}", embed=embed)
                except discord.HTTPException:
                    pass

    # ------------------------------------------------------ sshx retry loop
    @tasks.loop(minutes=5)
    async def sshx_loop(self) -> None:
        await self._sshx_tick()

    @sshx_loop.before_loop
    async def _wait_sshx(self) -> None:
        while not self.bot.is_ready():
            await asyncio.sleep(5)

    @sshx_loop.error
    async def _sshx_error(self, error: Exception) -> None:
        log.error("sshx retry loop crashed: %s", error, exc_info=error)

    async def _sshx_tick(self) -> None:
        """Install sshx on machines whose boot-time install did not happen.

        A fresh guest sometimes has no network (or no curl) in the first
        seconds, so the boot-time install fails silently.  Retrying here - and
        again the moment a terminal is opened - is why sshx is always there.
        """
        if not self.bot.settings.sshx_auto_install:
            return
        now = utcnow()
        for vps in self.bot.store.all():
            if vps.state != STATE_RUNNING or vps.is_suspended or vps.sshx_installed:
                continue
            created = vps.created_dt()
            if created is not None and (now - created).total_seconds() < 60:
                continue
            last = self._sshx_attempts.get(vps.name)
            if last and now.timestamp() - last < 600:
                continue
            self._sshx_attempts[vps.name] = now.timestamp()
            state = await self.bot.docker.probe(vps)
            if state.status != "running":
                continue
            try:
                ok, detail = await self.bot.docker.ensure_sshx(vps)
            except Exception:  # noqa: BLE001 - never let the loop die
                log.warning("sshx retry crashed on %s", vps.name, exc_info=True)
                continue
            if ok:
                await self.bot.store.update(vps.name, sshx_installed=True)
                log.info("sshx installed on %s by the retry loop", vps.name)
            else:
                log.info("sshx still missing on %s: %s", vps.name, (detail or '')[:200])

    # ------------------------------------------------------------- renewals
    @tasks.loop(minutes=30)
    async def renew_loop(self) -> None:
        await self._renew_tick()

    @renew_loop.before_loop
    async def _wait_renew(self) -> None:
        while not self.bot.is_ready():
            await asyncio.sleep(5)

    @renew_loop.error
    async def _renew_error(self, error: Exception) -> None:
        log.error("Renewal loop crashed: %s", error, exc_info=error)

    async def _renew_tick(self) -> None:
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
                    await self.bot.docker.stop(vps)
                except VPSRuntimeError:
                    log.warning("Could not stop expired machine %s", vps.name, exc_info=True)
                await self.bot.store.update(vps.name, state="off")
                await self._notify(
                    vps,
                    error_embed(
                        "Your machine expired",
                        f"`{vps.name}` reached its expiry date and was powered off. "
                        "The disk is kept. Ask staff to renew it to bring it back.",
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
                        "Your machine expires soon",
                        f"`{vps.name}` expires <t:{int(expires.timestamp())}:R>. "
                        "Ask staff to enable auto-renew if you want to keep it.",
                    ),
                )

    async def _notify(self, vps: VPS, embed: discord.Embed) -> None:
        try:
            user = self.bot.get_user(vps.owner_id) or await self.bot.fetch_user(vps.owner_id)
            await user.send(embed=embed)
        except (discord.HTTPException, AttributeError):
            log.info("Could not notify owner %s about %s", vps.owner_id, vps.name)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Protection(bot))
