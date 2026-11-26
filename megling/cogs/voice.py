"""Voice creator: join the lobby channel, get your own temporary voice channel.

The member who triggers the creation owns the channel and receives Discord's
native `Manage Channel` / `Manage Permissions` on it, so renaming, locking,
hiding or limiting the channel is done through Discord's own UI — no bot
commands needed. The bot only handles creation, deletion and ownership:

    /vc setup [name]  (Manage Server) create or replace the guild's lobby
    /vc claim         take ownership of your current channel if the owner left
    /vc clean         (Manage Server) run the stale data cleanup immediately

Empty temp channels are deleted as soon as their last member leaves. The
database follows Discord: a deleted lobby or temp channel is forgotten right
away, and so is a server the bot leaves. A cleanup at startup and then daily
catches anything missed while the bot was offline.
"""

import logging

import discord
from discord import (
    ApplicationContext,
    Bot,
    InteractionContextType,
    Member,
    Option,
    PermissionOverwrite,
    SlashCommandGroup,
    VoiceChannel,
    VoiceState,
)
from discord.ext import commands, tasks

from megling.db.voice import VoiceDB
from megling.utils import emojize

logger = logging.getLogger(__name__)

# What the owner can do on their own channel: everything channel-local
# (rename, user limit, lock/hide via permissions, kick by moving members).
OWNER_OVERWRITE = PermissionOverwrite(
    view_channel=True,  # owner keeps access even after hiding/locking @everyone
    connect=True,
    manage_channels=True,
    manage_permissions=True,
    move_members=True,
)


