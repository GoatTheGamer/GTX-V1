"""VPS commands: create, list, manage, sshx, delete, renew and more."""
import datetime
import logging
from typing import Optional

import discord
from discord.ext import commands

import config
import utils
from utils import EMOJI, fail, note, ok, warn

log = logging.getLogger("goatthebot")


def _check_range(name, value, low, high, unit):
    if value is None:
        return None
    if value < low or value > high:
        raise commands.BadArgument(
            "{0} must be between {1} and {2} {3}.".format(name, low, high, unit))
    return value


class ManageView(discord.ui.View):
    """Select a VPS, then use only start / stop / restart / SSHX."""

    def __init__(self, ctx, target, rows):
        super().__init__(timeout=300)
        self.ctx = ctx
        self.target = target
        self.rows = {str(r["id"]): r for r in rows}
        self.selected_id = str(rows[0]["id"])
        self.message = None
        select = discord.ui.Select(placeholder="Choose a VPS",
                                   options=self._options())
        select.callback = self.on_select
        self.select = select
        self.add_item(select)

    def _options(self):
        options = []
        for key, row in list(self.rows.items())[:25]:
            options.append(discord.SelectOption(
                label="{0} [{1}]".format(row["label"], row["status"]),
                value=key,
                description="RAM {0}MB | {1} vCore | {2}GB".format(
                    row["ram"], row["cores"], row["disk"]),
                emoji=utils.STATUS_EMOJI.get(row["status"], "\u26aa"),
                default=(key == self.selected_id),
            ))
        return options

    def _refresh_options(self):
        self.select.options = self._options()

    async def build(self):
        row = self.rows[self.selected_id]
        embed = utils.vps_card(row)
        embed.set_footer(text="{0} | {1}start \u2022 {1}stop \u2022 "
                              "{1}restart \u2022 {1}sshx".format(
                                  config.BOT_NAME, config.PREFIX))
        return embed

    async def interaction_check(self, interaction):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message(
                embed=fail("This panel is not for you."), ephemeral=True)
            return False
        return True

    async def on_select(self, interaction):
        self.selected_id = interaction.data["values"][0]
        await interaction.response.edit_message(embed=await self.build(),
                                                view=self)

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    async def _action(self, interaction, action):
        row = self.rows[self.selected_id]
        await interaction.response.defer()
        manager = self.ctx.bot.vps
        try:
            if action == "start":
                new = await manager.start(row)
            elif action == "stop":
                new = await manager.stop(row)
            elif action == "restart":
                new = await manager.restart(row)
            else:
                raise RuntimeError("Unknown action.")
        except Exception as exc:
            await interaction.followup.send(embed=fail(str(exc)), ephemeral=True)
            return
        self.rows[self.selected_id] = new
        self._refresh_options()
        await interaction.edit_original_response(embed=await self.build(),
                                                 view=self)

    @discord.ui.button(label="Start", emoji="\u25b6\ufe0f",
                       style=discord.ButtonStyle.success)
    async def start_btn(self, interaction, button):
        await self._action(interaction, "start")

    @discord.ui.button(label="Stop", emoji="\u23f9\ufe0f",
                       style=discord.ButtonStyle.danger)
    async def stop_btn(self, interaction, button):
        await self._action(interaction, "stop")

    @discord.ui.button(label="Restart", emoji="\U0001f504",
                       style=discord.ButtonStyle.primary)
    async def restart_btn(self, interaction, button):
        await self._action(interaction, "restart")

    @discord.ui.button(label="SSHX", emoji="\U0001f50c",
                       style=discord.ButtonStyle.secondary)
    async def ssh_btn(self, interaction, button):
        row = self.rows[self.selected_id]
        await interaction.response.defer(ephemeral=True)
        try:
            link = await self.ctx.bot.vps.sshx(row)
        except Exception as exc:
            log.warning("sshx failed for %s: %s", row["container"], exc)
            return await interaction.followup.send(embed=fail(str(exc)),
                                                   ephemeral=True)
        log.info("sshx link ready for %s", row["container"])
        await interaction.followup.send(embed=utils.sshx_card(row, link),
                                        ephemeral=True)


