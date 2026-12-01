"""The "make sure it really came up" routine shared by create, reinstall and
`>repair`.

A machine is ready when its container is running and the guest's SSH port
answers.  Once SSH is up the bot also gives the guest its `MIRACLE...` hostname
and installs `sshx` inside it, so a browser terminal is always one click away.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import discord

from core.store import VPS
from core.ui import vps_ready_embed

if TYPE_CHECKING:  # pragma: no cover
    from bot import MiracleVM

log = logging.getLogger("miracle.provision")


@dataclass
class ProvisionResult:
    running: bool = False
    runstate: str = "unknown"
    ssh_ready: bool = False
    hostname: bool = False
    sshx: bool = False
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.running and not self.errors


async def notify_owner(bot: "MiracleVM", vps: VPS, embed: discord.Embed) -> bool:
    try:
        user = bot.get_user(vps.owner_id) or await bot.fetch_user(vps.owner_id)
        await user.send(embed=embed)
        return True
    except (discord.HTTPException, AttributeError):
        log.info("Could not DM owner %s about %s", vps.owner_id, vps.name)
        return False


async def wait_running(
    bot: "MiracleVM", vps: VPS, *, timeout: float | None = None
) -> ProvisionResult:
    """Poll the container and the guest SSH port until the machine is usable."""
    timeout = float(timeout or bot.settings.boot_timeout)
    result = ProvisionResult()
    elapsed = 0.0
    step = 5.0
    while elapsed < timeout:
        state = await bot.docker.probe(vps)
        result.runstate = state.runstate
        if state.status == "running":
            result.running = True
            if await bot.docker.ssh_ready(vps):
                result.ssh_ready = True
                break
        elif state.status == "paused":
            # Somebody froze it while it was building; stop waiting.
            break
        await asyncio.sleep(step)
        elapsed += step

    if not result.running:
        tail = await bot.docker.logs(vps, 15)
        result.errors.append(
            f"The machine is `{result.runstate}` instead of running."
            + (f"\n```{tail[-1200:]}```" if tail else "")
        )
    elif not result.ssh_ready:
        result.errors.append(
            "The machine is up but SSH has not answered yet — give it another minute."
        )
    await bot.store.update(vps.name, last_state=result.runstate)
    return result


async def prepare_guest(bot: "MiracleVM", vps: VPS) -> ProvisionResult:
    """Set the guest hostname and install sshx inside it (best effort)."""
    result = ProvisionResult(running=True)
    result.hostname = await bot.docker.set_identity(vps)
    if vps.hostname:
        await bot.store.update(vps.name, hostname=vps.hostname)
    if bot.settings.sshx_auto_install:
        result.sshx = await bot.docker.install_sshx(vps)
        await bot.store.update(vps.name, sshx_installed=result.sshx)
    return result


async def provision_vps(
    bot: "MiracleVM",
    vps: VPS,
    *,
    notify: bool = False,
    timeout: float | None = None,
    prepare: bool = True,
) -> ProvisionResult:
    """Wait for the machine to be usable, prepare the guest, optionally DM."""
    result = await wait_running(bot, vps, timeout=timeout)
    if result.ssh_ready and prepare:
        prepared = await prepare_guest(bot, vps)
        result.hostname = prepared.hostname
        result.sshx = prepared.sshx
    if result.running:
        await bot.store.update(vps.name, state="running")
    if notify and result.running and result.ssh_ready:
        await notify_owner(bot, vps, vps_ready_embed(vps, bot.settings))
    return result
