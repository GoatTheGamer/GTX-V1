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
from core.provisioning import create_machine, provision_vps, resize_machine
from core.store import (
    STATE_INSTALLING,
    STATE_OFF,
    STATE_RUNNING,
    STATE_SUSPENDED,
    Session,
    VPS,
)
from core.ui import (
    RULE,
    ConfirmView,
    DeployAnimator,
    ManageView,
    VPSPickerView,
    create_prompt_embed,
    deploy_embed,
    error_embed,
    info_embed,
    machine_list_embed,
    ok_embed,
    password_embed,
    sessions_embed,
    spec_change_embed,
    stats_embed,
    suspended_embed,
    terminal_embed,
    truncate,
    vps_manage_embed,
    vps_ready_embed,
    warn_embed,
)
from core.utils import (
    human_delta,
    iso,
    parse_cores,
    parse_disk_gb,
    parse_ram_mb,
    utcnow,
)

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
        ram: int | None = None,
        cores: int | None = None,
        disk: int | None = None,
    ) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.author = author
        self.member = member
        self.distro_key = distro_key
        self.node = node
        settings = cog.bot.settings
        self.ram = ram or settings.vps_ram
        self.cores = cores or settings.vps_cores
        self.disk = disk or settings.vps_disk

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
            ram=self.ram,
            cores=self.cores,
            disk=self.disk,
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
            ram=self.ram,
            cores=self.cores,
            disk=self.disk,
        )


