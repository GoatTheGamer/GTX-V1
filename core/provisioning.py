"""The "make sure it really came up" routine shared by create, reinstall and
`>repair`.

Every VM is deployed by the same image, so there is nothing to install inside
it: the container applies the root password and the VNC password itself.  All
this module does is watch the machine until it is running, remember its state
and (optionally) tell the owner it is ready.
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

BOOT_TIMEOUT = 90.0


@dataclass
class ProvisionResult:
    running: bool = False
    status: str = "unknown"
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
    """Poll the container until Docker reports it running."""
    result = ProvisionResult()
    elapsed = 0.0
    while elapsed < timeout:
        status = await bot.docker.status(vps.name, vps.node)
        result.status = status
        if status == "running":
            result.running = True
            break
        if status in {"missing", "dead"}:
            break
        await asyncio.sleep(3.0)
        elapsed += 3.0
    if not result.running:
        result.errors.append(
            f"The machine is `{result.status}` instead of running. "
            "Check the container log on the host: `docker logs " + vps.name + "`."
        )
    await bot.store.update(vps.name, last_state=result.status)
    return result


async def provision_vps(
    bot: "MiracleVM",
    vps: VPS,
    *,
    notify: bool = False,
    timeout: float = BOOT_TIMEOUT,
) -> ProvisionResult:
    """Wait for the VM to be up and optionally DM the owner."""
    result = await wait_running(bot, vps, timeout=timeout)
    if notify and result.running:
        await notify_owner(bot, vps, vps_ready_embed(vps, bot.settings))
    return result
