"""VM lifecycle: create wizard, reinstall, panel, credentials, power, suspend."""

from __future__ import annotations

import asyncio
import logging
import secrets
import string
from datetime import timedelta
from typing import Optional

import discord
from discord.ext import commands

from core.checks import is_staff
from core.config import Node, Settings
from core.distros import DEFAULT_DISTRO, get_distro
from core.provisioning import provision_vps
from core.qemu_manager import VPSRuntimeError
from core.store import STATE_OFF, STATE_RUNNING, STATE_SUSPENDED, Store, VPS
from core.ui import (
    ConfirmView,
    ManageView,
    create_prompt_embed,
    credentials_embed,
    error_embed,
    info_embed,
    ok_embed,
    plan_line,
    ram_text,
    terminal_embed,
    vps_manage_embed,
)
from core.utils import (
    iso,
    parse_cores,
    parse_disk_gb,
    parse_ram_mb,
    slugify,
    truncate,
    utcnow,
)

log = logging.getLogger("miracle.vps")


def random_password(length: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _ram_text(ram: int) -> str:
    return f"{ram // 1024}G" if ram % 1024 == 0 else f"{ram}M"


def validate_resources(settings: Settings, ram: int, cores: int, disk: int) -> list[str]:
    problems: list[str] = []
    if not settings.ram_min <= ram <= settings.ram_max:
        problems.append(
            f"RAM must be between **{ram_text(settings.ram_min)}** and "
            f"**{ram_text(settings.ram_max)}**."
        )
    if not settings.cpu_min <= cores <= settings.cpu_max:
        problems.append(f"Cores must be between **{settings.cpu_min}** and **{settings.cpu_max}**.")
    if not settings.disk_min <= disk <= settings.disk_max:
        problems.append(
            f"Disk must be between **{settings.disk_min}** and **{settings.disk_max}** GB."
        )
    return problems


def build_vm_name(member: discord.Member, store: Store) -> str:
    base = f"gtx-{slugify(member.display_name)}-{member.id % 10000:04d}"
    name = base
    counter = 1
    while store.get(name) is not None:
        counter += 1
        name = f"{base}-{counter}"
    return name


# ---------------------------------------------------------------------------
# Create wizard
# ---------------------------------------------------------------------------
class SpecsModal(discord.ui.Modal, title="Machine specifications"):
    ram_input = discord.ui.TextInput(
        label="RAM in GB (e.g. 8G, max 128G)", placeholder="8G", default="8G", max_length=12
    )
    disk_input = discord.ui.TextInput(
        label="Disk in GB (e.g. 64G, max 500G)", placeholder="64G", default="64G", max_length=12
    )
    cores_input = discord.ui.TextInput(
        label="CPU cores (e.g. 4, max 16)", placeholder="4", default="4", max_length=6
    )

    def __init__(self, flow: "CreateFlow") -> None:
        super().__init__()
        self.flow = flow
        self.ram_input.default = _ram_text(flow.ram)
        self.disk_input.default = f"{flow.disk}G"
        self.cores_input.default = str(flow.cores)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            ram = parse_ram_mb(self.ram_input.value)
            disk = parse_disk_gb(self.disk_input.value)
            cores = parse_cores(self.cores_input.value)
        except ValueError as exc:
            await interaction.response.send_message(
                embed=error_embed("Invalid specs", str(exc)), ephemeral=True
            )
            return

        problems = validate_resources(self.flow.cog.bot.settings, ram, cores, disk)
        if problems:
            await interaction.response.send_message(
                embed=error_embed("Invalid specs", "\n".join(problems)), ephemeral=True
            )
            return

        self.flow.ram, self.flow.disk, self.flow.cores = ram, disk, cores
        await interaction.response.defer()
        message = interaction.message
        if message is not None:
            await message.edit(embed=self.flow.embed(), view=self.flow)
        else:
            await interaction.followup.send(embed=self.flow.embed(), view=self.flow, ephemeral=True)


class CreateFlow(discord.ui.View):
    """The guided `>create` wizard: node -> specs -> deploy."""

    def __init__(self, cog: "VPSCog", author_id: int, member: discord.Member) -> None:
        super().__init__(timeout=600)
        self.cog = cog
        self.author_id = author_id
        self.member = member
        settings = cog.bot.settings
        self.nodes: tuple[Node, ...] = settings.nodes
        self.node: str = settings.nodes[0].name
        self.distro: str = DEFAULT_DISTRO
        self.ram: int = 8192
        self.disk: int = 64
        self.cores: int = 4
        self.renew: bool = True
        self.busy: bool = False
        if len(self.nodes) > 1:
            node_select: discord.ui.Select = discord.ui.Select(
                placeholder="1. Select a node",
                row=0,
                options=[
                    discord.SelectOption(
                        label=node.label, value=node.name, default=node.name == self.node
                    )
                    for node in self.nodes[:25]
                ],
            )
            node_select.callback = self._on_node  # type: ignore[assignment]
            self.add_item(node_select)

    def embed(self) -> discord.Embed:
        settings = self.cog.bot.settings
        return create_prompt_embed(
            self.member,
            node=settings.node(self.node).label,
            distro=self.distro,
            ram=self.ram,
            cores=self.cores,
            disk=self.disk,
            renew=self.renew,
            limits=(settings.ram_max, settings.cpu_max, settings.disk_max),
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This wizard isn't yours.", ephemeral=True)
            return False
        return True

    async def _on_node(self, interaction: discord.Interaction) -> None:
        self.node = interaction.data["values"][0]  # type: ignore[index]
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Set specs", emoji="⚙️", style=discord.ButtonStyle.primary, row=1)
    async def specs_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(SpecsModal(self))

    @discord.ui.button(label="Auto-renew: ON", emoji="🔄", style=discord.ButtonStyle.secondary, row=1)
    async def renew_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.renew = not self.renew
        button.label = f"Auto-renew: {'ON' if self.renew else 'OFF'}"
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Deploy", emoji="🚀", style=discord.ButtonStyle.success, row=2)
    async def deploy_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.busy:
            await interaction.response.send_message("Already deploying, hang on…", ephemeral=True)
            return
        self.busy = True
        await interaction.response.defer(thinking=True)

        vps, error = await self.cog.deploy(
            self.member,
            node=self.node,
            distro=self.distro,
            ram=self.ram,
            cores=self.cores,
            disk=self.disk,
            renew=self.renew,
        )
        try:
            await interaction.message.edit(
                embed=ok_embed(
                    "🚀 Deployment started",
                    f"`{vps.name}` is booting." if vps else "See the panel below.",
                ),
                view=None,
            )
        except (discord.HTTPException, AttributeError):
            pass

        if vps is None:
            await interaction.followup.send(embed=error_embed("Deployment failed", error))
            return

        self.stop()
        await self.cog.announce_deployment(interaction, vps)

    @discord.ui.button(label="Cancel", emoji="✖️", style=discord.ButtonStyle.danger, row=2)
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(
            embed=info_embed("Cancelled", "Nothing was deployed."), view=None
        )


# ---------------------------------------------------------------------------
# Cog
# ---------------------------------------------------------------------------
class VPSCog(commands.Cog):
    """Everything a machine owner needs."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._tasks: set[asyncio.Task] = set()

    # ---------------------------------------------------------------- helpers
    def spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _resolve_vps(self, ctx: commands.Context, member: Optional[discord.Member]) -> VPS | None:
        target = member or ctx.author
        if member is not None and member.id != ctx.author.id and not self.bot.is_staff(ctx.author):
            await ctx.reply(
                embed=error_embed("Not allowed", "Only staff can target another member's machine."),
                mention_author=False,
            )
            return None
        vps = self.bot.store.vps_for(target.id)
        if vps is None:
            if target.id == ctx.author.id:
                message = "You don't own a machine yet. Ask the staff team to deploy one for you."
            else:
                message = f"{target.mention} doesn't own a machine."
            await ctx.reply(embed=error_embed("No machine found", message), mention_author=False)
            return None
        return vps

    async def _cleanup_failed(self, vps: VPS) -> None:
        try:
            await self.bot.qemu.delete(vps)
        except VPSRuntimeError:
            log.warning("Could not clean up failed deployment %s", vps.name, exc_info=True)

    def _new_vps(
        self,
        *,
        name: str,
        member: discord.Member,
        node: str,
        distro: str,
        ram: int,
        cores: int,
        disk: int,
        renew: bool,
    ) -> VPS:
        settings = self.bot.settings
        created_at = utcnow()
        return VPS(
            name=name,
            owner_id=member.id,
            ram=ram,
            cores=cores,
            disk=disk,
            renew=renew,
            root_pass=random_password(20),
            distro=get_distro(distro).id,
            node=settings.node(node).name,
            created_at=iso(created_at),
            expires_at=iso(created_at + timedelta(days=settings.vps_ttl_days)),
            state=STATE_RUNNING,
        )

    async def _boot(self, vps: VPS) -> tuple[bool, str]:
        """Pick a free SSH port and boot the machine. Returns (ok, error)."""
        try:
            used = {item.ssh_port for item in self.bot.store.all() if item.ssh_port}
            vps.ssh_port = await self.bot.qemu.pick_port(used)
            await self.bot.qemu.create(vps)
        except VPSRuntimeError as exc:
            await self._cleanup_failed(vps)
            return False, str(exc)
        except Exception:
            await self._cleanup_failed(vps)
            log.exception("Unexpected failure while creating %s", vps.name)
            return False, "Unexpected error. Check the bot logs."
        await self.bot.store.add(vps)
        return True, ""

    # --------------------------------------------------------------- create
    async def deploy(
        self,
        member: discord.Member,
        *,
        node: str,
        distro: str,
        ram: int,
        cores: int,
        disk: int,
        renew: bool,
    ) -> tuple[VPS | None, str]:
        settings = self.bot.settings
        problems = validate_resources(settings, ram, cores, disk)
        if problems:
            return None, "\n".join(problems)
        if node not in {item.name for item in settings.nodes}:
            return None, "That node is no longer configured."

        existing = self.bot.store.vps_for(member.id)
        if existing is not None:
            return None, (
                f"{member.mention} already owns `{existing.name}`.\n"
                f"Use `>reinstall {member.mention}` to wipe and rebuild it, "
                f"or `>delete vps {member.mention}` first."
            )

        vps = self._new_vps(
            name=build_vm_name(member, self.bot.store),
            member=member,
            node=node,
            distro=distro,
            ram=ram,
            cores=cores,
            disk=disk,
            renew=renew,
        )
        ok, error = await self._boot(vps)
        if not ok:
            return None, error

        try:
            await member.send(embed=credentials_embed(vps, settings))
        except discord.Forbidden:
            log.info("Could not DM credentials to %s", member.id)

        self.spawn(provision_vps(self.bot, vps, notify=True))
        return vps, ""

    async def announce_deployment(self, interaction: discord.Interaction, vps: VPS) -> None:
        member = self.bot.get_user(vps.owner_id) or interaction.user
        embed = ok_embed(
            "✅ Machine deployed",
            f"`{vps.name}` is booting for {member.mention} on "
            f"**{self.bot.settings.node(vps.node).label}**.",
        )
        embed.add_field(name="◈ Image", value=get_distro(vps.distro).label, inline=True)
        embed.add_field(name="◈ Plan", value=plan_line(vps), inline=True)
        embed.add_field(
            name="◈ Renewal",
            value="Auto-renew **on**" if vps.renew else f"Expires {_when(vps)}",
            inline=True,
        )
        embed.add_field(name="◈ SSH port", value=f"`{vps.ssh_port}`", inline=True)
        embed.add_field(name="◈ Protection", value="exit detector on", inline=True)
        embed.add_field(name="⏳ Booting", value="~40 seconds", inline=True)
        embed.set_footer(text="Credentials are sent by DM · the panel controls everything else.")
        await interaction.followup.send(embed=embed, view=ManageView(self.bot, vps.name))

    @commands.command(
        name="create",
        aliases=["deploy", "new"],
        usage="@user",
        help="Open the deployment wizard for a member.",
    )
    @is_staff()
    @commands.guild_only()
    @commands.cooldown(2, 90, commands.BucketType.user)
    async def create(self, ctx: commands.Context, member: discord.Member) -> None:
        if member.bot:
            await ctx.reply(
                embed=error_embed("Invalid owner", "Bots can't own a machine."), mention_author=False
            )
            return

        existing = self.bot.store.vps_for(member.id)
        if existing is not None:
            await ctx.reply(
                embed=error_embed(
                    "Already deployed",
                    f"{member.mention} already owns `{existing.name}`.\n"
                    f"Use `{ctx.prefix}reinstall {member.mention}` to wipe and rebuild it, "
                    f"or `{ctx.prefix}delete vps {member.mention}` first.",
                ),
                mention_author=False,
            )
            return

        flow = CreateFlow(self, ctx.author.id, member)
        await ctx.reply(embed=flow.embed(), view=flow, mention_author=False)

    # ------------------------------------------------------------- reinstall
    @commands.command(name="reinstall", aliases=["rebuild", "reset"])
    @commands.guild_only()
    @is_staff()
    @commands.cooldown(2, 120, commands.BucketType.user)
    async def reinstall(self, ctx: commands.Context, member: discord.Member) -> None:
        """Wipe a machine and give the same member a brand new one."""
        vps = self.bot.store.vps_for(member.id)
        if vps is None:
            await ctx.reply(
                embed=error_embed("No machine found", f"{member.mention} doesn't own a machine."),
                mention_author=False,
            )
            return

        confirm = ConfirmView(ctx.author.id, confirm_label="Reinstall")
        embed = error_embed(
            "♻️ Reinstall this machine?",
            f"`{vps.name}` will be deleted **with all of its data** and rebuilt from scratch "
            "with a new password and a new port.\n\n"
            f"**Owner:** {member.mention}\n"
            f"**Image:** {get_distro(vps.distro).label}\n"
            f"**Plan:** {plan_line(vps)}\n"
            f"**Renewal:** {'auto-renew on' if vps.renew else 'auto-renew off'}\n\n"
            "This cannot be undone.",
        )
        message = await ctx.reply(embed=embed, view=confirm, mention_author=False)
        await confirm.wait()
        if not confirm.value:
            await message.edit(embed=info_embed("Reinstall cancelled"), view=None)
            return

        await message.edit(embed=info_embed("♻️ Reinstalling", f"Rebuilding `{vps.name}`…"), view=None)

        try:
            await self.bot.qemu.delete(vps)
        except VPSRuntimeError as exc:
            await message.edit(embed=error_embed("Reinstall failed", str(exc)), view=None)
            return
        await self.bot.store.remove(vps.name)

        fresh = self._new_vps(
            name=vps.name,
            member=member,
            node=vps.node,
            distro=vps.distro,
            ram=vps.ram,
            cores=vps.cores,
            disk=vps.disk,
            renew=vps.renew,
        )
        ok, error = await self._boot(fresh)
        if not ok:
            await message.edit(
                embed=error_embed("Reinstall failed", f"{error}\nThe old machine is already gone."),
                view=None,
            )
            return

        dm_ok = True
        try:
            await member.send(
                embed=info_embed("♻️ Your machine was reinstalled", f"`{fresh.name}` is fresh and booting.")
            )
            await member.send(embed=credentials_embed(fresh, self.bot.settings))
        except discord.Forbidden:
            dm_ok = False

        embed = ok_embed(
            "♻️ Reinstall finished",
            f"`{fresh.name}` was rebuilt for {member.mention} with a new port and password.",
        )
        embed.add_field(name="◈ Image", value=get_distro(fresh.distro).label, inline=True)
        embed.add_field(name="◈ Plan", value=plan_line(fresh), inline=True)
        embed.add_field(name="◈ SSH port", value=f"`{fresh.ssh_port}`", inline=True)
        embed.add_field(
            name="📬 Credentials",
            value="sent by DM" if dm_ok else "could not be delivered (DMs closed)",
            inline=True,
        )
        await message.edit(embed=embed, view=ManageView(self.bot, fresh.name))

        self.spawn(provision_vps(self.bot, fresh, notify=True))

    # ---------------------------------------------------------------- manage
    @commands.command(name="manage", aliases=["panel", "control"])
    @commands.guild_only()
    async def manage(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        state = await self.bot.qemu.probe(vps)
        await ctx.reply(
            embed=vps_manage_embed(vps, state, self.bot.settings),
            view=ManageView(self.bot, vps.name),
            mention_author=False,
        )

    @commands.command(name="myvps", aliases=["mine", "vpsinfo"])
    @commands.guild_only()
    async def myvps(self, ctx: commands.Context) -> None:
        vps = self.bot.store.vps_for(ctx.author.id)
        if vps is None:
            await ctx.reply(
                embed=error_embed("No machine found", "You don't own a machine yet."),
                mention_author=False,
            )
            return
        state = await self.bot.qemu.probe(vps)
        await ctx.reply(
            embed=vps_manage_embed(vps, state, self.bot.settings),
            view=ManageView(self.bot, vps.name),
            mention_author=False,
        )

    # ------------------------------------------------------------------- ssh
    @commands.command(name="ssh", aliases=["creds", "credentials"])
    @commands.guild_only()
    @commands.cooldown(3, 60, commands.BucketType.user)
    async def ssh(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        target = member or ctx.author
        try:
            await target.send(embed=credentials_embed(vps, self.bot.settings))
        except discord.Forbidden:
            await ctx.reply(
                embed=error_embed(
                    "DM could not be delivered",
                    f"{target.mention} has DMs closed. Credentials are never posted in a channel.",
                ),
                mention_author=False,
            )
            return
        await ctx.reply(
            embed=ok_embed("📬 Sent", f"Credentials sent to {target.mention}'s DMs."),
            mention_author=False,
        )

    # ---------------------------------------------------------------- terminal
    @commands.command(name="sshx", aliases=["terminal", "shell", "webterm"])
    @commands.guild_only()
    @commands.cooldown(2, 60, commands.BucketType.user)
    async def sshx(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Open an sshx browser terminal inside the machine and DM the link."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        target = member or ctx.author
        async with ctx.typing():
            try:
                url = await self.bot.qemu.start_terminal(vps)
            except VPSRuntimeError as exc:
                await ctx.reply(
                    embed=error_embed("Terminal failed", str(exc)), mention_author=False
                )
                return
            await self.bot.store.update(vps.name, sshx_url=url, sshx_url_at=iso(utcnow()))
        try:
            await target.send(embed=terminal_embed(vps, url))
        except discord.Forbidden:
            await ctx.reply(
                embed=error_embed(
                    "DM could not be delivered",
                    f"{target.mention} has DMs closed. Terminal links are never posted in a channel.",
                ),
                mention_author=False,
            )
            return
        await ctx.reply(
            embed=ok_embed(
                "🖥️ Terminal ready",
                f"The sshx link was sent to {target.mention}'s DMs.\n"
                "-# Run the command again for a fresh link.",
            ),
            mention_author=False,
        )

    # -------------------------------------------------------------- lifecycle
    async def _power(self, ctx: commands.Context, member: Optional[discord.Member], action: str) -> None:
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return

        async with ctx.typing():
            try:
                if action == "suspend":
                    state = await self.bot.qemu.suspend(vps)
                    await self.bot.store.update(
                        vps.name,
                        state=STATE_SUSPENDED,
                        suspend_reason=f"Suspended by {ctx.author}",
                        suspended_at=iso(utcnow()),
                        last_state=state.runstate,
                    )
                elif action == "stop":
                    state = await self.bot.qemu.stop(vps)
                    await self.bot.store.update(
                        vps.name, state=STATE_OFF, last_state=state.runstate
                    )
                elif action == "restart":
                    state = await self.bot.qemu.restart(vps)
                    await self.bot.store.update(
                        vps.name,
                        state=STATE_RUNNING,
                        suspend_reason="",
                        suspended_at=None,
                        last_state=state.runstate,
                    )
                else:  # resume / start
                    state = await self.bot.qemu.resume(vps)
                    await self.bot.store.update(
                        vps.name,
                        state=STATE_RUNNING,
                        suspend_reason="",
                        suspended_at=None,
                        last_state=state.runstate,
                    )
            except VPSRuntimeError as exc:
                await ctx.reply(
                    embed=error_embed(f"Could not {action}", str(exc)), mention_author=False
                )
                return

        done = {
            "suspend": ("⏸️ Machine suspended", "Frozen in place — memory and disk are kept."),
            "resume": ("▶️ Machine running", "It continues exactly where it stopped."),
            "start": ("▶️ Machine running", "It continues exactly where it stopped."),
            "stop": ("⏹️ Machine powered off", "The disk is kept, so data stays intact."),
            "restart": ("🔄 Machine restarted", "It should be reachable again in ~40 seconds."),
        }[action]
        await ctx.reply(embed=ok_embed(done[0], f"`{vps.name}` — {done[1]}"), mention_author=False)

    @commands.command(name="suspend", aliases=["pause", "freeze"])
    @commands.guild_only()
    async def suspend(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Freeze the machine; RAM and disk stay exactly as they are."""
        await self._power(ctx, member, "suspend")

    @commands.command(name="resume", aliases=["unsuspend", "unpause", "thaw"])
    @commands.guild_only()
    async def resume(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Continue a suspended machine, or boot one that was powered off."""
        await self._power(ctx, member, "resume")

    @commands.command(name="start", aliases=["boot"])
    @commands.guild_only()
    async def start(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        await self._power(ctx, member, "start")

    @commands.command(name="stop", aliases=["shutdown", "poweroff"])
    @commands.guild_only()
    async def stop(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        await self._power(ctx, member, "stop")

    @commands.command(name="restart", aliases=["reboot"])
    @commands.guild_only()
    async def restart(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        await self._power(ctx, member, "restart")

    # ----------------------------------------------------------------- repair
    @commands.command(name="repair", aliases=["fix", "check"])
    @commands.guild_only()
    @is_staff()
    @commands.cooldown(2, 60, commands.BucketType.user)
    async def repair(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Bring a machine back: resume it, or boot it, then check SSH."""
        vps = await self._resolve_vps(ctx, member)
        if vps is None:
            return
        async with ctx.typing():
            state = await self.bot.qemu.probe(vps)
            fixed = False
            try:
                if state.runstate != "running":
                    state = await self.bot.qemu.resume(vps)
                    fixed = True
                    await self.bot.store.update(
                        vps.name, state=STATE_RUNNING, suspend_reason="", suspended_at=None
                    )
            except VPSRuntimeError as exc:
                await ctx.reply(embed=error_embed("Repair failed", str(exc)), mention_author=False)
                return
            result = await provision_vps(self.bot, vps, notify=False, timeout=45.0)
            if result.running:
                embed = ok_embed(
                    "🛠️ Machine repaired",
                    f"`{vps.name}` is online."
                    + (" It was suspended and has been resumed." if fixed else ""),
                )
                embed.add_field(
                    name="◈ Health",
                    value=(
                        f"QEMU `{result.runstate}`\n"
                        f"SSH {'reachable' if result.ssh_ready else 'not answering yet'}"
                    ),
                    inline=True,
                )
                embed.add_field(
                    name="◈ Connect", value=f"`ssh -p {vps.ssh_port} root@...`", inline=True
                )
            else:
                embed = error_embed(
                    "Repair did not finish",
                    truncate("\n".join(result.errors) or f"state: {result.runstate}", 1500),
                )
        await ctx.reply(embed=embed, mention_author=False)


def _when(vps: VPS) -> str:
    expires = vps.expires_dt()
    if expires is None:
        return "unknown"
    return f"<t:{int(expires.timestamp())}:R>"


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(VPSCog(bot))
