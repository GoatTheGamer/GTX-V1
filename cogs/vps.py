"""Machine lifecycle: `>create` wizard, animated deploy, panel, terminals, power.

Access is sshx only - there is no SSH command, no SSH port in any embed and no
VNC anywhere.  Every `sshx` call (or every NEW TERMINAL press) starts an extra
session inside the same machine and leaves the existing ones running.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Optional

import discord
from discord.ext import commands

from core.checks import is_staff
from core.distros import distro_choices, get_distro
from core.docker_manager import VPSRuntimeError, random_password, random_vm_name
from core.emoji import icon
from core.provisioning import create_machine, provision_vps
from core.store import (
    STATE_INSTALLING,
    STATE_OFF,
    STATE_RUNNING,
    STATE_SUSPENDED,
    Session,
    VPS,
)
from core.ui import (
    ConfirmView,
    DeployAnimator,
    ManageView,
    create_prompt_embed,
    error_embed,
    info_embed,
    ok_embed,
    sessions_embed,
    stats_embed,
    suspended_embed,
    terminal_embed,
    truncate,
    vps_manage_embed,
    vps_ready_embed,
    warn_embed,
)
from core.utils import iso, utcnow

log = logging.getLogger("miracle.vps")


# ---------------------------------------------------------------------------
# >create @user  ->  pick the OS and the node  ->  deploy (animated)
# ---------------------------------------------------------------------------
class CreateView(discord.ui.View):
    """One spec for everybody: the only choices are the OS and the node."""

    def __init__(
        self,
        cog: "VPSCog",
        author: discord.abc.User,
        member: discord.Member,
        distro_key: str,
        node: str,
    ) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.author = author
        self.member = member
        self.distro_key = distro_key
        self.node = node
        settings = cog.bot.settings

        os_select = discord.ui.Select(
            placeholder="Choose the operating system…",
            row=0,
            options=[
                discord.SelectOption(
                    label=distro.label,
                    value=distro.key,
                    description=distro.release,
                    default=distro.key == distro_key,
                )
                for distro in distro_choices()
            ],
        )
        os_select.callback = self._choose_os
        self.add_item(os_select)

        if settings.multi_node:
            node_select = discord.ui.Select(
                placeholder="Choose the node…",
                row=1,
                options=[
                    discord.SelectOption(
                        label=item.label,
                        value=item.name,
                        description=(item.docker_host or "local Docker")[:100],
                        default=item.name == node,
                    )
                    for item in settings.nodes
                ],
            )
            node_select.callback = self._choose_node
            self.add_item(node_select)

        deploy = discord.ui.Button(
            label="Deploy", emoji=icon("rocket"), style=discord.ButtonStyle.success, row=2
        )
        deploy.callback = self._deploy
        self.add_item(deploy)

        cancel = discord.ui.Button(
            label="Cancel", emoji=icon("error"), style=discord.ButtonStyle.secondary, row=2
        )
        cancel.callback = self._cancel
        self.add_item(cancel)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await interaction.response.send_message(
                "Run `create` yourself to deploy a machine.", ephemeral=True
            )
            return False
        return True

    def summary(self) -> discord.Embed:
        return create_prompt_embed(
            self.member,
            settings=self.cog.bot.settings,
            distro=self.distro_key,
            node=self.node,
        )

    async def _choose_os(self, interaction: discord.Interaction) -> None:
        self.distro_key = interaction.data["values"][0]  # type: ignore[index]
        await interaction.response.edit_message(embed=self.summary(), view=self)

    async def _choose_node(self, interaction: discord.Interaction) -> None:
        self.node = interaction.data["values"][0]  # type: ignore[index]
        await interaction.response.edit_message(embed=self.summary(), view=self)

    async def _cancel(self, interaction: discord.Interaction) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        self.stop()
        await interaction.response.edit_message(
            embed=info_embed("Cancelled", "Nothing was deployed."), view=self
        )

    async def _deploy(self, interaction: discord.Interaction) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        await interaction.response.edit_message(view=self)
        self.stop()
        await self.cog.deploy(
            self.member,
            self.distro_key,
            node=self.node,
            channel=interaction.channel,
        )


class VPSCog(commands.Cog):
    """Everything a member (or staff) can do with a machine."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # --------------------------------------------------------------- helpers
    async def _resolve_vps(
        self, ctx: commands.Context, member: Optional[discord.Member] = None
    ) -> Optional[VPS]:
        if member is not None and member.id != ctx.author.id:
            if not self.bot.is_staff(ctx.author):
                await ctx.reply(
                    embed=error_embed("Not allowed", "Only staff can act on another member's machine."),
                    mention_author=False,
                )
                return None
        target = member or ctx.author
        vps = self.bot.store.vps_for(target.id)
        if vps is None:
            who = "You don't" if target.id == ctx.author.id else f"{target.mention} doesn't"
            await ctx.reply(
                embed=info_embed(
                    "No machine found",
                    f"{who} have a machine yet. Staff can deploy one with "
                    f"`{ctx.prefix}create {target.mention}`.",
                ),
                mention_author=False,
            )
            return None
        return vps

    def _unique_name(self) -> str:
        prefix = self.bot.settings.container_prefix
        for _ in range(50):
            name = random_vm_name(prefix)
            if self.bot.store.get(name) is None:
                return name
        raise VPSRuntimeError("Could not generate a unique machine name.")

    async def _send_panel(
        self, destination: discord.abc.Messageable, vps: VPS
    ) -> Optional[discord.Message]:
        state = await self.bot.docker.probe(vps)
        stats = None
        if state.status == "running" and not vps.is_suspended:
            try:
                stats = await self.bot.docker.guest_stats(vps)
            except VPSRuntimeError:
                stats = None
        view = ManageView(self.bot, vps.name)
        view.apply_state(state, suspended=vps.is_suspended)
        try:
            return await destination.send(
                embed=vps_manage_embed(vps, state, self.bot.settings, stats), view=view
            )
        except discord.HTTPException:
            return None

    # ---------------------------------------------------------------- create
    @commands.command(name="create", aliases=["deploy", "new"])
    @commands.guild_only()
    @is_staff()
    async def create(self, ctx: commands.Context, member: discord.Member) -> None:
        """Deploy the standard machine for a member: `>create @user`."""
        if member.bot:
            await ctx.reply(
                embed=error_embed("Invalid member", "Bots can't own a machine."),
                mention_author=False,
            )
            return
        existing = self.bot.store.vps_for(member.id)
        if existing is not None:
            await ctx.reply(
                embed=error_embed(
                    "Already deployed",
                    f"{member.mention} already owns `{existing.name}`. Delete it first "
                    f"(`{ctx.prefix}delete vps @user`) or reinstall it.",
                ),
                mention_author=False,
            )
            return

        settings = self.bot.settings
        view = CreateView(self, ctx.author, member, settings.default_distro, settings.default_node)
        await ctx.reply(embed=view.summary(), view=view, mention_author=False)

    async def deploy(
        self,
        member: discord.Member,
        distro_key: str,
        *,
        node: Optional[str] = None,
        channel: Optional[discord.abc.Messageable] = None,
    ) -> Optional[VPS]:
        """Build the container, animate the progress, then hand over the panel."""
        bot = self.bot
        settings = bot.settings
        distro = get_distro(distro_key)
        node_name = node or settings.default_node
        node_obj = settings.node(node_name)

        if not channel:
            log.warning("Deploy called without a channel; the panel will only be DM'd")

        name = self._unique_name()
        password = random_password(24)
        port, alt_port = await asyncio.to_thread(bot.docker.pick_pair, bot.store.used_ports())
        vps = VPS(
            name=name,
            owner_id=member.id,
            ram=settings.vps_ram,
            cores=settings.vps_cores,
            disk=settings.vps_disk,
            renew=True,
            root_pass=password,
            ssh_port=port,
            alt_port=alt_port,
            distro=distro.key,
            node=node_obj.name,
            container=name,
            volume=f"{name}_data",
            image=settings.image_for(distro.key),
            hostname=name,
            created_at=iso(utcnow()),
            expires_at=iso(utcnow() + timedelta(days=settings.vps_ttl_days)),
            state=STATE_INSTALLING,
        )
        await bot.store.add(vps)

        if channel is None:
            return vps

        message = await channel.send(
            embed=create_prompt_embed(member, settings=settings, distro=distro.key, node=node_name)
        )
        animator = DeployAnimator(
            message, vps, node_label=node_obj.label, distro_key=distro.key
        )
        animator.set("queued - pulling the image", 5)
        animator.start()

        try:
            result = await create_machine(bot, vps, on_step=animator.set)
        except Exception as exc:  # noqa: BLE001 - always show something
            log.exception("Deployment of %s crashed", vps.name)
            await bot.store.update(vps.name, state=STATE_OFF, last_state="failed")
            await animator.stop(
                final=error_embed(
                    "Deployment failed",
                    f"`{vps.name}` could not be created.\n```{truncate(str(exc), 800)}```",
                )
            )
            return None

        fresh = bot.store.get(vps.name) or vps
        bot.add_view(ManageView(bot, vps.name))

        if not (result.running and result.ssh_ready):
            await animator.stop(
                final=error_embed(
                    "Machine built, but it did not come up",
                    truncate("\n\n".join(result.errors) or "The container exited immediately.", 1500)
                    + f"\n\n-# clean up with `delete vps {member.mention}`",
                )
            )
            return fresh

        animator.set("ready - opening the panel", 100)
        state = await bot.docker.probe(fresh)
        panel_view = ManageView(bot, fresh.name)
        panel_view.apply_state(state, suspended=False)
        await animator.stop(
            final=vps_manage_embed(fresh, state, settings, await self._safe_stats(fresh))
        )
        try:
            await message.edit(view=panel_view)
        except discord.HTTPException:
            pass

        try:
            user = bot.get_user(member.id) or await bot.fetch_user(member.id)
            await user.send(embed=vps_ready_embed(fresh, settings))
        except (discord.HTTPException, AttributeError):
            pass

        await channel.send(
            embed=ok_embed(
                f"{icon('ok')} Machine deployed",
                f"{member.mention} your machine `{fresh.name}` is online "
                f"({distro.label}, {settings.spec_line}).\n"
                f"Open the panel with `{settings.prefix}manage` - terminals are unlimited.",
            )
        )
        return fresh

    async def _safe_stats(self, vps: VPS) -> dict | None:
        try:
            return await self.bot.docker.guest_stats(vps)
        except VPSRuntimeError:
            return None

    # -------------------------------------------------------------- reinstall
    @commands.command(name="reinstall", aliases=["rebuild", "redeploy"])
    @commands.guild_only()
    @is_staff()
    async def reinstall(self, ctx: commands.Context, member: discord.Member) -> None:
        """Wipe a machine's disk and rebuild it fresh with a new password."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return

        confirm = ConfirmView(ctx.author.id, confirm_label="Rebuild")
        msg = await ctx.reply(
            embed=error_embed(
                "Confirm reinstall",
                f"`{vps.name}` will be destroyed and rebuilt from the same image.\n"
                "Everything on its disk is lost.",
            ),
            view=confirm,
            mention_author=False,
        )
        await confirm.wait()
        if not confirm.value:
            await msg.edit(embed=info_embed("Reinstall cancelled"), view=None)
            return

        await msg.edit(embed=info_embed("Rebuilding", f"Rebuilding `{vps.name}`…"), view=None)
        password = random_password(24)
        for session in vps.live_sessions:
            await self.bot.docker.stop_session(vps, session.pid)
        try:
            await self.bot.docker.delete(vps)
            await self.bot.store.update(
                vps.name,
                root_pass=password,
                state=STATE_INSTALLING,
                sessions=[],
                sshx_installed=False,
                suspend_reason="",
                suspended_at=None,
            )
        except VPSRuntimeError as exc:
            await self.bot.store.update(vps.name, state=STATE_OFF)
            await msg.edit(embed=error_embed("Reinstall failed", truncate(str(exc), 900)))
            return

        fresh = self.bot.store.get(vps.name) or vps
        result = await create_machine(self.bot, fresh)
        fresh = self.bot.store.get(vps.name) or fresh
        await msg.edit(
            embed=vps_manage_embed(
                fresh,
                await self.bot.docker.probe(fresh),
                self.bot.settings,
                await self._safe_stats(fresh) if result.ssh_ready else None,
            )
        )
        try:
            owner = self.bot.get_user(vps.owner_id) or await self.bot.fetch_user(vps.owner_id)
            await owner.send(embed=vps_ready_embed(fresh, self.bot.settings))
        except (discord.HTTPException, AttributeError):
            pass

    # ------------------------------------------------------------------ panel
    @commands.command(name="manage", aliases=["panel", "control"])
    @commands.guild_only()
    async def manage(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Open the control panel (buttons for everything)."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            await self._send_panel(ctx, vps)

    @commands.command(name="myvps", aliases=["me", "mine"])
    @commands.guild_only()
    async def myvps(self, ctx: commands.Context) -> None:
        """A quick look at your own machine."""
        await self.manage(ctx)

    @commands.command(name="info", aliases=["details"])
    @commands.guild_only()
    async def info(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Detailed information about a machine."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        state = await self.bot.docker.probe(vps)
        stats = None
        if state.status == "running" and not vps.is_suspended:
            stats = await self._safe_stats(vps)
        await ctx.reply(
            embed=vps_manage_embed(vps, state, self.bot.settings, stats), mention_author=False
        )

    # -------------------------------------------------------------- terminals
    async def _new_session(
        self, ctx: commands.Context, vps: VPS, target: discord.abc.User
    ) -> None:
        if vps.is_suspended:
            await ctx.reply(
                embed=warn_embed(
                    f"{icon('lock')} VPS suspended",
                    f"`{vps.name}` is frozen, so no terminal can be opened.\n"
                    f"Run `{ctx.prefix}resume` or press RESUME on the panel first.",
                ),
                mention_author=False,
            )
            return
        async with ctx.typing():
            try:
                session_id, url, pid = await self.bot.docker.start_session(
                    vps, opened_by=target.id
                )
            except VPSRuntimeError as exc:
                await ctx.reply(
                    embed=error_embed("Terminal failed", truncate(str(exc), 1500)),
                    mention_author=False,
                )
                return
            session = Session(
                id=session_id,
                url=url,
                started_at=iso(utcnow()),
                opened_by=target.id,
                pid=pid,
            )
            await self.bot.store.add_session(vps.name, session)
            dropped = await self.bot.limit_sessions(vps)

        fresh = self.bot.store.get(vps.name) or vps
        try:
            await target.send(embed=terminal_embed(fresh, url, session))
        except (discord.Forbidden, discord.HTTPException):
            await ctx.reply(
                embed=warn_embed(
                    f"{icon('laptop')} Terminal {session_id}",
                    f"{url}\n-# your DMs are closed, so the link is here instead",
                ),
                mention_author=False,
            )
            return
        extra = f"\n-# oldest session closed ({dropped})" if dropped else ""
        await ctx.reply(
            embed=ok_embed(
                f"{icon('ok')} Terminal {session_id} ready",
                f"Sent to your DMs. `{fresh.name}` now has **{len(fresh.live_sessions)}** "
                f"session(s) open - run `{ctx.prefix}sshx` again for another one.{extra}",
            ),
            mention_author=False,
        )

    @commands.command(name="sshx", aliases=["terminal", "webterm", "shell"])
    @commands.guild_only()
    @commands.cooldown(3, 60, commands.BucketType.user)
    async def sshx(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Open a NEW sshx browser terminal - existing sessions keep running."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        await self._new_session(ctx, vps, ctx.author)

    @commands.command(name="sessions", aliases=["terminals", "links"])
    @commands.guild_only()
    async def sessions(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Every terminal currently open on the machine."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        await ctx.reply(embed=sessions_embed(vps), mention_author=False)

    @commands.command(name="endsession", aliases=["closeterm", "endshell"])
    @commands.guild_only()
    async def endsession(
        self, ctx: commands.Context, session_id: str, member: Optional[discord.Member] = None
    ) -> None:
        """Close one terminal by its id (`sessions` shows the ids)."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        found = next(
            (s for s in vps.sessions if s.id.lower() == session_id.lower().strip()),
            None,
        )
        if found is None:
            await ctx.reply(
                embed=error_embed(
                    "No such session",
                    f"`{session_id}` is not open. Run `{ctx.prefix}sessions` to see the ids.",
                ),
                mention_author=False,
            )
            return
        await self.bot.docker.stop_session(vps, found.pid)
        keep = [s for s in vps.sessions if s.id != found.id]
        await self.bot.store.drop_sessions(vps.name, keep=keep)
        await ctx.reply(
            embed=ok_embed(
                "Terminal closed",
                f"Session `{found.id}` was ended. {len(keep)} still open.",
            ),
            mention_author=False,
        )

    @commands.command(name="endall", aliases=["closeterms"])
    @commands.guild_only()
    async def endall(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Close every terminal on the machine."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        count = len(vps.live_sessions)
        for session in vps.live_sessions:
            await self.bot.docker.stop_session(vps, session.pid)
        await self.bot.store.drop_sessions(vps.name, keep=[])
        await ctx.reply(
            embed=ok_embed("Terminals closed", f"Ended **{count}** session(s)."),
            mention_author=False,
        )

    # ------------------------------------------------------------------ stats
    @commands.command(name="usage", aliases=["live", "meter"])
    @commands.guild_only()
    async def usage(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Live CPU, RAM and disk, read from inside the guest."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        if vps.is_suspended:
            await ctx.reply(
                embed=warn_embed(
                    f"{icon('lock')} VPS suspended",
                    "A frozen machine cannot report statistics. Resume it first.",
                ),
                mention_author=False,
            )
            return
        async with ctx.typing():
            state = await self.bot.docker.probe(vps)
            stats = await self._safe_stats(vps)
        await ctx.reply(embed=stats_embed(vps, stats, state), mention_author=False)

    # ------------------------------------------------------------------ power
    @commands.command(name="suspend", aliases=["pause", "freeze"])
    @commands.guild_only()
    async def suspend(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Freeze the machine with `docker pause` - memory and disk are kept."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        if vps.is_suspended:
            await ctx.reply(
                embed=info_embed("Already suspended", f"`{vps.name}` is frozen right now."),
                mention_author=False,
            )
            return
        async with ctx.typing():
            try:
                await self.bot.docker.suspend(vps)
            except VPSRuntimeError as exc:
                await ctx.reply(embed=error_embed("Could not suspend", str(exc)), mention_author=False)
                return
            await self.bot.store.update(
                vps.name,
                state=STATE_SUSPENDED,
                suspend_reason=f"suspended by {ctx.author}",
                suspended_at=iso(utcnow()),
            )
        fresh = self.bot.store.get(vps.name) or vps
        await ctx.reply(
            embed=suspended_embed(
                fresh, f"suspended by {ctx.author}", by_system=False
            ),
            mention_author=False,
        )

    @commands.command(name="resume", aliases=["unpause", "thaw", "start", "boot"])
    @commands.guild_only()
    async def resume(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Continue a suspended machine exactly where it stopped."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            try:
                await self.bot.docker.resume(vps)
            except VPSRuntimeError as exc:
                await ctx.reply(embed=error_embed("Could not resume", str(exc)), mention_author=False)
                return
            await self.bot.store.update(
                vps.name, state=STATE_RUNNING, suspend_reason="", suspended_at=None
            )
            self.bot.schedule_recovery(vps.name)
        await ctx.reply(
            embed=ok_embed(
                f"{icon('running')} Machine running",
                f"`{vps.name}` is live again. `{ctx.prefix}sshx` opens a terminal.",
            ),
            mention_author=False,
        )

    @commands.command(name="restart", aliases=["reboot"])
    @commands.guild_only()
    async def restart(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Reboot the machine."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            try:
                await self.bot.docker.restart(vps)
            except VPSRuntimeError as exc:
                await ctx.reply(embed=error_embed("Could not restart", str(exc)), mention_author=False)
                return
            await self.bot.store.update(
                vps.name, state=STATE_RUNNING, suspend_reason="", suspended_at=None
            )
            self.bot.schedule_recovery(vps.name)
        await ctx.reply(
            embed=ok_embed(f"{icon('refresh')} Rebooting", f"`{vps.name}` is restarting."),
            mention_author=False,
        )

    @commands.command(name="stop", aliases=["halt", "shutdown"])
    @commands.guild_only()
    @is_staff()
    async def stop(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Power the machine off (keeps the disk). Staff only."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            await self.bot.docker.stop(vps)
            await self.bot.store.update(vps.name, state=STATE_OFF, last_state="stopped")
        await ctx.reply(
            embed=ok_embed(
                f"{icon('stop')} Machine stopped",
                f"`{vps.name}` is powered off. Its disk is kept - `{ctx.prefix}resume` boots it.",
            ),
            mention_author=False,
        )

    # ----------------------------------------------------------------- repair
    @commands.command(name="repair", aliases=["fix", "recover"])
    @commands.guild_only()
    async def repair(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Bring the machine back up, re-apply its hostname and reinstall sshx."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            state = await self.bot.docker.probe(vps)
            try:
                if state.status == "paused":
                    await self.bot.docker.resume(vps)
                elif state.status != "running":
                    await self.bot.docker.resume(vps)
            except VPSRuntimeError:
                try:
                    await self.bot.docker.create(vps)
                except VPSRuntimeError as exc:
                    await ctx.reply(
                        embed=error_embed("Repair failed", truncate(str(exc), 900)),
                        mention_author=False,
                    )
                    return
            await self.bot.store.update(
                vps.name, state=STATE_RUNNING, suspend_reason="", suspended_at=None
            )
            result = await provision_vps(self.bot, vps, notify=False)
        status = (
            f"{icon('ok')} online" if result.running and result.ssh_ready else f"{icon('hourglass')} still booting"
        )
        await ctx.reply(
            embed=ok_embed(
                f"{icon('tools')} Repair finished",
                f"`{vps.name}` is {status}.\n"
                f"hostname {'applied' if result.hostname else 'pending'} · "
                f"sshx {'installed' if result.sshx else 'will retry'} · "
                f"guest OS `{result.guest_os or vps.guest_os or 'unknown'}`",
            ),
            mention_author=False,
        )

    # ------------------------------------------------------------------- logs
    @commands.command(name="logs", aliases=["console"])
    @commands.guild_only()
    @is_staff()
    async def logs(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Show the last lines of a machine's container output."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        tail = await self.bot.docker.logs(vps, 25)
        await ctx.reply(
            embed=info_embed(
                f"{icon('scroll')} {vps.name}",
                f"```{truncate(tail.replace('`', ''), 1800) or 'no output yet'}```",
            ),
            mention_author=False,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(VPSCog(bot))
