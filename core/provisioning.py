"""The "make sure it really came up" routine shared by create, reinstall and
`>repair`.

A machine is ready when QEMU reports the guest as running and its SSH port
answers.  Nothing is installed inside the guest: cloud-init applies the root
password and enables SSH on the first boot.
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

BOOT_TIMEOUT = 120.0


@dataclass
class ProvisionResult:
    running: bool = False
    runstate: str = "unknown"
    ssh_ready: bool = False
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
    bot: "MiracleVM", vps: VPS, *, timeout: float = BOOT_TIMEOUT
) -> ProvisionResult:
    """Poll QEMU and the SSH port until the machine is reachable."""
    result = ProvisionResult()
    elapsed = 0.0
    while elapsed < timeout:
        state = await bot.qemu.probe(vps)
        result.runstate = state.runstate
        if state.runstate == "running":
            result.running = True
            if await bot.qemu.ssh_ready(vps):
                result.ssh_ready = True
                break
        if state.runstate in {"crashed", "stopped"}:
            break
        await asyncio.sleep(3.0)
        elapsed += 3.0

    if not result.running:
        tail = await bot.qemu.console_tail(vps, 10)
        result.errors.append(
            f"The machine is `{result.runstate}` instead of running."
            + (f"\n```{tail}```" if tail else "")
        )
    elif not result.ssh_ready:
        # Booted but sshd has not answered yet: not a failure, just slow.
        result.errors.append(
            "The machine is up but SSH has not answered yet — give it another minute."
        )
    await bot.store.update(vps.name, last_state=result.runstate)
    return result


async def provision_vps(
    bot: "MiracleVM",
    vps: VPS,
    *,
    notify: bool = False,
    timeout: float = BOOT_TIMEOUT,
) -> ProvisionResult:
    """Wait for the machine to be usable and optionally DM the owner."""
    result = await wait_running(bot, vps, timeout=timeout)
    if notify and result.running and result.ssh_ready:
        await notify_owner(bot, vps, vps_ready_embed(vps, bot.settings))
    return result
