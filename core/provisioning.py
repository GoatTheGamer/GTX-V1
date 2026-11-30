"""The "make it genuinely ready" routine shared by create, reinstall and the
background maintenance loop.

A container that has just started is not yet useful: sshx and tmate have to be
installed inside it.  Doing that in the background keeps `>create` instant and
means a VPS is always one click away from a working browser terminal.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import discord

from core.docker_manager import VPSRuntimeError
from core.store import VPS
from core.ui import info_embed, vps_ready_embed

if TYPE_CHECKING:  # pragma: no cover
    from bot import MiracleVM

log = logging.getLogger("miracle.provision")


@dataclass
class ProvisionResult:
    installed: bool = False
    sshx_url: str | None = None
    tmate_ssh: str | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.installed and not self.errors


async def notify_owner(bot: "MiracleVM", vps: VPS, embed: discord.Embed) -> bool:
    try:
        user = bot.get_user(vps.owner_id) or await bot.fetch_user(vps.owner_id)
        await user.send(embed=embed)
        return True
    except (discord.HTTPException, AttributeError):
        log.info("Could not DM owner %s about %s", vps.owner_id, vps.name)
        return False


async def provision_vps(
    bot: "MiracleVM",
    vps: VPS,
    *,
    start_sshx: bool = True,
    start_tmate: bool = False,
    notify: bool = False,
) -> ProvisionResult:
    """Install the remote-access tools inside a VPS and optionally start them."""

    result = ProvisionResult()

    try:
        await bot.docker.install_tools(vps.name)
    except VPSRuntimeError as exc:
        log.warning("Tool install failed for %s: %s", vps.name, exc)
        result.errors.append(str(exc))
        return result

    result.installed = True
    await bot.store.update(vps.name, tools_ready=True)

    if start_sshx:
        try:
            result.sshx_url = await bot.docker.start_sshx(vps.name)
        except VPSRuntimeError as exc:
            log.warning("sshx failed for %s: %s", vps.name, exc)
            result.errors.append(str(exc))
        else:
            await bot.store.update(vps.name, sshx_url=result.sshx_url)

    if start_tmate:
        try:
            session = await bot.docker.start_tmate(vps.name)
        except VPSRuntimeError as exc:
            log.warning("tmate failed for %s: %s", vps.name, exc)
            result.errors.append(str(exc))
        else:
            result.tmate_ssh = session.get("ssh")
            await bot.store.update(
                vps.name, tmate_ssh=result.tmate_ssh, tmate_web=session.get("web")
            )

    if notify:
        if result.sshx_url:
            await notify_owner(bot, vps, vps_ready_embed(vps, result.sshx_url))
        elif result.installed:
            await notify_owner(
                bot,
                vps,
                info_embed(
                    "Your VPS is ready",
                    f"`{vps.name}` is online. Open the panel with `>manage` and use the "
                    "**SSHX** button for a browser terminal.",
                ),
            )

    return result