class Voice(commands.Cog):
    """Temporary voice channels created on demand ("join to create")."""

    def __init__(self, bot: Bot):
        self.bot = bot
        self.db = VoiceDB()
        self.daily_cleanup.start()

    def cog_unload(self):
        self.daily_cleanup.cancel()

    # -- Channel lifecycle -----------------------------------------------------

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: Member, before: VoiceState, after: VoiceState):
        if before.channel == after.channel:
            return  # mute/deafen/stream change, not a move

        if after.channel is not None:
            lobby_id = await self.db.get_lobby(member.guild.id)
            if after.channel.id == lobby_id:
                await self._spawn_temp_channel(member, after.channel)

        if before.channel is not None:
            await self._delete_if_empty(before.channel)

    async def _spawn_temp_channel(self, member: Member, lobby: VoiceChannel):
        """Create a temp channel owned by `member` and move them into it."""
        try:
            channel = await member.guild.create_voice_channel(
                name=f"{member.display_name}'s channel",
                category=lobby.category,
                overwrites={member: OWNER_OVERWRITE},
                reason=f"Voice creator: channel for {member.display_name}",
            )
        except discord.HTTPException:
            logger.exception("Failed to create temp channel for user %s", member.id)
            return

        await self.db.add_temp_channel(channel.id, member.guild.id, member.id)
        try:
            await member.move_to(channel)
        except discord.HTTPException:
            # Member already left the lobby: drop the channel we just created.
            logger.warning("Could not move user %s to their temp channel", member.id)
            await self._delete_if_empty(channel)

    async def _delete_if_empty(self, channel: VoiceChannel):
        """Delete a temp channel once nobody is left in it."""
        if channel.members or await self.db.get_owner(channel.id) is None:
            return
        try:
            await channel.delete(reason="Voice creator: channel is empty")
        except discord.NotFound:
            pass  # already gone, just forget it
        except discord.HTTPException:
            logger.exception("Failed to delete temp channel %s", channel.id)
        await self.db.remove_temp_channel(channel.id)

    # -- Keep the database in sync with Discord -----------------------------------

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        if await self.db.get_lobby(channel.guild.id) == channel.id:
            await self.db.remove_lobby(channel.guild.id)
        elif await self.db.get_owner(channel.id) is not None:
            await self.db.remove_temp_channel(channel.id)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        await self.db.forget_guild(guild.id)

    # -- Stale data cleanup (bot restarts, missed events) ------------------------

    @tasks.loop(hours=24)
    async def daily_cleanup(self):
        try:  # task loops stop for good on an unhandled exception
            await self.cleanup_stale_data()
        except Exception:
            logger.exception("Daily voice cleanup failed")

    @daily_cleanup.before_loop
    async def prepare(self):
        await self.db.init()
        await self.bot.wait_until_ready()

    @daily_cleanup.error
    async def daily_cleanup_error(self, error: BaseException):
        logger.error("Voice cleanup task stopped", exc_info=error)

    def _resolve(self, guild_id: int, channel_id: int):
        """(known, channel): `known` is False while the guild is unavailable
        (Discord outage) — then nothing can be concluded and nothing is removed.
        A guild the bot is no longer in counts as known, with no channels."""
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return True, None
        if guild.unavailable:
            return False, None
        return True, guild.get_channel(channel_id)

    async def cleanup_stale_data(self) -> tuple[int, int]:
        """Forget lobbies that were deleted and drop temp channels that no
        longer exist or sit empty. Returns (lobbies, temp channels) removed."""
        lobbies = 0
        for row in await self.db.all_lobbies():
            known, channel = self._resolve(row["guildID"], row["channelID"])
            if known and channel is None:
                await self.db.remove_lobby(row["guildID"])
                lobbies += 1

        channels = 0
        for row in await self.db.all_temp_channels():
            channel_id = row["channelID"]
            known, channel = self._resolve(row["guildID"], channel_id)
            if not known or (channel is not None and channel.members):
                continue  # unavailable guild, or still in use
            if channel is not None:
                try:
                    await channel.delete(reason="Voice creator: stale channel")
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    logger.exception("Failed to delete stale channel %s", channel_id)
                    continue  # retry on next pass
            await self.db.remove_temp_channel(channel_id)
            channels += 1

        if lobbies or channels:
            logger.info("Voice cleanup: %d stale lobby(ies), %d temp channel(s)", lobbies, channels)
        return lobbies, channels

    # -- Commands ----------------------------------------------------------------

    vc = SlashCommandGroup(
        "vc",
        description="Voice creator",
        contexts={InteractionContextType.guild},
    )

    @vc.command(name="setup", description="Create (or replace) the voice creator lobby")
    @commands.has_guild_permissions(manage_guild=True)
    async def setup(
        self,
        ctx: ApplicationContext,
        name: Option(
            str,
            "Name of the lobby channel",
            max_length=100,
            default=emojize(":heavy_plus_sign: Create a channel"),
        ),
    ):
        lobby = await ctx.guild.create_voice_channel(name, reason="Voice creator lobby")

        # A guild has a single lobby: drop the previous one if it still exists.
        old_lobby_id = await self.db.get_lobby(ctx.guild.id)
        if old_lobby_id:
            old_lobby = ctx.guild.get_channel(old_lobby_id)
            if isinstance(old_lobby, VoiceChannel):
                await old_lobby.delete(reason="Voice creator: lobby replaced")

        await self.db.set_lobby(ctx.guild.id, lobby.id)
        await ctx.respond(
            f":gear:  **Lobby {lobby.mention} created — join it to get your own channel!**",
            ephemeral=True,
        )

    @vc.command(name="claim", description="Take ownership of your channel if the owner left")
    async def claim(self, ctx: ApplicationContext):
        channel = ctx.user.voice.channel if ctx.user.voice else None
        if channel is None:
            await ctx.respond(
                ":interrobang:  **You are not connected to a voice channel**", ephemeral=True
            )
            return

        owner_id = await self.db.get_owner(channel.id)
        if owner_id is None:
            await ctx.respond(
                ":interrobang:  **This channel is not managed by the voice creator**",
                ephemeral=True,
            )
            return
        if owner_id == ctx.user.id:
            await ctx.respond(":crown:  **You already own this channel**", ephemeral=True)
            return
        if any(member.id == owner_id for member in channel.members):
            await ctx.respond(":interrobang:  **The owner is still here**", ephemeral=True)
            return

        # Transfer both the database record and the Discord permissions.
        await self.db.set_owner(channel.id, ctx.user.id)
        # Raw call: works even when the old owner left the guild or isn't cached.
        await self.bot.http.delete_channel_permissions(
            channel.id, owner_id, reason="Voice creator: channel claimed"
        )
        await channel.set_permissions(ctx.user, overwrite=OWNER_OVERWRITE)
        await ctx.respond(":crown:  **You now own this channel**")

    @vc.command(name="clean", description="Clean up deleted lobbies and stale temp channels now")
    @commands.has_guild_permissions(manage_guild=True)
    async def clean(self, ctx: ApplicationContext):
        await ctx.defer(ephemeral=True)
        lobbies, channels = await self.cleanup_stale_data()
        await ctx.followup.send(
            f":wastebasket:  **Removed {channels} stale channel(s)"
            f" and {lobbies} deleted lobby(ies)**",
            ephemeral=True,
        )


def setup(bot: Bot):
    bot.add_cog(Voice(bot))
