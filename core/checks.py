"""Reusable command checks."""

from __future__ import annotations

from discord.ext import commands


def is_staff():
    """Bot owner or anyone added with the admin command."""

    async def predicate(ctx: commands.Context) -> bool:
        if ctx.bot.is_staff(ctx.author):
            return True
        raise commands.CheckFailure("You need to be a bot admin to use this command.")

    return commands.check(predicate)