class ConfirmDelete(discord.ui.View):
    def __init__(self, ctx, row):
        super().__init__(timeout=90)
        self.ctx = ctx
        self.row = row

    async def interaction_check(self, interaction):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message(
                embed=fail("This confirmation is not for you."), ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Delete forever", emoji="\U0001f5d1\ufe0f",
                       style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        await interaction.response.defer()
        try:
            await self.ctx.bot.vps.destroy(self.row)
        except Exception as exc:
            return await interaction.followup.send(embed=fail(str(exc)),
                                                   ephemeral=True)
        self.stop()
        await interaction.edit_original_response(
            embed=ok("VPS `{0}` is deleted. Its IPv4 `{1}` is free again.".format(
                self.row["label"], self.row.get("ip") or "address")), view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(
            embed=note("Delete cancelled."), view=None)


class RenewView(discord.ui.View):
    """Renewal button, sent to the user in a direct message."""

    def __init__(self, bot, row):
        super().__init__(timeout=86400)
        self.bot = bot
        self.row = row

    async def interaction_check(self, interaction):
        if interaction.user.id != self.row["owner_id"]:
            await interaction.response.send_message(
                embed=fail("This renewal is not for you."), ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Renew now", emoji="\U0001f504",
                       style=discord.ButtonStyle.success)
    async def renew(self, interaction, button):
        await interaction.response.defer()
        row = self.bot.db.get(self.row["id"])
        if row is None:
            return await interaction.edit_original_response(
                embed=fail("This VPS no longer exists."), view=None)
        try:
            row = self.bot.vps.extend(row)
            if row["status"] in ("expired", "stopped"):
                try:
                    row = await self.bot.vps.start(row)
                except Exception:
                    pass
        except Exception as exc:
            return await interaction.edit_original_response(
                embed=fail(str(exc)), view=None)
        self.stop()
        embed = ok("Your VPS `{0}` is renewed for **{1} days**.\n"
                   "New expiry: <t:{2}:R>".format(
                       row["label"], config.RENEW_DAYS,
                       int(datetime.datetime.fromisoformat(
                           row["expires_at"]).timestamp())),
                   "Renewed")
        await interaction.edit_original_response(embed=embed, view=None)


class VPS(commands.Cog):
    """Create and control VPS instances."""

    def __init__(self, bot):
        self.bot = bot
        # One create per (admin, member) at a time: a double click must not
        # make two VPS.
        self._busy = set()

    # ------------------------------------------------------------- helpers
    async def _rows_for(self, ctx, member):
        target = member or ctx.author
        if target.id != ctx.author.id and not await utils.is_admin(
                self.bot, ctx.author.id):
            return None, fail("You can only use this on your own VPS.")
        rows = self.bot.db.vps_of(target.id)
        if not rows:
            return None, fail("No VPS found for {0}.".format(target.mention))
        return rows, None

    async def _send_sshx(self, ctx, row, ephemeral=False):
        message = await ctx.send(embed=note(
            "{0} Opening an sshx.io session for `{1}`...".format(
                EMOJI["link"], row["label"])))
        try:
            link = await self.bot.vps.sshx(row)
        except Exception as exc:
            log.warning("sshx failed for %s: %s", row["container"], exc)
            return await message.edit(embed=fail(str(exc)))
        log.info("sshx link ready for %s", row["container"])
        await message.edit(embed=utils.sshx_card(row, link))

    # -------------------------------------------------------------- public
    @commands.command(name="vpslist", aliases=["list", "myvps", "servers"])
    async def vpslist(self, ctx, member: Optional[discord.Member] = None):
        """List your VPS with status and expiry."""
        rows, error = await self._rows_for(ctx, member)
        if error:
            return await ctx.send(embed=error)
        target = member or ctx.author
        embed = utils.card("{0} VPS of {1}".format(EMOJI["list"],
                                                   target.display_name),
                           "Access is through `{0}sshx` only.".format(
                               config.PREFIX))
        for row in rows[:20]:
            embed.add_field(
                name="{0} {1}".format(utils.STATUS_EMOJI.get(row["status"],
                                                            "\u26aa"),
                                      row["label"]),
                value=("`{0}` \u2022 `{1} MB` RAM \u2022 `{2}` vCore\n"
                       "IPv4 `{3}` \u2022 expires in `{4}d`").format(
                    row["status"].title(), row["ram"], row["cores"],
                    row.get("ip") or "not set",
                    utils.days_left(row["expires_at"])),
                inline=False)
        embed.set_footer(text="{0} | Use {1}manage to control a VPS".format(
            config.BOT_NAME, config.PREFIX))
        await ctx.send(embed=embed)

    @commands.command(name="manage", aliases=["panel", "control"])
    async def manage(self, ctx, member: Optional[discord.Member] = None):
        """Open the control panel: start, stop, restart, SSHX."""
        rows, error = await self._rows_for(ctx, member)
        if error:
            return await ctx.send(embed=error)
        target = member or ctx.author
        view = ManageView(ctx, target, rows)
        view.message = await ctx.send(embed=await view.build(), view=view)

    @commands.command(name="sshx", aliases=["ssh", "credentials"])
    async def sshx(self, ctx, member: Optional[discord.Member] = None):
        """Open an sshx.io terminal link for your VPS."""
        rows, error = await self._rows_for(ctx, member)
        if error:
            return await ctx.send(embed=error)
        if len(rows) > 1:
            embed = utils.card("{0} SSHX Access".format(EMOJI["link"]),
                               "You have **{0}** VPS. Pick one:".format(
                                   len(rows)))
            for row in rows[:20]:
                embed.add_field(
                    name="{0} {1}".format(utils.STATUS_EMOJI.get(
                        row["status"], "\u26aa"), row["label"]),
                    value="`{0}sshx` on your own VPS, or use `{1}manage`".format(
                        config.PREFIX, config.PREFIX),
                    inline=False)
            return await ctx.send(embed=embed)
        await self._send_sshx(ctx, rows[0])

    # --------------------------------------------------------------- admin
    @commands.command(name="create", aliases=["deploy", "new"])
    @commands.cooldown(3, 30, commands.BucketType.user)
    @utils.admin_only()
    async def create(self, ctx, member: discord.Member,
                     ram: Optional[int] = None,
                     cores: Optional[int] = None,
                     disk: Optional[int] = None):
        """Create a VPS for a user. RAM in MB, cores in vCPU, disk in GB."""
        ram = _check_range("RAM", ram, config.MIN_RAM, config.MAX_RAM, "MB")
        cores = _check_range("CPU", cores, config.MIN_CORES, config.MAX_CORES,
                             "vCore")
        disk = _check_range("Disk", disk, config.MIN_DISK, config.MAX_DISK, "GB")
        ram = ram or config.DEFAULT_RAM
        cores = cores or config.DEFAULT_CORES
        disk = disk or config.DEFAULT_DISK

        key = (ctx.author.id, member.id)
        if key in self._busy:
            return await ctx.send(embed=warn(
                "A VPS for {0} is already being built.\nWait for it to "
                "finish.".format(member.mention)))
        self._busy.add(key)
        try:
            await self._create_now(ctx, member, ram, cores, disk)
        finally:
            self._busy.discard(key)

    async def _create_now(self, ctx, member, ram, cores, disk):
        if not await self.bot.vps.available():
            summary = await self.bot.vps.node_summary()
            return await ctx.send(embed=fail(
                "The VPS backend is not ready.\n**Backend** {0}\n"
                "**Reason** {1}".format(summary["title"],
                                        summary["reason"] or
                                        summary["detail"])))

        existing = self.bot.db.vps_of(member.id)
        if len(existing) >= config.MAX_VPS_PER_USER and ctx.author.id != config.OWNER_ID:
            return await ctx.send(embed=warn(
                "{0} already has `{1}` VPS. The limit is `{2}`.".format(
                    member.mention, len(existing), config.MAX_VPS_PER_USER)))

        label = "{0}-{1}".format(
            "".join(c for c in member.name.lower() if c.isalnum())[:12] or "vps",
            ctx.message.id % 10000)
        message = await ctx.send(embed=note(
            "{0} Building a VPS for {1}...\nThis takes about a minute on "
            "the first run.".format(EMOJI["rocket"], member.mention)))

        try:
            row = await self.bot.vps.create(
                owner_id=member.id, owner_name=member.name, label=label,
                ram=ram, cores=cores, disk=disk)
        except Exception as exc:
            log.warning("create failed for %s: %s", member, exc)
            return await message.edit(embed=fail(str(exc)))

        await message.edit(embed=ok(
            "VPS `{0}` is online for {1}.\nIPv4 `{2}`".format(
                row["label"], member.mention, row["ip"]), "VPS Created"))
        await ctx.send(embed=utils.vps_card(row))

        try:
            await member.send(embed=utils.vps_card(row))
        except discord.Forbidden:
            pass

        await self.bot.log_embed(utils.card(
            "{0} VPS created".format(EMOJI["sparkle"]),
            "**Owner** {0} `{1}`\n**Admin** {2}\n**Plan** `{3} MB` / `{4}` "
            "vCore / `{5} GB`\n**IPv4** `{6}`\n**Backend** `{7}`".format(
                member.mention, member.id, ctx.author.mention, row["ram"],
                row["cores"], row["disk"], row["ip"], row["backend"]),
            utils.GREEN))
        await self.bot.log_action("{0} created VPS {1} for {2}".format(
            ctx.author, row["label"], member))

    @commands.command(name="delete", aliases=["destroy", "remove"])
    @utils.admin_only()
    async def delete(self, ctx, member: discord.Member):
        """Delete a user's VPS after a confirmation click."""
        rows = self.bot.db.vps_of(member.id)
        if not rows:
            return await ctx.send(embed=fail(
                "No VPS found for {0}.".format(member.mention)))
        row = rows[0]
        embed = utils.card(
            "{0} Delete VPS".format(EMOJI["trash"]),
            "Delete `{0}` for {1}?\n\nAll data inside is lost. This cannot "
            "be undone.".format(row["label"], member.mention), utils.RED)
        embed.add_field(name="Plan", value="`{0} MB` / `{1}` vCore / "
                                          "`{2} GB`".format(row["ram"],
                                                            row["cores"],
                                                            row["disk"]))
        embed.add_field(name="IPv4", value="`{0}`".format(
            row.get("ip") or "not set"), inline=True)
        view = ConfirmDelete(ctx, row)
        view.message = await ctx.send(embed=embed, view=view)

    @commands.command(name="renew")
    @utils.admin_only()
    async def renew(self, ctx, *, query: str = None):
        """Send a renewal direct message to the VPS owner."""
        member = None
        if query:
            cleaned = query.strip()
            if cleaned.lower().startswith("dm"):
                cleaned = cleaned[2:].strip()
            if cleaned:
                try:
                    member = await commands.MemberConverter().convert(ctx, cleaned)
                except commands.MemberNotFound:
                    return await ctx.send(embed=fail(
                        "Member `{0}` not found.".format(cleaned)))
        target = member or ctx.author
        rows = self.bot.db.vps_of(target.id)
        if not rows:
            return await ctx.send(embed=fail(
                "No VPS found for {0}.".format(target.mention)))
        row = rows[0]

        embed = utils.card(
            "{0} Renewal for your VPS".format(EMOJI["mail"]),
            "Your VPS `{0}` expires in **{1} days**.\n\n"
            "**Plan** `{2} MB` RAM \u2022 `{3}` vCore \u2022 `{4} GB` disk\n"
            "**IPv4** `{5}`\n\n"
            "Press the button to renew for **{6} days**.".format(
                row["label"], utils.days_left(row["expires_at"]), row["ram"],
                row["cores"], row["disk"], row.get("ip") or "not set",
                config.RENEW_DAYS))
        view = RenewView(self.bot, row)
        try:
            await target.send(embed=embed, view=view)
        except discord.Forbidden:
            return await ctx.send(embed=warn(
                "{0} closed direct messages. I could not send the renewal.".format(
                    target.mention)))
        await ctx.send(embed=ok("Renewal sent to {0}.".format(target.mention),
                                "Direct message sent"))

    @commands.command(name="reinstall", aliases=["rebuild"])
    @utils.admin_only()
    async def reinstall(self, ctx, member: Optional[discord.Member] = None):
        """Rebuild a VPS with a clean state."""
        rows, error = await self._rows_for(ctx, member)
        if error:
            return await ctx.send(embed=error)
        row = rows[0]
        message = await ctx.send(embed=note(
            "{0} Rebuilding `{1}`...".format(EMOJI["restart"], row["label"])))
        try:
            row = await self.bot.vps.reinstall(row)
        except Exception as exc:
            return await message.edit(embed=fail(str(exc)))
        await message.edit(embed=ok(
            "VPS `{0}` is rebuilt on a clean disk.\nIPv4 `{1}`".format(
                row["label"], row["ip"]), "Reinstalled"))
        await ctx.send(embed=utils.vps_card(row))

    @commands.command(name="suspend", aliases=["lock"])
    @utils.admin_only()
    async def suspend(self, ctx, member: Optional[discord.Member] = None):
        """Stop a VPS and block start until resume."""
        rows, error = await self._rows_for(ctx, member)
        if error:
            return await ctx.send(embed=error)
        try:
            row = await self.bot.vps.suspend(rows[0])
        except Exception as exc:
            return await ctx.send(embed=fail(str(exc)))
        await ctx.send(embed=warn("VPS `{0}` is suspended.".format(row["label"]),
                                  "Suspended"))

    @commands.command(name="resume", aliases=["unlock"])
    @utils.admin_only()
    async def resume(self, ctx, member: Optional[discord.Member] = None):
        """Start a suspended VPS again."""
        rows, error = await self._rows_for(ctx, member)
        if error:
            return await ctx.send(embed=error)
        message = await ctx.send(embed=note(
            "{0} Starting `{1}`...".format(EMOJI["play"], rows[0]["label"])))
        try:
            row = await self.bot.vps.resume(rows[0])
        except Exception as exc:
            return await message.edit(embed=fail(str(exc)))
        await message.edit(embed=ok("VPS `{0}` is running again.".format(
            row["label"]), "Resumed"))

    @commands.command(name="resetpw", aliases=["password", "newpw"])
    @utils.admin_only()
    async def resetpw(self, ctx, member: Optional[discord.Member] = None):
        """Give the root account of a VPS a new random password."""
        rows, error = await self._rows_for(ctx, member)
        if error:
            return await ctx.send(embed=error)
        import secrets

        alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        password = "".join(secrets.choice(alphabet) for _ in range(16))
        row = self.bot.db.update(rows[0]["id"], password=password)
        await ctx.send(embed=ok(
            "New root password set for `{0}`:\n```\n{1}\n```\n"
            "It is used on the machine console. Daily access stays on "
            "`{2}sshx`.".format(row["label"], password, config.PREFIX),
            "Password reset"))
        await ctx.send(embed=utils.vps_card(row))

    @commands.command(name="extend")
    @utils.admin_only()
    async def extend(self, ctx, member: discord.Member, days: int = 30):
        """Add days to a VPS without asking the user."""
        if days < 1 or days > 3650:
            return await ctx.send(embed=fail("Days must be 1 to 3650."))
        rows = self.bot.db.vps_of(member.id)
        if not rows:
            return await ctx.send(embed=fail(
                "No VPS found for {0}.".format(member.mention)))
        row = self.bot.vps.extend(rows[0], days)
        if row["status"] == "expired":
            try:
                row = await self.bot.vps.start(row)
            except Exception:
                pass
        await ctx.send(embed=ok(
            "VPS `{0}` now expires <t:{1}:R>.".format(
                row["label"], int(datetime.datetime.fromisoformat(
                    row["expires_at"]).timestamp())), "Extended"))

    @commands.command(name="info", aliases=["vpsinfo", "details"])
    @utils.admin_only()
    async def info(self, ctx, member: Optional[discord.Member] = None):
        """Show the full details of a VPS."""
        rows, error = await self._rows_for(ctx, member)
        if error:
            return await ctx.send(embed=error)
        embed = utils.vps_card(rows[0])
        embed.add_field(name="Machine ID", value="`{0}`".format(
            rows[0]["container"]), inline=False)
        embed.add_field(name="VPS ID", value="`{0}`".format(rows[0]["id"]),
                        inline=True)
        embed.add_field(name="IPv4", value="`{0}`".format(
            rows[0].get("ip") or "not set"), inline=True)
        embed.add_field(name="Last link", value="`{0}`".format(
            rows[0].get("sshx_url") or "none yet"), inline=False)
        await ctx.send(embed=embed)

    @commands.command(name="refresh", aliases=["sync"])
    @utils.admin_only()
    async def refresh(self, ctx):
        """Read the real machine state of every VPS."""
        rows = self.bot.db.all_vps()
        if not rows:
            return await ctx.send(embed=note("No VPS to sync."))
        message = await ctx.send(embed=note("Syncing `{0}` VPS...".format(
            len(rows))))
        for row in rows:
            try:
                await self.bot.vps.sync_status(row)
            except Exception:
                pass
        counts = self.bot.db.counts()
        await message.edit(embed=ok(
            "`{0}` online \u2022 `{1}` stopped \u2022 `{2}` suspended".format(
                counts["online"], counts["stopped"], counts["suspended"]),
            "Synced"))


async def setup(bot):
    await bot.add_cog(VPS(bot))