class VPSCog(commands.Cog):
    """Everything a member (or staff) can do with a machine."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # --------------------------------------------------------------- helpers
    async def _resolve_vps(
        self, ctx: commands.Context, raw: Optional[str] = None
    ) -> Optional[VPS]:
        """Find the machine a command is about.

        `raw` can be a machine name, a member mention/ID, or nothing (your own).
        A member may own as many machines as they like - when there is more
        than one, a menu appears instead of guessing which one they meant.
        """
        target: discord.abc.User = ctx.author
        if raw:
            explicit = self.bot.store.get(raw.strip())
            if explicit is not None:
                if not self.bot.can_manage(ctx.author, explicit):
                    await ctx.reply(
                        embed=error_embed(
                            "Not allowed",
                            "Only the owner of that machine or a bot admin can act on it.",
                        ),
                        mention_author=False,
                    )
                    return None
                return explicit
            try:
                target = await commands.MemberConverter().convert(ctx, raw)
            except commands.BadArgument:
                await ctx.reply(
                    embed=error_embed(
                        "Unknown machine",
                        f"`{raw}` is not a machine name or a member. "
                        f"Run `{ctx.prefix}vps` to see your machines.",
                    ),
                    mention_author=False,
                )
                return None
            if target.id != ctx.author.id and not self.bot.is_staff(ctx.author):
                await ctx.reply(
                    embed=error_embed(
                        "Not allowed", "Only staff can act on another member's machine."
                    ),
                    mention_author=False,
                )
                return None

        owned = self.bot.store.vps_all_for(target.id)
        if not owned:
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
        if len(owned) == 1:
            return owned[0]

        view = VPSPickerView(owned, author_id=ctx.author.id)
        message = await ctx.reply(
            embed=machine_list_embed(owned, prefix=ctx.prefix, owner=target),
            view=view,
            mention_author=False,
        )
        await view.wait()
        if view.choice is None:
            try:
                await message.edit(view=None)
            except discord.HTTPException:
                pass
            return None
        return self.bot.store.get(view.choice)

    @staticmethod
    def _spec(
        ram_raw: Optional[str],
        cores_raw: Optional[str],
        disk_raw: Optional[str],
        *,
        ram: int,
        cores: int,
        disk: int,
    ) -> tuple[int, int, int]:
        """Parse `[ram] [core] [disk]`, falling back to the current numbers."""
        try:
            new_ram = parse_ram_mb(ram_raw) if ram_raw else ram
            new_cores = parse_cores(cores_raw) if cores_raw else cores
            new_disk = parse_disk_gb(disk_raw) if disk_raw else disk
        except ValueError as exc:
            raise commands.BadArgument(str(exc)) from exc

        if not 512 <= new_ram <= 65536:
            raise commands.BadArgument("RAM must be between 512 MB and 64 GB.")
        if not 1 <= new_cores <= 64:
            raise commands.BadArgument("Cores must be between 1 and 64.")
        if not 5 <= new_disk <= 2000:
            raise commands.BadArgument("Disk must be between 5 GB and 2000 GB.")
        return new_ram, new_cores, new_disk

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
    async def create(
        self,
        ctx: commands.Context,
        member: discord.Member,
        ram: Optional[str] = None,
        cores: Optional[str] = None,
        disk: Optional[str] = None,
    ) -> None:
        """Deploy a machine: `>create @user [ram] [cpu] [disk]`.

        Examples: `>create @user` (standard size), `>create @user 8 6 200`.
        A member can own as many machines as they want.
        """
        if member.bot:
            await ctx.reply(
                embed=error_embed("Invalid member", "Bots can't own a machine."),
                mention_author=False,
            )
            return

        settings = self.bot.settings
        limit = settings.max_vps_per_user
        if limit and self.bot.store.owned_count(member.id) >= limit:
            await ctx.reply(
                embed=error_embed(
                    "Limit reached",
                    f"{member.mention} already owns **{limit}** machine(s). "
                    f"Delete one with `{ctx.prefix}delete vps @user` first.",
                ),
                mention_author=False,
            )
            return

        new_ram, new_cores, new_disk = self._spec(
            ram, cores, disk,
            ram=settings.vps_ram,
            cores=settings.vps_cores,
            disk=settings.vps_disk,
        )
        view = CreateView(
            self,
            ctx.author,
            member,
            settings.default_distro,
            settings.default_node,
            ram=new_ram,
            cores=new_cores,
            disk=new_disk,
        )
        await ctx.reply(embed=view.summary(), view=view, mention_author=False)

    async def deploy(
        self,
        member: discord.Member,
        distro_key: str,
        *,
        node: Optional[str] = None,
        channel: Optional[discord.abc.Messageable] = None,
        ram: Optional[int] = None,
        cores: Optional[int] = None,
        disk: Optional[int] = None,
    ) -> Optional[VPS]:
        """Build the container, animate the progress, then hand over the panel."""
        bot = self.bot
        settings = bot.settings
        distro = get_distro(distro_key)
        node_name = node or settings.default_node
        node_obj = settings.node(node_name)
        ram = ram or settings.vps_ram
        cores = cores or settings.vps_cores
        disk = disk or settings.vps_disk

        if not channel:
            log.warning("Deploy called without a channel; the panel will only be DM'd")

        name = self._unique_name()
        password = random_password(24)
        port, alt_port = await asyncio.to_thread(bot.docker.pick_pair, bot.store.used_ports())
        vps = VPS(
            name=name,
            owner_id=member.id,
            ram=ram,
            cores=cores,
            disk=disk,
            renew=True,
            root_pass=password,
            ssh_port=port,
            alt_port=alt_port,
            distro=distro.key,
            node=node_obj.name,
            container=name,
            volume=f"{name}_data",
            image=settings.image_for(distro.key),
            hostname=self.bot.default_hostname() or name,
            created_at=iso(utcnow()),
            expires_at=iso(utcnow() + timedelta(days=settings.vps_ttl_days)),
            state=STATE_INSTALLING,
        )
        await bot.store.add(vps)

        if channel is None:
            return vps

        message = await channel.send(
            embed=create_prompt_embed(
                member,
                settings=settings,
                distro=distro.key,
                node=node_name,
                ram=ram,
                cores=cores,
                disk=disk,
            )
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
    async def reinstall(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Wipe a machine's disk and rebuild it fresh with a new password."""
        vps = await self._resolve_vps(ctx, target)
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

        settings = self.bot.settings
        animator = DeployAnimator(
            msg,
            vps,
            node_label=settings.node(vps.node).label,
            distro_key=vps.distro,
            action="Reinstalling",
        )
        animator.set("closing terminals", 6)
        animator.start()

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
            await animator.stop(
                final=error_embed("Reinstall failed", truncate(str(exc), 900))
            )
            return

        animator.set("building a fresh machine", 22)
        fresh = self.bot.store.get(vps.name) or vps
        result = await create_machine(self.bot, fresh, on_step=animator.set)
        fresh = self.bot.store.get(vps.name) or fresh

        if not (result.running and result.ssh_ready):
            await animator.stop(
                final=error_embed(
                    "Reinstall finished, but the machine is not reachable",
                    truncate("\n\n".join(result.errors) or "It did not boot again.", 1200),
                )
            )
            return

        state = await self.bot.docker.probe(fresh)
        panel = ManageView(self.bot, fresh.name)
        panel.apply_state(state, suspended=False)
        self.bot.add_view(panel)
        animator.set("ready - opening the panel", 100)
        await animator.stop(
            final=vps_manage_embed(
                fresh, state, self.bot.settings, await self._safe_stats(fresh)
            )
        )
        try:
            await msg.edit(view=panel)
        except discord.HTTPException:
            pass
        try:
            owner = self.bot.get_user(vps.owner_id) or await self.bot.fetch_user(vps.owner_id)
            await owner.send(embed=vps_ready_embed(fresh, self.bot.settings))
        except (discord.HTTPException, AttributeError):
            pass

    # ------------------------------------------------------------------ panel
    @commands.command(name="manage", aliases=["control", "buttons"])
    @commands.guild_only()
    async def manage(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Open the control panel (buttons for everything)."""
        vps = await self._resolve_vps(ctx, target)
        if vps is None:
            return
        async with ctx.typing():
            await self._send_panel(ctx, vps)

    @commands.command(name="myvps", aliases=["me", "mine"])
    @commands.guild_only()
    async def myvps(self, ctx: commands.Context) -> None:
        """A quick look at your machines - pick one when you own several."""
        owned = self.bot.store.vps_all_for(ctx.author.id)
        if not owned:
            await ctx.reply(
                embed=info_embed(
                    "No machine found",
                    f"You don't have a machine yet. Staff can deploy one with "
                    f"`{ctx.prefix}create {ctx.author.mention}`.",
                ),
                mention_author=False,
            )
            return
        if len(owned) == 1:
            async with ctx.typing():
                await self._send_panel(ctx, owned[0])
            return
        view = VPSPickerView(owned, author_id=ctx.author.id)
        message = await ctx.reply(
            embed=machine_list_embed(owned, prefix=ctx.prefix, owner=ctx.author),
            view=view,
            mention_author=False,
        )
        await view.wait()
        if view.choice:
            vps = self.bot.store.get(view.choice)
            if vps is not None:
                async with ctx.typing():
                    await self._send_panel(ctx, vps)
            return
        try:
            await message.edit(view=None)
        except discord.HTTPException:
            pass

    @commands.command(name="vps", aliases=["machines", "myservers"])
    @commands.guild_only()
    async def vps_list(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Every machine you own (staff may name a member): `>vps`."""
        member: discord.abc.User = ctx.author
        if target:
            try:
                member = await commands.MemberConverter().convert(ctx, target)
            except commands.BadArgument:
                await ctx.reply(
                    embed=error_embed("Unknown member", "Mention the member or use their ID."),
                    mention_author=False,
                )
                return
            if member.id != ctx.author.id and not self.bot.is_staff(ctx.author):
                await ctx.reply(
                    embed=error_embed("Not allowed", "Only staff can list another member's machines."),
                    mention_author=False,
                )
                return
        owned = self.bot.store.vps_all_for(member.id)
        if not owned:
            who = "You don't" if member.id == ctx.author.id else f"{member.mention} doesn't"
            await ctx.reply(
                embed=info_embed("No machines", f"{who} own any machine yet."),
                mention_author=False,
            )
            return
        await ctx.reply(
            embed=machine_list_embed(owned, prefix=ctx.prefix, owner=member),
            mention_author=False,
        )

    @commands.command(name="info", aliases=["details"])
    @commands.guild_only()
    async def info(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Detailed information about a machine."""
        vps = await self._resolve_vps(ctx, target)
        if vps is None:
            return
        state = await self.bot.docker.probe(vps)
        stats = None
        if state.status == "running" and not vps.is_suspended:
            stats = await self._safe_stats(vps)
        await ctx.reply(
            embed=vps_manage_embed(vps, state, self.bot.settings, stats), mention_author=False
        )

    # -------------------------------------------------------------------- spec
    @commands.command(name="spec", aliases=["resize", "scale", "specs"])
    @commands.guild_only()
    async def spec(self, ctx: commands.Context, *, args: str = "") -> None:
        """Change a machine's specification: `>spec [ram] [core] [disk]`.

        Examples: `>spec 8 6 200`, `>spec 12` (keep cores and disk).
        Staff: `>spec @user 8 6 200`. The disk is kept while it resizes.
        """
        tokens = (args or "").split()
        target: Optional[str] = None
        if tokens and (
            tokens[0].startswith("<@")
            or (tokens[0].isdigit() and len(tokens[0]) >= 15)
        ):
            target = tokens.pop(0)

        if not tokens or len(tokens) > 3:
            await ctx.reply(
                embed=info_embed(
                    f"{icon('gear')} Change the specification",
                    f"`{ctx.prefix}spec [ram] [core] [disk]`\n"
                    f"Example: `{ctx.prefix}spec 8 6 200`\n"
                    f"`{ctx.prefix}spec 12` only changes the RAM.\n"
                    "-# omit a value to keep it · the disk is kept while it resizes",
                ),
                mention_author=False,
            )
            return

        member: Optional[discord.Member] = None
        if target:
            try:
                member = await commands.MemberConverter().convert(ctx, target)
            except commands.BadArgument:
                await ctx.reply(
                    embed=error_embed("Unknown member", "Mention the member or use their ID."),
                    mention_author=False,
                )
                return
            if member.id != ctx.author.id and not self.bot.is_staff(ctx.author):
                await ctx.reply(
                    embed=error_embed(
                        "Not allowed", "Only staff can resize another member's machine."
                    ),
                    mention_author=False,
                )
                return

        vps = await self._resolve_vps(ctx, member.mention if member else None)
        if vps is None:
            return

        ram_raw = tokens[0] if len(tokens) > 0 else None
        cores_raw = tokens[1] if len(tokens) > 1 else None
        disk_raw = tokens[2] if len(tokens) > 2 else None
        ram, cores, disk = self._spec(
            ram_raw, cores_raw, disk_raw, ram=vps.ram, cores=vps.cores, disk=vps.disk
        )
        if (ram, cores, disk) == (vps.ram, vps.cores, vps.disk):
            await ctx.reply(
                embed=info_embed(
                    "Nothing to change",
                    f"`{vps.name}` already runs **{vps.ram} MB** / **{vps.cores} vCPU** / "
                    f"**{vps.disk} GB**. Give at least one different value.",
                ),
                mention_author=False,
            )
            return

        confirm = ConfirmView(ctx.author.id, confirm_label="Resize")
        message = await ctx.reply(
            embed=spec_change_embed(vps, ram, cores, disk), view=confirm, mention_author=False
        )
        await confirm.wait()
        if not confirm.value:
            await message.edit(embed=info_embed("Resize cancelled"), view=None)
            return

        settings = self.bot.settings
        animator = DeployAnimator(
            message,
            vps,
            node_label=settings.node(vps.node).label,
            distro_key=vps.distro,
            action="Resizing",
        )
        animator.set("queued - closing terminals", 4)
        await message.edit(view=None)
        animator.start()

        try:
            result = await resize_machine(
                self.bot, vps, ram=ram, cores=cores, disk=disk, on_step=animator.set
            )
        except Exception as exc:  # noqa: BLE001 - always show something
            log.exception("Resize of %s crashed", vps.name)
            await animator.stop(final=error_embed("Resize failed", truncate(str(exc), 900)))
            return

        fresh = self.bot.store.get(vps.name) or vps
        if not (result.running and result.ssh_ready):
            await animator.stop(
                final=error_embed(
                    "Resize finished, but the machine is not reachable",
                    truncate("\n\n".join(result.errors) or "It did not boot again.", 1200)
                    + f"\n\n-# try `{ctx.prefix}repair {fresh.name}`",
                )
            )
            return

        state = await self.bot.docker.probe(fresh)
        panel = ManageView(self.bot, fresh.name)
        panel.apply_state(state, suspended=False)
        self.bot.add_view(panel)
        animator.set("new specification applied", 100)
        await animator.stop(
            final=vps_manage_embed(
                fresh, state, settings, await self._safe_stats(fresh)
            )
        )
        try:
            await message.edit(view=panel)
        except discord.HTTPException:
            pass
        await ctx.send(
            embed=ok_embed(
                f"{icon('gear')} Specification applied",
                f"`{fresh.name}` now runs **{ram} MB RAM · {cores} vCPU · {disk} GB SSD**.\n"
                "Its disk was kept - only the size changed.",
            )
        )

    # -------------------------------------------------------------- credentials
    @commands.command(name="password", aliases=["creds", "rootpass"])
    @commands.guild_only()
    @commands.cooldown(2, 60, commands.BucketType.user)
    async def password(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Have the root password sent to your DMs (never posted in chat)."""
        vps = await self._resolve_vps(ctx, target)
        if vps is None:
            return
        if not vps.root_pass:
            await ctx.reply(
                embed=error_embed(
                    "No password on record",
                    f"`{vps.name}` has no stored root password. Rebuild it with "
                    f"`{ctx.prefix}reinstall {vps.name}`.",
                ),
                mention_author=False,
            )
            return
        try:
            await ctx.author.send(embed=password_embed(vps))
        except (discord.Forbidden, discord.HTTPException):
            await ctx.reply(
                embed=warn_embed(
                    f"{icon('lock')} Your DMs are closed",
                    "Enable direct messages from this server, then run the command again. "
                    "Credentials are never posted in a channel.",
                ),
                mention_author=False,
            )
            return
        await ctx.reply(
            embed=ok_embed(
                f"{icon('key')} Credentials sent",
                "The root password for `" + vps.name + "` is in your DMs.\n"
                "-# keep it private - anyone with it can enter the machine",
            ),
            mention_author=False,
        )

    # ------------------------------------------------------------- web panel
    @commands.command(name="panel", aliases=["web", "dashboard"])
    @commands.guild_only()
    async def panel(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Have the web panel address sent to your DMs (never posted in chat)."""
        vps = await self._resolve_vps(ctx, target)
        if vps is None:
            return
        if not self.bot.settings.panel_enabled:
            await ctx.reply(
                embed=warn_embed(
                    f"{icon('warn')} Panel is off",
                    "Set `PANEL_PASSWORD` in `.env` and restart the bot to start the "
                    "web panel, then run this again.",
                ),
                mention_author=False,
            )
            return
        url = self.bot.panel_url
        embed = info_embed(
            f"{icon('laptop')} Web panel",
            f"**{url}**\n"
            f"Sign in with username `root` and the password of `{vps.name}` "
            f"(`{ctx.prefix}password` sends it again).\n"
            f"-# staff also have a panel account · the link is only sent here, never in chat",
        )
        try:
            await ctx.author.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException):
            await ctx.reply(
                embed=warn_embed(
                    f"{icon('lock')} Your DMs are closed",
                    "Enable direct messages from this server, then run the command again.",
                ),
                mention_author=False,
            )
            return
        await ctx.reply(
            embed=ok_embed(
                f"{icon('link')} Panel sent",
                f"The panel address for `{vps.name}` is in your DMs.",
            ),
            mention_author=False,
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
    async def sshx(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Open a NEW sshx browser terminal - existing sessions keep running."""
        vps = await self._resolve_vps(ctx, target)
        if vps is None:
            return
        await self._new_session(ctx, vps, ctx.author)

    @commands.command(name="sessions", aliases=["terminals", "links"])
    @commands.guild_only()
    async def sessions(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Every terminal currently open on the machine."""
        vps = await self._resolve_vps(ctx, target)
        if vps is None:
            return
        await ctx.reply(embed=sessions_embed(vps), mention_author=False)

    @commands.command(name="endsession", aliases=["closeterm", "endshell"])
    @commands.guild_only()
    async def endsession(
        self, ctx: commands.Context, session_id: str, target: Optional[str] = None
    ) -> None:
        """Close one terminal by its id (`sessions` shows the ids)."""
        vps = await self._resolve_vps(ctx, target)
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
    async def endall(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Close every terminal on the machine."""
        vps = await self._resolve_vps(ctx, target)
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
    async def usage(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Live CPU, RAM and disk, read from inside the guest."""
        vps = await self._resolve_vps(ctx, target)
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
    async def suspend(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Freeze the machine with `docker pause` - memory and disk are kept."""
        vps = await self._resolve_vps(ctx, target)
        if vps is None:
            return
        if vps.is_suspended:
            await ctx.reply(
                embed=info_embed("Already suspended", f"`{vps.name}` is frozen right now."),
                mention_author=False,
            )
            return
        settings = self.bot.settings
        reason = f"suspended by {ctx.author}"
        message = await ctx.reply(
            embed=deploy_embed(
                vps, step="freezing the machine", percent=40, action="Suspending"
            ),
            mention_author=False,
        )
        animator = DeployAnimator(
            message,
            vps,
            node_label=settings.node(vps.node).label,
            distro_key=vps.distro,
            action="Suspending",
        )
        animator.set("freezing the machine", 40)
        animator.start()

        try:
            await self.bot.docker.suspend(vps)
        except VPSRuntimeError as exc:
            await animator.stop(final=error_embed("Could not suspend", str(exc)))
            return
        await self.bot.store.update(
            vps.name,
            state=STATE_SUSPENDED,
            suspend_reason=reason,
            suspended_at=iso(utcnow()),
        )
        fresh = self.bot.store.get(vps.name) or vps
        animator.set("frozen - memory and disk kept", 100)
        await animator.stop(final=suspended_embed(fresh, reason, by_system=False))

    @commands.command(name="resume", aliases=["unpause", "thaw", "start", "boot"])
    @commands.guild_only()
    async def resume(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Continue a suspended machine exactly where it stopped."""
        vps = await self._resolve_vps(ctx, target)
        if vps is None:
            return
        settings = self.bot.settings
        message = await ctx.reply(
            embed=deploy_embed(
                vps, step="unfreezing the machine", percent=35, action="Resuming"
            ),
            mention_author=False,
        )
        animator = DeployAnimator(
            message,
            vps,
            node_label=settings.node(vps.node).label,
            distro_key=vps.distro,
            action="Resuming",
        )
        animator.set("unfreezing the machine", 35)
        animator.start()

        try:
            await self.bot.docker.resume(vps)
        except VPSRuntimeError as exc:
            await animator.stop(final=error_embed("Could not resume", str(exc)))
            return
        await self.bot.store.update(
            vps.name, state=STATE_RUNNING, suspend_reason="", suspended_at=None
        )
        self.bot.schedule_recovery(vps.name)
        animator.set("live again - restoring its terminals", 100)
        await animator.stop(
            final=ok_embed(
                f"{icon('running')} Machine running",
                f"`{vps.name}` is live again and picks up exactly where it stopped.\n"
                f"`{ctx.prefix}sshx` opens a terminal.",
            )
        )

    @commands.command(name="restart", aliases=["reboot"])
    @commands.guild_only()
    async def restart(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Reboot the machine."""
        vps = await self._resolve_vps(ctx, target)
        if vps is None:
            return

        settings = self.bot.settings
        message = await ctx.reply(
            embed=deploy_embed(
                vps, step="stopping the guest", percent=10, action="Restarting"
            ),
            mention_author=False,
        )
        animator = DeployAnimator(
            message,
            vps,
            node_label=settings.node(vps.node).label,
            distro_key=vps.distro,
            action="Restarting",
        )
        animator.set("stopping the guest", 12)
        animator.start()

        try:
            await self.bot.docker.restart(vps)
        except VPSRuntimeError as exc:
            await animator.stop(final=error_embed("Could not restart", str(exc)))
            return
        await self.bot.store.update(
            vps.name, state=STATE_RUNNING, suspend_reason="", suspended_at=None
        )
        animator.set("waiting for it to come back", 45)
        result = await provision_vps(
            self.bot, vps, notify=False, timeout=min(300, settings.boot_timeout)
        )
        fresh = self.bot.store.get(vps.name) or vps
        state = await self.bot.docker.probe(fresh)
        panel = ManageView(self.bot, fresh.name)
        panel.apply_state(state, suspended=False)
        self.bot.add_view(panel)
        animator.set("back online" if result.ssh_ready else "still booting", 100)
        await animator.stop(
            final=vps_manage_embed(
                fresh,
                state,
                settings,
                await self._safe_stats(fresh) if result.ssh_ready else None,
            )
        )
        try:
            await message.edit(view=panel)
        except discord.HTTPException:
            pass

    @commands.command(name="stop", aliases=["halt", "shutdown"])
    @commands.guild_only()
    @is_staff()
    async def stop(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Power the machine off (keeps the disk). Staff only."""
        vps = await self._resolve_vps(ctx, target)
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
    async def repair(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """Bring the machine back up, re-apply its hostname and reinstall sshx."""
        vps = await self._resolve_vps(ctx, target)
        if vps is None:
            return

        settings = self.bot.settings
        message = await ctx.reply(
            embed=deploy_embed(
                vps, step="inspecting the machine", percent=8, action="Repairing"
            ),
            mention_author=False,
        )
        animator = DeployAnimator(
            message,
            vps,
            node_label=settings.node(vps.node).label,
            distro_key=vps.distro,
            action="Repairing",
        )
        animator.set("inspecting the machine", 10)
        animator.start()

        state = await self.bot.docker.probe(vps)
        try:
            if state.status != "running":
                animator.set("starting it again", 18)
                await self.bot.docker.resume(vps)
        except VPSRuntimeError:
            try:
                animator.set("recreating the container", 25)
                await self.bot.docker.create(vps)
            except VPSRuntimeError as exc:
                await animator.stop(
                    final=error_embed("Repair failed", truncate(str(exc), 900))
                )
                return
        await self.bot.store.update(
            vps.name,
            state=STATE_RUNNING,
            suspend_reason="",
            suspended_at=None,
            sshx_installed=False,
        )
        animator.set("waiting for the guest, then reinstalling sshx", 40)
        result = await provision_vps(
            self.bot, vps, notify=False, timeout=min(600, settings.boot_timeout)
        )
        fresh = self.bot.store.get(vps.name) or vps
        status = (
            f"{icon('ok')} online"
            if result.running and result.ssh_ready
            else f"{icon('hourglass')} still booting"
        )
        sshx_line = (
            f"sshx `{result.sshx_detail or 'installed'}`"
            if result.sshx
            else f"sshx will retry"
            + (f"\n```{truncate(result.sshx_detail, 400)}```" if result.sshx_detail else "")
        )
        await animator.stop(
            final=ok_embed(
                f"{icon('tools')} Repair finished",
                f"`{fresh.name}` is {status}.\n"
                f"hostname {'applied' if result.hostname else 'pending'} · {sshx_line}\n"
                f"guest OS `{result.guest_os or fresh.guest_os or 'unknown'}`\n"
                f"-# open a terminal with `{ctx.prefix}sshx {fresh.name}`",
            )
        )

    # ------------------------------------------------------------------- logs
    @staticmethod
    def _tail(path, lines: int = 40) -> str:
        """Last `lines` lines of a file, without reading all of it into memory."""
        from collections import deque

        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                return "".join(deque(handle, maxlen=lines)).strip()
        except OSError:
            return ""

    @commands.command(name="logs", aliases=["console"])
    @commands.guild_only()
    @is_staff()
    async def logs(self, ctx: commands.Context, target: Optional[str] = None) -> None:
        """A machine's output, or `>logs all` for the bot log and the whole fleet."""
        raw = (target or "").strip().strip("`").lower()
        if raw in {"all", "bot", "main", "engine", "fleet", "every"}:
            await self._logs_all(ctx)
            return

        vps = await self._resolve_vps(ctx, target)
        if vps is None:
            return
        tail = await self.bot.docker.logs(vps, 25)
        if not tail:
            tail = (
                f"No container output yet. State: {vps.state} ({vps.last_state}).\n"
                f"Try `{ctx.prefix}repair {vps.name}` if it never booted."
            )
        await ctx.reply(
            embed=info_embed(
                f"{icon('scroll')} {vps.name}",
                f"```{truncate(tail.replace('`', ''), 1800)}```",
            ),
            mention_author=False,
        )

    async def _logs_all(self, ctx: commands.Context) -> None:
        """The main bot log plus one line per machine - the whole picture."""
        bot = self.bot
        tail = await asyncio.to_thread(self._tail, bot.log_path, 35)
        body = truncate(tail.replace("`", "'"), 1500) if tail else (
            "No file log yet - the bot writes it to `data/miracle.log` at startup.\n"
            "Until then the log is in the service journal: `journalctl -u miracle -n 80`."
        )
        embed = info_embed(
            f"{icon('scroll')} Main log · {getattr(bot.user, 'name', 'Miracle VM1')}",
            f"`docker {bot.engine_version}` · uptime {human_delta(discord.utils.utcnow() - bot.started_at)}\n"
            f"{RULE}\n```{body}```",
        )
        fleet = bot.store.all()
        if fleet:
            lines = [
                f"{icon('laptop')} `{vps.name}` · {vps.state} · "
                f"{len(vps.live_sessions)} term(s) · {vps.last_state}"
                for vps in fleet[:20]
            ]
            embed.add_field(
                name="Fleet", value=truncate("\n".join(lines), 1000), inline=False
            )
        else:
            embed.add_field(name="Fleet", value="Nothing deployed yet.", inline=False)
        embed.set_footer(text="one machine: >logs <name> · everything: >logs all")
        await ctx.reply(embed=embed, mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(VPSCog(bot))
