"""Bot-wide event handlers: command audit trail, error reporting, guild changes.

Every failure path ends up here — slash commands, views (buttons/selects),
modals and raw events — so errors always land in logs/bot.log with their
context and the user always gets an answer instead of "interaction failed".

Loggers:
    megling.audit   who ran which command where, and denied attempts
    megling.events  errors and guild join/leave
"""

import logging

import discord
from discord import ApplicationContext, Bot, Interaction
from discord.ext import commands

from megling.checks import MissingFeatureRole

logger = logging.getLogger(__name__)
audit = logging.getLogger("megling.audit")

DENIED = ":interrobang:  **You are not allowed to use this command**"
UNEXPECTED = ":interrobang:  **Unexpected error!** It has been logged."
MAX_OPTION_LENGTH = 80


def where(interaction: Interaction) -> str:
    """'guild Name (id) #channel-id' for log lines."""
    guild = interaction.guild
    place = f"guild {guild.name!r} ({guild.id})" if guild else "DMs"
    return f"{place} channel {interaction.channel_id}"


def describe_options(options: list[dict] | None) -> str:
    """Flatten slash command options (including subcommands) for the audit log."""
    parts = []
    for option in options or []:
        if "options" in option:  # subcommand or subcommand group
            nested = describe_options(option["options"])
            if nested:
                parts.append(nested)
        elif "value" in option:
            value = str(option["value"])
            if len(value) > MAX_OPTION_LENGTH:
                value = value[: MAX_OPTION_LENGTH - 1] + "…"
            parts.append(f"{option['name']}={value!r}")
    return " ".join(parts)


async def notify(interaction: Interaction, message: str) -> None:
    """Send an ephemeral message whatever state the interaction is in."""
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        logger.warning("Could not report an error to user %s", interaction.user.id)


def register_events(bot: Bot) -> None:
    @bot.event
    async def on_application_command(ctx: ApplicationContext):
        invocation = f"/{ctx.command.qualified_name} {describe_options(ctx.selected_options)}"
        audit.info(
            "%s — by %s (%s) in %s",
            invocation.strip(),
            ctx.user,
            ctx.user.id,
            where(ctx.interaction),
        )

    @bot.event
    async def on_application_command_error(ctx: ApplicationContext, error: Exception):
        command = ctx.command.qualified_name if ctx.command else "?"
        if isinstance(error, MissingFeatureRole):
            audit.info("Denied /%s to %s (%s): missing role", command, ctx.user, ctx.user.id)
            await notify(ctx.interaction, error.user_message())
            return
        if isinstance(error, commands.CheckFailure | discord.CheckFailure):
            audit.info("Denied /%s to %s (%s)", command, ctx.user, ctx.user.id)
            await notify(ctx.interaction, DENIED)
            return
        logger.error(
            "Unhandled error in /%s (user %s, %s)",
            command,
            ctx.user.id,
            where(ctx.interaction),
            exc_info=error,
        )
        await notify(ctx.interaction, UNEXPECTED)

    @bot.event
    async def on_view_error(error: Exception, item, interaction: Interaction):
        logger.error(
            "Unhandled error in %s (item %s, user %s, %s)",
            type(interaction.view).__name__,
            getattr(item, "custom_id", None) or type(item).__name__,
            interaction.user.id,
            where(interaction),
            exc_info=error,
        )
        await notify(interaction, UNEXPECTED)

    @bot.event
    async def on_modal_error(error: Exception, interaction: Interaction):
        logger.error(
            "Unhandled error in %s (user %s, %s)",
            type(interaction.modal).__name__,
            interaction.user.id,
            where(interaction),
            exc_info=error,
        )
        await notify(interaction, UNEXPECTED)

    @bot.event
    async def on_error(event_method: str, *args, **kwargs):
        # Called from inside the failing handler's except block.
        logger.exception("Unhandled error in event %s", event_method)

    @bot.event
    async def on_guild_join(guild: discord.Guild):
        logger.info("Joined guild %r (%s), %s members", guild.name, guild.id, guild.member_count)

    @bot.event
    async def on_guild_remove(guild: discord.Guild):
        logger.info("Left guild %r (%s)", guild.name, guild.id)
