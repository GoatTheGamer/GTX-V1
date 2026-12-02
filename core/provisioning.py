"""Getting a machine from "container created" to "usable".

Two jobs live here:

* `create_machine` - try every candidate image for the chosen OS until one
  pulls, starts and answers SSH.  This is why Debian 12 / Ubuntu 22.04 / 24.04
  no longer die on a renamed tag: the next candidate is tried automatically.
* `provision_vps` - for a machine that already exists: wait for it, give the
  guest its hostname, install sshx and drop terminals that died with a reboot.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable

import discord

from core.docker_manager import VPSRuntimeError
from core.store import STATE_OFF, STATE_RUNNING, VPS
from core.ui import vps_ready_embed

if TYPE_CHECKING:  # pragma: no cover
    from bot import MiracleVM

log = logging.getLogger("miracle.provision")

StepHook = Callable[[str, int], None]


@dataclass
class ProvisionResult:
    running: bool = False
    runstate: str = "unknown"
    ssh_ready: bool = False
    hostname: bool = False
    sshx: bool = False
    guest_os: str = ""
    image: str = ""
    ports_tried: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.running and self.ssh_ready


async def notify_owner(bot: "MiracleVM", vps: VPS, embed: discord.Embed) -> bool:
    try:
        user = bot.get_user(vps.owner_id) or await bot.fetch_user(vps.owner_id)
        await user.send(embed=embed)
        return True
    except (discord.HTTPException, AttributeError):
        log.info("Could not DM owner %s about %s", vps.owner_id, vps.name)
        return False


async def wait_running(
    bot: "MiracleVM",
    vps: VPS,
    *,
    timeout: float | None = None,
    on_step: StepHook | None = None,
    percent: tuple[int, int] = (45, 80),
) -> ProvisionResult:
    """Poll the container and the guest SSH port until the machine is usable."""
    timeout = float(timeout or bot.settings.boot_timeout)
    result = ProvisionResult()
    elapsed = 0.0
    step = 5.0
    low, high = percent
    while elapsed < timeout:
        state = await bot.docker.probe(vps)
        result.runstate = state.runstate

        if state.status == "running":
            result.running = True
            if await bot.docker.ssh_ready(vps):
                result.ssh_ready = True
                result.ports_tried = [vps.ssh_port]
                break
            if on_step:
                on_step(
                    f"booted - waiting for sshd on port {vps.ssh_port}",
                    min(high, low + int((high - low) * min(elapsed / max(timeout, 1), 0.9))),
                )
        elif state.status == "paused":
            # Somebody froze it while it was building; stop waiting.
            break
        elif state.status in {"exited", "dead"}:
            # It died: no point in waiting for the whole boot timeout.
            result.runstate = state.runstate
            break

        await asyncio.sleep(step)
        elapsed += step
        if on_step:
            on_step(
                f"booting {result.runstate} ({int(elapsed)}s)",
                min(high, low + int((high - low) * min(elapsed / max(timeout, 1), 0.9))),
            )

    await bot.store.update(vps.name, last_state=result.runstate)
    if not result.running:
        tail = await bot.docker.logs(vps, 15)
        result.errors.append(
            f"The machine is `{result.runstate}` instead of running."
            + (f"\n```{tail[-1200:]}```" if tail else "")
        )
    elif not result.ssh_ready:
        result.errors.append(
            "The machine is up but SSH has not answered yet - give it another minute."
        )
    return result


async def prepare_guest(bot: "MiracleVM", vps: VPS) -> ProvisionResult:
    """Hostname, guest OS, sshx - and forget terminals that died with a reboot."""
    result = ProvisionResult(running=True)
    result.hostname = await bot.docker.set_identity(vps)
    if vps.hostname:
        await bot.store.update(vps.name, hostname=vps.hostname)

    guest_os = await bot.docker.guest_os(vps)
    if guest_os:
        result.guest_os = guest_os
        await bot.store.update(vps.name, guest_os=guest_os)

    if vps.sessions:
        alive = []
        for session in vps.sessions:
            if await bot.docker.session_alive(vps, session.pid):
                alive.append(session)
        if len(alive) != len(vps.sessions):
            await bot.store.drop_sessions(vps.name, keep=alive)
            log.info("Dropped %d dead sshx session(s) on %s", len(vps.sessions) - len(alive), vps.name)

    if bot.settings.sshx_auto_install:
        result.sshx = await bot.docker.install_sshx(vps)
        await bot.store.update(vps.name, sshx_installed=result.sshx)
    return result


async def create_machine(
    bot: "MiracleVM", vps: VPS, *, on_step: StepHook | None = None
) -> ProvisionResult:
    """Try each candidate image for the OS until one really boots."""
    settings = bot.settings
    candidates = list(settings.candidate_images(vps.distro))
    if vps.runner_up and vps.runner_up in candidates:
        candidates.remove(vps.runner_up)
        candidates.insert(0, vps.runner_up)

    result = ProvisionResult()
    attempts: list[str] = []

    for index, image in enumerate(candidates):
        if on_step:
            on_step(f"preparing image `{image}`", 10 + index * 3)
        try:
            used = await bot.docker.create(vps, image)
        except VPSRuntimeError as exc:
            attempts.append(f"`{image}`: {str(exc).splitlines()[0]}")
            try:
                await bot.docker.remove_container(vps)
            except VPSRuntimeError:
                pass
            continue

        vps.image = used
        await bot.store.update(vps.name, image=used, last_state="booting")
        if on_step:
            on_step(f"container started from `{used}`", 30)

        # The first candidate gets the full boot budget; later ones less, so a
        # broken tag cannot stall the deployment for half an hour.
        budget = settings.boot_timeout if index == 0 else max(300, settings.boot_timeout // 2)
        waited = await wait_running(bot, vps, timeout=budget, on_step=on_step)
        result.runstate = waited.runstate
        result.ports_tried = waited.ports_tried

        if waited.running and waited.ssh_ready:
            result.running = True
            result.ssh_ready = True
            result.image = used
            break

        attempts.append(
            f"`{image}`: "
            + (waited.errors[0].splitlines()[0] if waited.errors else "did not answer on SSH")
        )
        try:
            await bot.docker.remove_container(vps)
        except VPSRuntimeError:
            pass

    if not result.running:
        result.errors.append(
            "No image for this OS would boot:\n" + "\n".join(f"- {line}" for line in attempts)
            if attempts
            else "No candidate image booted."
        )
        await bot.store.update(vps.name, state=STATE_OFF, last_state="failed")
        return result

    prepared = await prepare_guest(bot, vps)
    result.hostname = prepared.hostname
    result.sshx = prepared.sshx
    result.guest_os = prepared.guest_os
    await bot.store.update(
        vps.name,
        state=STATE_RUNNING,
        suspend_reason="",
        suspended_at=None,
        sshx_installed=result.sshx or vps.sshx_installed,
    )
    return result


async def provision_vps(
    bot: "MiracleVM",
    vps: VPS,
    *,
    notify: bool = False,
    timeout: float | None = None,
    prepare: bool = True,
    on_step: StepHook | None = None,
) -> ProvisionResult:
    """Wait for an existing machine to be usable, prepare the guest, optionally DM."""
    result = await wait_running(bot, vps, timeout=timeout, on_step=on_step)
    if result.ssh_ready and prepare:
        prepared = await prepare_guest(bot, vps)
        result.hostname = prepared.hostname
        result.sshx = prepared.sshx
        result.guest_os = prepared.guest_os
    if result.running:
        await bot.store.update(vps.name, state=STATE_RUNNING)
    if notify and result.running and result.ssh_ready:
        await notify_owner(bot, vps, vps_ready_embed(vps, bot.settings))
    return result
