"""Persistence for the voice creator feature (db/voice.db).

Table names predate this module and are kept for compatibility with
existing databases:
    GuildChannels(guildID PK, channelID)          -- the lobby channel of each guild
    VoiceChannels(channelID PK, guildID, ownerID) -- currently active temp channels
"""

import logging

import aiosqlite

from megling.db.base import Database

logger = logging.getLogger(__name__)


class VoiceDB(Database):
    SCHEMA = """
    CREATE TABLE IF NOT EXISTS GuildChannels (
        guildID INTEGER PRIMARY KEY,
        channelID INTEGER
    );
    CREATE TABLE IF NOT EXISTS VoiceChannels (
        channelID INTEGER PRIMARY KEY,
        guildID INTEGER,
        ownerID INTEGER
    );
    """

    def __init__(self, db_path: str = "db/voice.db"):
        super().__init__(db_path)

    # -- Lobby (the join-to-create channel, one per guild) --------------------

    async def get_lobby(self, guild_id: int) -> int | None:
        """Return the lobby channel id of a guild, or None if not set up."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT channelID FROM GuildChannels WHERE guildID = ?", (guild_id,)
            )
            row = await cursor.fetchone()
            return row[0] if row else None

    async def set_lobby(self, guild_id: int, channel_id: int) -> None:
        """Register (or replace) the lobby channel of a guild."""
        async with self._connect() as db:
            await db.execute(
                "INSERT OR REPLACE INTO GuildChannels (guildID, channelID) VALUES (?, ?)",
                (guild_id, channel_id),
            )
            await db.commit()
        logger.info("Lobby of guild %s set to channel %s", guild_id, channel_id)

    async def remove_lobby(self, guild_id: int) -> None:
        async with self._connect() as db:
            await db.execute("DELETE FROM GuildChannels WHERE guildID = ?", (guild_id,))
            await db.commit()
        logger.info("Lobby of guild %s removed", guild_id)

    async def all_lobbies(self) -> list[aiosqlite.Row]:
        """Every registered lobby as (guildID, channelID) rows (used by cleanup)."""
        async with self._connect() as db:
            cursor = await db.execute("SELECT guildID, channelID FROM GuildChannels")
            return list(await cursor.fetchall())

    async def forget_guild(self, guild_id: int) -> None:
        """Drop everything about a guild (the bot left it)."""
        async with self._connect() as db:
            await db.execute("DELETE FROM GuildChannels WHERE guildID = ?", (guild_id,))
            await db.execute("DELETE FROM VoiceChannels WHERE guildID = ?", (guild_id,))
            await db.commit()
        logger.info("Voice creator data of guild %s removed", guild_id)

    # -- Temporary channels ----------------------------------------------------

    async def add_temp_channel(self, channel_id: int, guild_id: int, owner_id: int) -> None:
        async with self._connect() as db:
            await db.execute(
                "INSERT OR REPLACE INTO VoiceChannels (channelID, guildID, ownerID)"
                " VALUES (?, ?, ?)",
                (channel_id, guild_id, owner_id),
            )
            await db.commit()
        logger.info(
            "Temp channel %s created for user %s in guild %s", channel_id, owner_id, guild_id
        )

    async def remove_temp_channel(self, channel_id: int) -> None:
        async with self._connect() as db:
            await db.execute("DELETE FROM VoiceChannels WHERE channelID = ?", (channel_id,))
            await db.commit()

    async def get_owner(self, channel_id: int) -> int | None:
        """Return the owner of a temp channel, or None if the channel is not tracked."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT ownerID FROM VoiceChannels WHERE channelID = ?", (channel_id,)
            )
            row = await cursor.fetchone()
            return row[0] if row else None

    async def set_owner(self, channel_id: int, owner_id: int) -> None:
        async with self._connect() as db:
            await db.execute(
                "UPDATE VoiceChannels SET ownerID = ? WHERE channelID = ?",
                (owner_id, channel_id),
            )
            await db.commit()
        logger.info("Temp channel %s claimed by user %s", channel_id, owner_id)

    async def all_temp_channels(self) -> list[aiosqlite.Row]:
        """Every tracked temp channel as (channelID, guildID) rows (used by cleanup)."""
        async with self._connect() as db:
            cursor = await db.execute("SELECT channelID, guildID FROM VoiceChannels")
            return list(await cursor.fetchall())
