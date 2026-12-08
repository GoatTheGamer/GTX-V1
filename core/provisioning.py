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
from core.store import STATE_INSTALLING, STATE_OFF, STATE_RUNNING, VPS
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
    sshx_detail: str = ""
    banner: bool = False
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

    # The premium login banner: shown on login, on every new terminal and on
    # `clear`, always with the machine's hostname in it.
    result.banner = await bot.docker.install_banner(vps)

    if bot.settings.sshx_auto_install:
        result.sshx, result.sshx_detail = await bot.docker.ensure_sshx(vps)
        await bot.store.update(vps.name, sshx_installed=result.sshx)
        if not result.sshx:
            # Not fatal: it is retried every few minutes and again the moment
            # somebody opens a terminal.  Keep the reason for the owner.
            log.warning(
                "sshx install on %s failed: %s", vps.name, result.sshx_detail[:400]
            )
    return result


async def create_machine(
    bot: "MiracleVM", vps: VPS, *, on_step: StepHook | None = None
) -> ProvisionResult:
    """Try each candidate image for the OS until one really boots."""
    settings = bot.settings
    candidates = list(settings.candidate_images(vps.distro))
    if hasattr(bot.docker, "resize_resources"):
        # Incus resolves official OS images directly; legacy Docker image fallback
        # tags are not applicable to the system-container backend.
        candidates = candidates[:1]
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
    result.sshx_detail = prepared.sshx_detail
    result.banner = prepared.banner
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
        result.sshx_detail = prepared.sshx_detail
        result.guest_os = prepared.guest_os
    if result.running:
        await bot.store.update(vps.name, state=STATE_RUNNING)
    if notify and result.running and result.ssh_ready:
        await notify_owner(bot, vps, vps_ready_embed(vps, bot.settings))
    return result


async def resize_machine(
    bot: "MiracleVM",
    vps: VPS,
    *,
    ram: int,
    cores: int,
    disk: int,
    on_step: StepHook | None = None,
) -> ProvisionResult:
    """Re-cut one machine with new RAM / CPU / disk, keeping its disk.

    A container's resources are fixed at creation, so the machine is rebuilt
    on the same volume: the guest keeps its files, but gets the new size.
    The old numbers are put back if the new container refuses to boot.
    """
    settings = bot.settings
    result = ProvisionResult()
    old = (vps.ram, vps.cores, vps.disk)

    # Incus can adjust container limits in place. Never delete/recreate its
    # root disk during a resize, because that would destroy user data.
    if hasattr(bot.docker, "resize_resources"):
        def incus_step(text: str, percent: int) -> None:
            if on_step:
                on_step(text, percent)
        incus_step("closing SSHX sessions", 10)
        for session in vps.live_sessions:
            try:
                await bot.docker.stop_session(vps, session.pid)
            except VPSRuntimeError:
                pass
        await bot.store.drop_sessions(vps.name, keep=[])
        try:
            incus_step("applying Incus RAM / CPU / disk limits", 35)
            await bot.docker.resize_resources(vps, ram=ram, cores=cores, disk=disk)
            await bot.store.update(vps.name, ram=ram, cores=cores, disk=disk, state=STATE_INSTALLING)
            waited = await wait_running(bot, vps, timeout=settings.boot_timeout, on_step=on_step)
            result.running, result.ssh_ready, result.runstate = waited.running, waited.ssh_ready, waited.runstate
            result.ports_tried = waited.ports_tried
            if not (waited.running and waited.ssh_ready):
                result.errors.extend(waited.errors or ["Container did not return after resizing."])
                await bot.store.update(vps.name, state=STATE_OFF, last_state="resize-failed")
                return result
            incus_step("refreshing hostname and SSHX", 85)
            prepared = await prepare_guest(bot, vps)
            result.hostname, result.sshx, result.sshx_detail = prepared.hostname, prepared.sshx, prepared.sshx_detail
            result.banner, result.guest_os = prepared.banner, prepared.guest_os
            await bot.store.update(vps.name, state=STATE_RUNNING, suspend_reason="", suspended_at=None)
            return result
        except VPSRuntimeError as exc:
            result.errors.append(str(exc))
            await bot.store.update(vps.name, ram=old[0], cores=old[1], disk=old[2], state=STATE_OFF, last_state="resize-failed")
            return result

    def step(text: str, percent: int) -> None:
        if on_step:
            on_step(text, percent)

    step("closing terminals before the resize", 6)
    for session in vps.live_sessions:
        try:
            await bot.docker.stop_session(vps, session.pid)
        except VPSRuntimeError:
            pass
    await bot.store.drop_sessions(vps.name, keep=[])

    step(f"re-cutting the machine - {ram} MB · {cores} vCPU · {disk} GB", 14)
    await bot.store.update(
        vps.name, ram=ram, cores=cores, disk=disk, state=STATE_INSTALLING
    )
    try:
        await bot.docker.remove_container(vps)
        await bot.docker.create(vps)
    except VPSRuntimeError as exc:
        result.errors.append(str(exc))
        await bot.store.update(
            vps.name, ram=old[0], cores=old[1], disk=old[2], state=STATE_OFF
        )
        try:
            await bot.docker.create(vps)
            step("restored the previous specification", 20)
        except VPSRuntimeError:
            pass
        return result

    step("booting on the new specification", 35)
    waited = await wait_running(bot, vps, timeout=settings.boot_timeout, on_step=on_step)
    result.running = waited.running
    result.ssh_ready = waited.ssh_ready
    result.runstate = waited.runstate
    result.ports_tried = waited.ports_tried
    if not (waited.running and waited.ssh_ready):
        result.errors.extend(
            waited.errors or ["The machine did not come back after the change."]
        )
        await bot.store.update(vps.name, state=STATE_OFF, last_state="resize-failed")
        return result

    step("applying the new size inside the guest", 88)
    prepared = await prepare_guest(bot, vps)
    result.hostname = prepared.hostname
    result.sshx = prepared.sshx
    result.sshx_detail = prepared.sshx_detail
    result.banner = prepared.banner
    result.guest_os = prepared.guest_os
    await bot.store.update(
        vps.name, state=STATE_RUNNING, suspend_reason="", suspended_at=None
    )
    return result
