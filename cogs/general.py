"""Utility commands: help (with a dropdown menu), ping and uptime."""

from __future__ import annotations

import discord
from discord.ext import commands

from core.emoji import icon
from core.ui import COLOR_BRAND, RULE, accent, info_embed, progress_bar
from core.utils import human_delta

# ---------------------------------------------------------------------------
# Help pages.  One embed per dropdown choice, so the help stays short and the
# member only reads the part they picked.
# ---------------------------------------------------------------------------
HELP_PAGES: dict[str, tuple[str, str, str]] = {
    "overview": ("Overview", "spark", "what this bot does and where to start"),
    "machines": ("Your machines", "laptop", "deploy, resize, reboot, delete"),
    "terminals": ("Terminals", "satellite", "sshx start, stop and restart"),
    "staff": ("Staff", "crown", "deploy and manage machines for other members"),
    "protection": ("Protection", "shield", "the exit detector and auto-recover"),
}
PAGE_ORDER = ("overview", "machines", "terminals", "staff", "protection")


def _field(name: str, lines: list[str], *, inline: bool = False) -> tuple[str, str, bool]:
    return (name, "\n".join(lines), inline)


def help_embed(page: str, *, prefix: str, settings) -> discord.Embed:
    """Build the embed for one help page."""
    page = page if page in HELP_PAGES else "overview"
    label, page_icon, _ = HELP_PAGES[page]
    embed = discord.Embed(
        title=f"{icon(page_icon)} {settings.bot_name} · {label}",
        description=(
            f"{icon('gem')} Premium KVM machines, controlled from Discord.\n"
            f"{RULE}\n"
            f"Prefix `{prefix}` · `<>` required · `[]` optional · "
            f"default **{settings.spec_line}**\n"
            f"-# use the menu below to change page"
        ),
        color=accent(),
    )

    if page == "overview":
        embed.add_field(
            name=f"{icon('rocket')} Start here",
            value="\n".join(
                [
                    f"`{prefix}create @user` - staff deploy a machine for a member",
                    f"`{prefix}vps` - every machine you own",
                    f"`{prefix}manage` - the button panel for your machine",
                    f"`{prefix}sshx start` - open a browser terminal",
                    f"`{prefix}help` - this menu, any time",
                ]
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{icon('star')} What you get",
            value="\n".join(
                [
                    f"{icon('star')} **{settings.spec_line}** by default",
                    f"{icon('package')} Debian 13 · Debian 12 · Ubuntu 22.04 · Ubuntu 24.04",
                    f"{icon('satellite')} unlimited sshx terminals, one per click",
                    f"{icon('shield')} exit detector brings a machine back by itself",
                    f"{icon('lock')} one way in only: no SSH, no web panel",
                ]
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{icon('pushpin')} Panel buttons",
            value="**SSHX START** · **SSHX STOP** · **SSHX RESTART** · **STATS** · **REFRESH**",
            inline=False,
        )

    elif page == "machines":
        embed.add_field(
            name=f"{icon('laptop')} Your machines",
            value="\n".join(
                [
                    f"`{prefix}vps` - every machine you own (no limit)",
                    f"`{prefix}manage [@user|name]` - control panel with buttons",
                    f"`{prefix}myvps` - pick a machine from a menu and open its panel",
                    f"`{prefix}info [@user|name]` - full details of one machine",
                    f"`{prefix}usage [@user|name]` - live CPU, RAM and disk",
                    f"`{prefix}spec [ram] [core] [disk]` - resize it, disk kept",
                    f"`{prefix}start [@user|name]` - boot a stopped machine",
                    f"`{prefix}restart [@user|name]` - reboot it",
                    f"`{prefix}repair [@user|name]` - bring it back and reinstall sshx",
                ]
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{icon('gear')} Staff only",
            value="\n".join(
                [
                    f"`{prefix}create @user [ram] [cpu] [disk]` - deploy, pick OS + node",
                    f"`{prefix}spec @user [ram] [cpu] [disk]` - resize someone's machine",
                    f"`{prefix}reinstall @user` - wipe and rebuild",
                    f"`{prefix}delete vps @user|name|all` - delete machines",
                ]
            ),
            inline=False,
        )

    elif page == "terminals":
        embed.add_field(
            name=f"{icon('satellite')} sshx terminals",
            value="\n".join(
                [
                    f"`{prefix}sshx start [name]` - open a NEW terminal (unlimited)",
                    f"`{prefix}sshx stop [name]` - close every terminal",
                    f"`{prefix}sshx restart [name]` - close them and open a fresh one",
                    f"`{prefix}sessions [@user|name]` - every terminal that is open",
                    f"`{prefix}endsession <id>` - close one terminal",
                ]
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{icon('lock')} Private by default",
            value=(
                "Every terminal link is sent to you by **direct message**, never in the\n"
                "channel. Anyone with the link can type in the machine, so keep it private.\n"
                f"-# no SSH port and no web panel exist - sshx is the only way in"
            ),
            inline=False,
        )

    elif page == "staff":
        embed.add_field(
            name=f"{icon('crown')} Fleet",
            value="\n".join(
                [
                    f"`{prefix}create @user [ram] [cpu] [disk]` - deploy (pick OS + node)",
                    f"`{prefix}delete vps @user|name|all` - delete machines",
                    f"`{prefix}vpslist` - the whole fleet",
                    f"`{prefix}nodes` - nodes and their Docker version",
                    f"`{prefix}logs [all]` - one machine's output, or the main log + fleet",
                    f"`{prefix}doctor` - self-check before blaming the code",
                    f"`{prefix}staff help` - the full staff page",
                ]
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{icon('tools')} Defaults",
            value="\n".join(
                [
                    f"`{prefix}default hostname <name>` - hostname for every new machine",
                    f"`{prefix}default` - show the current defaults",
                ]
            ),
            inline=False,
        )

    else:  # protection
        embed.add_field(
            name=f"{icon('shield')} Exit detector",
            value=(
                "If the machine powers off or crashes from inside, the bot sees it and\n"
                "starts it again **on the same disk**, so your files are kept.\n"
                f"-# switch it off with `AUTO_RECOVER=false` in `.env`"
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{icon('satellite')} Access",
            value=(
                "sshx browser terminals only. There is no SSH port, no VNC and no web\n"
                "panel to leak or to guess.\n"
                f"-# machine ports stay on `127.0.0.1`, inside the host"
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{icon('battery')} Specs are real",
            value=(
                "Each machine boots its own kernel with QEMU/KVM, so `free -h` and\n"
                "`df -h` inside it show **its** RAM and disk, never the host's."
            ),
            inline=False,
        )

    embed.set_author(name=settings.bot_name)
    embed.set_footer(
        text=f"{settings.bot_name} · {settings.footer_text}" if settings.footer_text else settings.bot_name
    )
    return embed


class HelpView(discord.ui.View):
    """The help menu: a dropdown with one page per topic, plus a close button."""

    def __init__(self, *, prefix: str, settings, author_id: int, timeout: float = 240) -> None:
        super().__init__(timeout=timeout)
        self.prefix = prefix
        self.settings = settings
        self.author_id = author_id
        options = [
            discord.SelectOption(
                label=HELP_PAGES[key][0],
                value=key,
                description=HELP_PAGES[key][2],
                emoji=icon(HELP_PAGES[key][1]),
                default=(key == "overview"),
            )
            for key in PAGE_ORDER
        ]
        select = discord.ui.Select(placeholder="Choose a help page…", options=options, row=0)
        select.callback = self._pick
        self.add_item(select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "This menu is not yours - run the help command yourself.", ephemeral=True
            )
            return False
        return True

    async def _pick(self, interaction: discord.Interaction) -> None:
        page = interaction.data["values"][0]  # type: ignore[index]
        for option in self.children[0].options:  # type: ignore[attr-defined]
            option.default = option.value == page
        await interaction.response.edit_message(
            embed=help_embed(page, prefix=self.prefix, settings=self.settings), view=self
        )

    @discord.ui.button(label="Close", emoji=icon("stop"), style=discord.ButtonStyle.secondary, row=1)
    async def close_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(view=None)
        self.stop()


class General(commands.Cog):
    """Small informational commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.command(name="ping", aliases=["latency"])
    async def ping(self, ctx: commands.Context) -> None:
        latency = round(self.bot.latency * 1000)
        await ctx.reply(
            embed=info_embed("Pong", f"Gateway latency: **{latency} ms**"), mention_author=False
        )

    @commands.command(name="uptime", aliases=["up"])
    async def uptime(self, ctx: commands.Context) -> None:
        embed = info_embed(
            f"{icon('clock')} Uptime",
            f"How long {self.bot.settings.bot_name} has been running.\n{RULE}",
        )
        embed.add_field(
            name="Bot", value=human_delta(discord.utils.utcnow() - self.bot.started_at), inline=True
        )
        embed.add_field(name="Docker", value=f"`{self.bot.engine_version}`", inline=True)
        embed.add_field(name="Prefix", value=f"`{self.bot.settings.prefix}`", inline=True)

        vps_list = self.bot.store.all()
        if vps_list:
            counts = self.bot.store.counts()
            embed.add_field(
                name="Fleet",
                value=(
                    f"{counts.get('running', 0)} running / {counts.get('off', 0)} off / "
                    f"{len(vps_list)} deployed\n"
                    f"`{progress_bar(counts.get('running', 0), len(vps_list))}`"
                ),
                inline=False,
            )
        await ctx.reply(embed=embed, mention_author=False)

    @commands.command(name="help", aliases=["commands", "h"])
    async def help_command(self, ctx: commands.Context) -> None:
        settings = self.bot.settings
        view = HelpView(prefix=ctx.prefix, settings=settings, author_id=ctx.author.id)
        await ctx.reply(
            embed=help_embed("overview", prefix=ctx.prefix, settings=settings),
            view=view,
            mention_author=False,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(General(bot))
