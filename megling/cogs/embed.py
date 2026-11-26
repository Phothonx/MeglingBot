"""Embed poster: publish designed embeds without touching the bot's code.

    /embed text: | file:   post the embed(s) described by a JSON — design them on
                           https://discohook.org or https://embed.dan.onl, then
                           paste the JSON or attach it as a .json file

Requires Manage Server; the bot posts in the channel the command is used in.
"""

import json
import logging

import discord
from discord import (
    ApplicationContext,
    Attachment,
    Bot,
    Embed,
    InteractionContextType,
    Option,
    Permissions,
    slash_command,
)
from discord.ext import commands

logger = logging.getLogger(__name__)

MAX_FILE_SIZE = 100_000


def extract_embeds(data: dict | list) -> list[Embed]:
    """Accept a single embed object, a list, or a discohook-style {"embeds": [...]}."""
    if isinstance(data, dict) and "embeds" in data:
        data = data["embeds"]
    if isinstance(data, dict):
        data = [data]
    return [Embed.from_dict(item) for item in data[:10]]  # Discord caps at 10 embeds


class EmbedCog(commands.Cog):
    def __init__(self, bot: Bot):
        self.bot = bot

    @slash_command(
        name="embed",
        description="Post embed(s) from JSON (discohook, embed.dan.onl)",
        default_member_permissions=Permissions(manage_guild=True),
        contexts={InteractionContextType.guild},
    )
    @commands.has_guild_permissions(manage_guild=True)
    async def embed(
        self,
        ctx: ApplicationContext,
        text: Option(str, "The JSON, pasted", required=False, default=None),
        file: Option(Attachment, "Or a .json file", required=False, default=None),
    ):
        if not text and not file:
            await ctx.respond(":x:  **Give me JSON text or a .json file**", ephemeral=True)
            return
        raw = text
        if file:
            if file.size > MAX_FILE_SIZE:
                await ctx.respond(":x:  **File too large**", ephemeral=True)
                return
            raw = (await file.read()).decode("utf-8", errors="replace")

        # Post as a standalone message (no "used /embed" header), then drop
        # the interaction response entirely.
        await ctx.defer(ephemeral=True)
        try:
            embeds = extract_embeds(json.loads(raw))
            if not embeds:
                raise ValueError("no embeds found")
            await ctx.channel.send(embeds=embeds)
        except (ValueError, KeyError, TypeError) as error:
            await ctx.respond(f":x:  **Invalid embed JSON:** {error}", ephemeral=True)
            return
        except discord.HTTPException as error:
            await ctx.respond(f":x:  **Discord rejected the embed:** {error.text}", ephemeral=True)
            return
        await ctx.delete()


def setup(bot: Bot):
    bot.add_cog(EmbedCog(bot))
