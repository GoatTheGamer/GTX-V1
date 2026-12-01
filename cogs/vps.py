"""VM lifecycle: `>create` wizard, deploy, panel, credentials, sshx, power."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Optional

import discord
from discord.ext import commands

from core.checks import is_staff
from core.distros import Distro, distro_choices, get_distro
from core.docker_manager import VPSRuntimeError, random_password, random_vm_name
from core.provisioning import provision_vps
from core.store import STATE_INSTALLING, STATE_OFF, STATE_RUNNING, STATE_SUSPENDED, VPS
from core.ui import (
    ConfirmView,
    ManageView,
    create_prompt_embed,
    credentials_embed,
    error_embed,
    info_embed,
    ok_embed,
    terminal_embed,
    vps_manage_embed,
)
from core.utils import iso, truncate, utcnow

log = logging.getLogger("miracle.vps")


# ---------------------------------------------------------------------------
# >create @user  ->  pick the OS  ->  deploy
# ---------------------------------------------------------------------------
class CreateView(discord.ui.View):
    """One spec for everybody: the only choice is the operating system."""

    def __init__(self, cog: "VPSCog", author: discord.abc.User, member: discord.Member, distro_key: str) -> None:
        super().__init__(timeout=240)
        self.cog = cog
        self.author = author
        self.member = member
        self.distro_key = distro_key

        select = discord.ui.Select(
            placeholder="Choose the operating system…",
            row=0,
            options=[
                discord.SelectOption(
                    label=distro.label,
                    value=distro.key,
                    description=distro.release,
                    emoji=distro.emoji,
                    default=distro.key == distro_key,
                )
                for distro in distro_choices()
            ],
        )
        select.callback = self._choose
        self.add_item(select)

        deploy = discord.ui.Button(label="Deploy", emoji="🚀", style=discord.ButtonStyle.success, row=1)
        deploy.callback = self._deploy
        self.add_item(deploy)

        cancel = discord.ui.Button(label="Cancel", emoji="✖️", style=discord.ButtonStyle.secondary, row=1)
        cancel.callback = self._cancel
        self.add_item(cancel)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await interaction.response.send_message(
                "Run `>create` yourself to deploy a machine.", ephemeral=True
            )
            return False
        return True

    def _summary(self) -> discord.Embed:
        settings = self.cog.bot.settings
        return create_prompt_embed(
            self.member,
            node=settings.default_node,
            distro=self.distro_key,
            ram=settings.vps_ram,
            cores=settings.vps_cores,
            disk=settings.vps_disk,
            renew=True,
        )

    async def _choose(self, interaction: discord.Interaction) -> None:
        self.distro_key = interaction.data["values"][0]  # type: ignore[index]
        await interaction.response.edit_message(embed=self._summary(), view=self)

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
        await self.cog.deploy(self.member, self.distro_key, channel=interaction.channel)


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
                    embed=error_embed(
                        "Not allowed", "Only staff can act on another member's machine."
                    ),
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

        distro_key = self.bot.settings.default_distro
        view = CreateView(self, ctx.author, member, distro_key)
        await ctx.reply(embed=view._summary(), view=view, mention_author=False)

    async def deploy(
        self,
        member: discord.Member,
        distro_key: str,
        *,
        channel: Optional[discord.abc.Messageable] = None,
        message: Optional[discord.Message] = None,
    ) -> Optional[VPS]:
        """Build the container, wait for it, then hand over the credentials."""
        bot = self.bot
        settings = bot.settings
        distro = get_distro(distro_key)

        async def update(embed: discord.Embed) -> None:
            if message is not None:
                try:
                    await message.edit(embed=embed, view=None)
                    return
                except discord.HTTPException:
                    pass
            if channel is not None:
                await channel.send(embed=embed)

        name = self._unique_name()
        password = random_password(24)
        port = await asyncio.to_thread(bot.docker.pick_port, bot.store.used_ports())
        vps = VPS(
            name=name,
            owner_id=member.id,
            ram=settings.vps_ram,
            cores=settings.vps_cores,
            disk=settings.vps_disk,
            renew=True,
            root_pass=password,
            ssh_port=port,
            distro=distro.key,
            node=settings.default_node,
            container=name,
            volume=f"{name}_data",
            image=settings.image_for(distro.key),
            hostname=name,
            created_at=iso(utcnow()),
            expires_at=iso(utcnow() + timedelta(days=settings.vps_ttl_days)),
            state=STATE_INSTALLING,
        )
        await bot.store.add(vps)

        progress = discord.Embed(
            title="🚀  Building your machine",
            description=(
                f"`{vps.name}` · {distro.emoji} **{distro.label}**\n"
                f"**{settings.vps_ram // 1024} GB** RAM · **{settings.vps_cores}** vCPU · "
                f"**{settings.vps_disk} GB** disk\n"
                "─" * 18
            ),
            color=0x8B5CF6,
        )
        progress.add_field(name="Steps", value="`1` image\n`2` container\n`3` boot", inline=False)
        await update(progress)

        try:
            await bot.store.update(vps.name, last_state="pulling")
            await bot.docker.create(vps)
        except VPSRuntimeError as exc:
            await bot.store.update(vps.name, state=STATE_OFF, last_state="failed")
            await update(
                error_embed(
                    "Deployment failed",
                    f"`{vps.name}` could not be created.\n```{truncate(str(exc), 900)}```\n"
                    f"Clean it up with `>delete vps {member.mention}`.",
                )
            )
            return None

        await bot.store.update(vps.name, last_state="booting")
        result = await provision_vps(bot, vps, notify=True, prepare=True)
        if result.sshx:
            await bot.store.update(vps.name, sshx_installed=True)

        fresh = bot.store.get(vps.name) or vps
        bot.add_view(ManageView(bot, vps.name))
        state = await bot.docker.probe(fresh)
        panel = vps_manage_embed(fresh, state, settings)

        if not result.running:
            await update(
                error_embed(
                    "Machine built, but it did not come up",
                    "\n".join(result.errors) or "The container exited immediately.",
                )
            )
            return fresh

        await update(panel)
        if channel is not None:
            note = "✅ Machine ready" if result.ssh_ready else "⏳ Machine booting"
            await channel.send(
                embed=ok_embed(
                    note,
                    f"{member.mention} your machine `{fresh.name}` is deployed "
                    f"({distro.label}, {settings.spec_line}).\n"
                    "Credentials were sent by DM — the panel above controls it.",
                )
            )
        return fresh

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
                "⚠️ Confirm reinstall",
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

        await msg.edit(
            embed=info_embed("Rebuilding", f"Rebuilding `{vps.name}`…"), view=None
        )
        password = random_password(24)
        try:
            await self.bot.docker.delete(vps)
            await self.bot.store.update(
                vps.name,
                root_pass=password,
                state=STATE_INSTALLING,
                sshx_url=None,
                sshx_url_at=None,
                sshx_installed=False,
                suspend_reason="",
                suspended_at=None,
            )
            await self.bot.docker.create(vps)
        except VPSRuntimeError as exc:
            await self.bot.store.update(vps.name, state=STATE_OFF)
            await msg.edit(embed=error_embed("Reinstall failed", truncate(str(exc), 900)))
            return

        await self.bot.store.update(vps.name, root_pass=password, sshx_installed=False)
        fresh = self.bot.store.get(vps.name) or vps
        result = await provision_vps(self.bot, fresh, notify=False)
        await msg.edit(
            embed=vps_manage_embed(
                fresh, await self.bot.docker.probe(fresh), self.bot.settings
            )
        )
        try:
            owner = self.bot.get_user(vps.owner_id) or await self.bot.fetch_user(vps.owner_id)
            await owner.send(embed=credentials_embed(fresh, self.bot.settings))
            if result.ssh_ready:
                await owner.send(embed=ok_embed("Rebuild finished", f"`{fresh.name}` is online again."))
        except (discord.HTTPException, AttributeError):
            pass

    # ------------------------------------------------------------------ panel
    @commands.command(name="manage", aliases=["panel", "control"])
    @commands.guild_only()
    async def manage(
        self, ctx: commands.Context, member: Optional[discord.Member] = None
    ) -> None:
        """Open the control panel (buttons for everything)."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        state = await self.bot.docker.probe(vps)
        view = ManageView(self.bot, vps.name)
        await ctx.reply(
            embed=vps_manage_embed(vps, state, self.bot.settings), view=view, mention_author=False
        )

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
        await ctx.reply(
            embed=vps_manage_embed(vps, state, self.bot.settings), mention_author=False
        )

    # -------------------------------------------------------------------- ssh
    @commands.command(name="ssh", aliases=["creds", "credentials"])
    @commands.guild_only()
    async def ssh(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Send the SSH credentials by DM."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        target = ctx.author
        try:
            await target.send(embed=credentials_embed(vps, self.bot.settings))
        except discord.Forbidden:
            await ctx.reply(
                embed=error_embed(
                    "DM could not be delivered",
                    "Enable DMs from this server and try again — credentials are never "
                    "posted in a channel.",
                ),
                mention_author=False,
            )
            return
        await ctx.reply(
            embed=ok_embed("🔐 Credentials sent", "Check your DMs."), mention_author=False
        )

    # ------------------------------------------------------------------- sshx
    @commands.command(name="sshx", aliases=["terminal", "webterm", "shell"])
    @commands.guild_only()
    @commands.cooldown(2, 60, commands.BucketType.user)
    async def sshx(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Open an sshx browser terminal inside the machine and DM the link."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            try:
                url = await self.bot.docker.start_terminal(vps)
            except VPSRuntimeError as exc:
                await ctx.reply(
                    embed=error_embed("Terminal failed", truncate(str(exc), 1500)),
                    mention_author=False,
                )
                return
            await self.bot.store.update(vps.name, sshx_url=url, sshx_url_at=iso(utcnow()))
        try:
            await ctx.author.send(embed=terminal_embed(vps, url))
        except discord.Forbidden:
            await ctx.reply(
                embed=error_embed(
                    "DM could not be delivered",
                    "Enable DMs from this server and run the command again.",
                ),
                mention_author=False,
            )
            return
        await ctx.reply(
            embed=ok_embed(
                "🖥️ Terminal ready",
                f"Your sshx link for `{vps.name}` was sent to your DMs.\n"
                "-# Run the command again for a fresh link.",
            ),
            mention_author=False,
        )

    # --------------------------------------------------------------- password
    @commands.command(name="password", aliases=["passwd", "repass"])
    @commands.guild_only()
    async def password(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Generate a new random root password and apply it in the guest."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            new_password = random_password(24)
            applied = await self.bot.docker.change_password(vps, new_password)
            if not applied:
                await ctx.reply(
                    embed=error_embed(
                        "Could not change the password",
                        "The machine must be running and reachable over SSH. Resume it and retry.",
                    ),
                    mention_author=False,
                )
                return
            await self.bot.store.update(vps.name, root_pass=new_password)
        vps.root_pass = new_password
        try:
            await ctx.author.send(embed=credentials_embed(vps, self.bot.settings))
        except discord.Forbidden:
            pass
        await ctx.reply(
            embed=ok_embed(
                "🔑 Password rotated",
                f"A new random password is live on `{vps.name}` and was sent to your DMs.",
            ),
            mention_author=False,
        )

    # ------------------------------------------------------------------ power
    @commands.command(name="suspend", aliases=["pause", "freeze"])
    @commands.guild_only()
    async def suspend(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Freeze the machine in place (memory kept)."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        await self.bot.docker.suspend(vps)
        await self.bot.store.update(
            vps.name,
            state=STATE_SUSPENDED,
            suspend_reason=f"Suspended by {ctx.author}",
            suspended_at=iso(utcnow()),
        )
        await ctx.reply(
            embed=ok_embed(
                "⏸️ Machine suspended",
                f"`{vps.name}` is frozen with its memory intact. `{ctx.prefix}resume` continues "
                "the same session.",
            ),
            mention_author=False,
        )

    @commands.command(name="resume", aliases=["unpause", "thaw", "start", "boot"])
    @commands.guild_only()
    async def resume(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Continue a suspended machine."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            await self.bot.docker.resume(vps)
            await self.bot.store.update(
                vps.name, state=STATE_RUNNING, suspend_reason="", suspended_at=None
            )
            self.bot.schedule_recovery(vps.name)
        await ctx.reply(
            embed=ok_embed(
                "▶️ Machine running",
                f"`{vps.name}` is live again. `{ctx.prefix}sshx` opens a browser terminal.",
            ),
            mention_author=False,
        )

    @commands.command(name="restart", aliases=["reboot"])
    @commands.guild_only()
    async def restart(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Restart the machine."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            await self.bot.docker.restart(vps)
            await self.bot.store.update(
                vps.name, state=STATE_RUNNING, suspend_reason="", suspended_at=None
            )
            self.bot.schedule_recovery(vps.name)
        await ctx.reply(
            embed=ok_embed("🔄 Machine restarted", f"`{vps.name}` is rebooting."),
            mention_author=False,
        )

    @commands.command(name="stop", aliases=["halt", "shutdown"])
    @commands.guild_only()
    @is_staff()
    async def stop(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Power the machine down gently (keeps the disk)."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            await self.bot.docker.stop(vps)
            await self.bot.store.update(vps.name, state=STATE_OFF, last_state="stopped")
        await ctx.reply(
            embed=ok_embed(
                "⏹️ Machine stopped",
                f"`{vps.name}` is powered off. Its disk is kept — `{ctx.prefix}resume` boots it.",
            ),
            mention_author=False,
        )

    # ----------------------------------------------------------------- repair
    @commands.command(name="repair", aliases=["fix", "recover"])
    @commands.guild_only()
    async def repair(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Bring a machine back up, re-apply its hostname and reinstall sshx."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            state = await self.bot.docker.probe(vps)
            if state.status == "paused":
                await self.bot.docker.resume(vps)
            elif state.status != "running":
                try:
                    await self.bot.docker.resume(vps)
                except VPSRuntimeError:
                    await self.bot.docker.create(vps)
            await self.bot.store.update(
                vps.name, state=STATE_RUNNING, suspend_reason="", suspended_at=None
            )
            result = await provision_vps(self.bot, vps, notify=False)
        status = "✅ online" if result.running and result.ssh_ready else "⏳ still booting"
        embed = ok_embed(
            "🛠️ Repair finished",
            f"`{vps.name}` is {status}.\n"
            f"hostname {'applied' if result.hostname else 'pending'} · "
            f"sshx {'installed' if result.sshx else 'will retry'}",
        )
        await ctx.reply(embed=embed, mention_author=False)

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
                f"📜 {vps.name}",
                f"```{truncate(tail.replace('`', ''), 1800) or 'no output yet'}```",
            ),
            mention_author=False,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(VPSCog(bot))
