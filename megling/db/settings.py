"""Per-guild settings shared by every feature (db/settings.db).

Tables:
    GuildRoles(guildID, feature, roleID)  -- the role a feature delegates to

Features delegate some of their commands to a role chosen by each server's
staff (e.g. who may organize raids, who may edit balances). The feature keys
are the constants below.
"""

import logging
from pathlib import Path

import aiosqlite

from megling.db.base import Database

logger = logging.getLogger(__name__)

RAID_LEADER = "raid_leader"
BANKER = "banker"

# Before settings.db existed each feature kept its role in its own file:
# (file in the same folder, column of its GuildSettings table, feature key).
_LEGACY_SETTINGS = [
    ("raid.db", "leaderRoleID", RAID_LEADER),
    ("balance.db", "bankerRoleID", BANKER),
]


class SettingsDB(Database):
    SCHEMA = """
    CREATE TABLE IF NOT EXISTS GuildRoles (
        guildID INTEGER NOT NULL,
        feature TEXT NOT NULL,
        roleID INTEGER NOT NULL,
        PRIMARY KEY (guildID, feature)
    );
    """

    def __init__(self, db_path: str = "db/settings.db"):
        super().__init__(db_path)

    async def migrate(self, db: aiosqlite.Connection) -> None:
        """Import (then drop) the per-feature GuildSettings tables of old databases."""
        await db.commit()  # ATTACH is not allowed inside a transaction
        folder = Path(self.db_path).parent
        for filename, column, feature in _LEGACY_SETTINGS:
            path = folder / filename
            if not path.exists():
                continue
            await db.execute("ATTACH DATABASE ? AS legacy", (str(path),))
            try:
                cursor = await db.execute(
                    "SELECT 1 FROM legacy.sqlite_master"
                    " WHERE type = 'table' AND name = 'GuildSettings'"
                )
                if await cursor.fetchone():
                    await db.execute(
                        "INSERT OR IGNORE INTO GuildRoles (guildID, feature, roleID)"
                        f" SELECT guildID, ?, {column} FROM legacy.GuildSettings"
                        f" WHERE {column} IS NOT NULL",
                        (feature,),
                    )
                    await db.execute("DROP TABLE legacy.GuildSettings")
                    await db.commit()
                    logger.info("Migrated %s settings from %s", feature, filename)
            finally:
                await db.execute("DETACH DATABASE legacy")

    async def get_role(self, guild_id: int, feature: str) -> int | None:
        """The role a guild delegated `feature` to, or None."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT roleID FROM GuildRoles WHERE guildID = ? AND feature = ?",
                (guild_id, feature),
            )
            row = await cursor.fetchone()
            return row[0] if row else None

    async def set_role(self, guild_id: int, feature: str, role_id: int | None) -> None:
        """Delegate `feature` to a role, or clear the delegation with None."""
        async with self._connect() as db:
            if role_id is None:
                await db.execute(
                    "DELETE FROM GuildRoles WHERE guildID = ? AND feature = ?",
                    (guild_id, feature),
                )
            else:
                await db.execute(
                    "INSERT OR REPLACE INTO GuildRoles (guildID, feature, roleID) VALUES (?, ?, ?)",
                    (guild_id, feature, role_id),
                )
            await db.commit()
        logger.info("Guild %s: %s role set to %s", guild_id, feature, role_id)
