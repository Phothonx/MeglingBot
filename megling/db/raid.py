"""Persistence for the raid feature (db/raid.db).

Templates belong to a user and work on every server. Launching a raid
*snapshots* the template (texts and roles) into the raid, so editing or
deleting a template never changes a live raid. A raid then moves through
its status: open (signups) -> pending (start time reached, signups closed)
-> started (frozen; that's the history). Cancelled raids are deleted.

Tables (foreign keys enforced, deletes cascade):
    Templates(templateID, ownerID, name, description, url, image)
        name is unique per owner, case-insensitively
    TemplateRoles(templateID, position, name, icon, slots)
    Raids(raidID, guildID, channelID, messageID, pingMessageID, leaderID,
          templateID, title, description, url, image, startsAt, status,
          createdAt, startedAt)
    RaidRoles(roleID, raidID, position, name, icon, slots)
    Signups(raidID, userID, status, roleID, rank, signedAt)
        status: "role" (roleID set), "unassigned" (quick signup) or "absent"

Times are Unix timestamps (seconds, UTC): unambiguous whatever the host's
timezone, and shown to users as Discord timestamps in their own timezone.
Order is explicit (`position`, `rank`), never the storage order.
"""

import logging
import time
from datetime import datetime
from pathlib import Path

import aiosqlite

from megling.db.base import Database

logger = logging.getLogger(__name__)

# Signups.status values
IN_ROLE = "role"
UNASSIGNED = "unassigned"  # coming, role to be decided by the leader (quick signup)
ABSENT = "absent"  # explicitly not coming

# Raids.status values
OPEN = "open"
PENDING = "pending"
STARTED = "started"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS Templates (
    templateID INTEGER PRIMARY KEY,
    ownerID INTEGER NOT NULL,
    name TEXT NOT NULL COLLATE NOCASE,
    description TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    image TEXT NOT NULL DEFAULT '',
    UNIQUE (ownerID, name)
);
CREATE TABLE IF NOT EXISTS TemplateRoles (
    templateID INTEGER NOT NULL REFERENCES Templates ON DELETE CASCADE,
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    icon TEXT NOT NULL,
    slots INTEGER NOT NULL CHECK (slots >= 1),
    PRIMARY KEY (templateID, position)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS Raids (
    raidID INTEGER PRIMARY KEY,
    guildID INTEGER NOT NULL,
    channelID INTEGER NOT NULL,
    messageID INTEGER UNIQUE,
    pingMessageID INTEGER,
    leaderID INTEGER NOT NULL,
    templateID INTEGER REFERENCES Templates ON DELETE SET NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    image TEXT NOT NULL DEFAULT '',
    startsAt INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'pending', 'started')),
    createdAt INTEGER NOT NULL DEFAULT (unixepoch()),
    startedAt INTEGER
);
CREATE INDEX IF NOT EXISTS RaidsByStatus ON Raids (status, startsAt);
CREATE INDEX IF NOT EXISTS RaidsByGuild ON Raids (guildID, status, startsAt);
CREATE TABLE IF NOT EXISTS RaidRoles (
    roleID INTEGER PRIMARY KEY,
    raidID INTEGER NOT NULL REFERENCES Raids ON DELETE CASCADE,
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    icon TEXT NOT NULL,
    slots INTEGER NOT NULL CHECK (slots >= 1),
    UNIQUE (raidID, position),
    UNIQUE (raidID, roleID)
);
CREATE TABLE IF NOT EXISTS Signups (
    raidID INTEGER NOT NULL REFERENCES Raids ON DELETE CASCADE,
    userID INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('role', 'unassigned', 'absent')),
    roleID INTEGER,
    rank INTEGER NOT NULL,
    signedAt INTEGER NOT NULL DEFAULT (unixepoch()),
    PRIMARY KEY (raidID, userID),
    UNIQUE (raidID, rank),
    -- the role must belong to the same raid
    FOREIGN KEY (raidID, roleID) REFERENCES RaidRoles (raidID, roleID) ON DELETE CASCADE,
    CHECK ((status = 'role') = (roleID IS NOT NULL))
) WITHOUT ROWID;
"""

# Tables of the first schema (name-keyed, local-time strings, RaidLog blobs).
_LEGACY_TABLES = ["RaidTemplates", "TemplateRoles", "Raids", "RaidRoles", "Signups", "RaidLog"]


class RaidDB(Database):
    SCHEMA = _SCHEMA

    def __init__(self, db_path: str = "db/raid.db"):
        super().__init__(db_path)
        self._legacy_templates: list[tuple] = []

    # -- Upgrade from the first schema -------------------------------------------------

    async def prepare(self, db: aiosqlite.Connection) -> None:
        """Back up and drop the first schema, keeping only its templates."""
        cursor = await db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'RaidTemplates'"
        )
        if await cursor.fetchone() is None:
            return
        backup = Path(f"{self.db_path}.{datetime.now():%Y%m%d-%H%M%S}.bak")
        await db.commit()
        await db.execute("VACUUM INTO ?", (str(backup),))
        logger.warning("Upgrading %s to the new raid schema (backup: %s)", self.db_path, backup)

        cursor = await db.execute(
            "SELECT templateName, ownerID, description, url, image FROM RaidTemplates"
        )
        for template in await cursor.fetchall():
            roles = await db.execute(
                "SELECT roleName, roleIcon, maxSlots FROM TemplateRoles"
                " WHERE templateName = ? AND ownerID = ? ORDER BY rowid",
                (template[0], template[1]),
            )
            self._legacy_templates.append((tuple(template), list(await roles.fetchall())))
        cursor = await db.execute("SELECT COUNT(*) FROM Raids")
        live = (await cursor.fetchone())[0]
        if live:
            logger.warning("Dropping %d live raid(s) of the old schema", live)
        for table in _LEGACY_TABLES:
            await db.execute(f"DROP TABLE IF EXISTS {table}")
        await db.commit()

    async def migrate(self, db: aiosqlite.Connection) -> None:
        for (name, owner, description, url, image), roles in self._legacy_templates:
            cursor = await db.execute(
                "INSERT OR IGNORE INTO Templates (ownerID, name, description, url, image)"
                " VALUES (?, ?, ?, ?, ?)",
                (owner, name, description or "", url or "", image or ""),
            )
            if not cursor.rowcount:
                logger.warning("Template %r of user %s skipped (duplicate name)", name, owner)
                continue
            await db.executemany(
                "INSERT INTO TemplateRoles (templateID, position, name, icon, slots)"
                " VALUES (?, ?, ?, ?, ?)",
                [(cursor.lastrowid, pos, *role) for pos, role in enumerate(roles)],
            )
            logger.info("Template %r of user %s imported (%d roles)", name, owner, len(roles))
        self._legacy_templates.clear()

    # -- Templates ---------------------------------------------------------------------

    async def list_templates(self, owner_id: int) -> list[aiosqlite.Row]:
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM Templates WHERE ownerID = ? ORDER BY name", (owner_id,)
            )
            return list(await cursor.fetchall())

    async def get_template(self, owner_id: int, template_id: int) -> aiosqlite.Row | None:
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM Templates WHERE ownerID = ? AND templateID = ?",
                (owner_id, template_id),
            )
            return await cursor.fetchone()

    async def find_template(self, owner_id: int, name: str) -> aiosqlite.Row | None:
        """By name, case-insensitively (slash command autocomplete)."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM Templates WHERE ownerID = ? AND name = ?", (owner_id, name)
            )
            return await cursor.fetchone()

    async def get_template_roles(self, template_id: int) -> list[aiosqlite.Row]:
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT position, name, icon, slots FROM TemplateRoles"
                " WHERE templateID = ? ORDER BY position",
                (template_id,),
            )
            return list(await cursor.fetchall())

    async def save_template(
        self,
        owner_id: int,
        name: str,
        description: str,
        url: str,
        image: str,
        roles: list[tuple[str, str, int]],
        template_id: int | None = None,
    ) -> int | None:
        """Create a template, or replace template `template_id` (renaming it if
        `name` changed), with its (name, icon, slots) roles in order.

        Returns the template id, or None when `name` is taken by another of the
        owner's templates (or `template_id` isn't one of theirs).
        """
        try:
            async with self._transaction() as db:
                if template_id is None:
                    cursor = await db.execute(
                        "INSERT INTO Templates (ownerID, name, description, url, image)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (owner_id, name, description, url, image),
                    )
                    template_id = cursor.lastrowid
                else:
                    cursor = await db.execute(
                        "UPDATE Templates SET name = ?, description = ?, url = ?, image = ?"
                        " WHERE templateID = ? AND ownerID = ?",
                        (name, description, url, image, template_id, owner_id),
                    )
                    if not cursor.rowcount:
                        return None
                    await db.execute(
                        "DELETE FROM TemplateRoles WHERE templateID = ?", (template_id,)
                    )
                await db.executemany(
                    "INSERT INTO TemplateRoles (templateID, position, name, icon, slots)"
                    " VALUES (?, ?, ?, ?, ?)",
                    [(template_id, pos, *role) for pos, role in enumerate(roles)],
                )
        except aiosqlite.IntegrityError as error:
            if "UNIQUE" not in str(error):  # only a name clash is an expected outcome
                raise
            return None
        logger.info(
            "Template %s %r saved by user %s (%d roles)", template_id, name, owner_id, len(roles)
        )
        return template_id

    async def delete_template(self, owner_id: int, template_id: int) -> bool:
        async with self._connect() as db:
            cursor = await db.execute(
                "DELETE FROM Templates WHERE ownerID = ? AND templateID = ?",
                (owner_id, template_id),
            )
            await db.commit()
        if cursor.rowcount:
            logger.info("Template %s removed by user %s", template_id, owner_id)
        return cursor.rowcount > 0

    # -- Live raids --------------------------------------------------------------------

    async def create_raid(
        self,
        guild_id: int,
        channel_id: int,
        leader_id: int,
        title: str,
        starts_at: int,
        template_id: int,
    ) -> int:
        """Snapshot a template into a new open raid. Returns the raid id.

        The signup message is posted afterwards (it renders from this row);
        attach it with set_message().
        """
        async with self._transaction() as db:
            cursor = await db.execute(
                "INSERT INTO Raids (guildID, channelID, leaderID, templateID, title,"
                " description, url, image, startsAt)"
                " SELECT ?, ?, ?, templateID, ?, description, url, image, ?"
                " FROM Templates WHERE templateID = ?",
                (guild_id, channel_id, leader_id, title, starts_at, template_id),
            )
            if not cursor.rowcount:
                raise LookupError(f"Template {template_id} does not exist")
            raid_id = cursor.lastrowid
            await db.execute(
                "INSERT INTO RaidRoles (raidID, position, name, icon, slots)"
                " SELECT ?, position, name, icon, slots FROM TemplateRoles"
                " WHERE templateID = ? ORDER BY position",
                (raid_id, template_id),
            )
        logger.info(
            "Raid %s (%r) launched by user %s in guild %s", raid_id, title, leader_id, guild_id
        )
        return raid_id

    async def set_message(self, raid_id: int, message_id: int) -> None:
        """Attach the posted signup message to its raid."""
        await self._update(raid_id, messageID=message_id)

    async def get_raid(self, raid_id: int) -> aiosqlite.Row | None:
        async with self._connect() as db:
            cursor = await db.execute("SELECT * FROM Raids WHERE raidID = ?", (raid_id,))
            return await cursor.fetchone()

    async def get_raid_by_message(self, message_id: int) -> aiosqlite.Row | None:
        """The live raid of a signup message (used by the persistent view)."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM Raids WHERE messageID = ? AND status != 'started'", (message_id,)
            )
            return await cursor.fetchone()

    async def get_guild_raids(self, guild_id: int, leader_id: int | None = None) -> list:
        """Live raids of a guild, soonest first; only one leader's with `leader_id`."""
        query = "SELECT * FROM Raids WHERE guildID = ? AND status != 'started'"
        params: tuple = (guild_id,)
        if leader_id is not None:
            query += " AND leaderID = ?"
            params += (leader_id,)
        async with self._connect() as db:
            cursor = await db.execute(query + " ORDER BY startsAt", params)
            return list(await cursor.fetchall())

    async def get_raid_roles(self, raid_id: int) -> list[aiosqlite.Row]:
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT roleID, position, name, icon, slots FROM RaidRoles"
                " WHERE raidID = ? ORDER BY position",
                (raid_id,),
            )
            return list(await cursor.fetchall())

    async def _update(self, raid_id: int, **columns) -> None:
        """Set columns of a raid (names are code constants, never user input)."""
        assignments = ", ".join(f"{column} = ?" for column in columns)
        async with self._connect() as db:
            await db.execute(
                f"UPDATE Raids SET {assignments} WHERE raidID = ?", (*columns.values(), raid_id)
            )
            await db.commit()

    async def update_raid(
        self, raid_id: int, *, title: str | None = None, starts_at: int | None = None
    ) -> None:
        columns = {"title": title, "startsAt": starts_at}
        changes = {column: value for column, value in columns.items() if value is not None}
        if changes:
            await self._update(raid_id, **changes)
            logger.info("Raid %s updated: %s", raid_id, changes)

    async def mark_pending(self, raid_id: int, ping_message_id: int | None) -> None:
        """Start time reached: signups closed, participants pinged."""
        await self._update(raid_id, status=PENDING, pingMessageID=ping_message_id)

    async def reopen(self, raid_id: int) -> None:
        """Postponed after the start ping: signups open again."""
        await self._update(raid_id, status=OPEN, pingMessageID=None)

    async def mark_started(self, raid_id: int) -> None:
        """Frozen for good: the raid is now part of the history."""
        await self._update(raid_id, status=STARTED, startedAt=int(time.time()))
        logger.info("Raid %s started", raid_id)

    async def delete_raid(self, raid_id: int) -> None:
        """Cancellation: the raid, its roles and signups are gone."""
        async with self._connect() as db:
            await db.execute("DELETE FROM Raids WHERE raidID = ?", (raid_id,))
            await db.commit()
        logger.info("Raid %s cancelled", raid_id)

    async def due_raids(self, now: int | None = None) -> list[aiosqlite.Row]:
        """Open raids whose start time has passed (signups to close)."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM Raids WHERE status = 'open' AND startsAt <= ?",
                (now or int(time.time()),),
            )
            return list(await cursor.fetchall())

    async def stale_raids(self, before: int) -> list[aiosqlite.Row]:
        """Pending raids that started before `before` and were never started."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM Raids WHERE status = 'pending' AND startsAt < ?", (before,)
            )
            return list(await cursor.fetchall())

    # -- Signups -----------------------------------------------------------------------

    async def signup(
        self, raid_id: int, user_id: int, status: str, role_id: int | None = None
    ) -> bool:
        """Sign a user up, or move them (to a role, unassigned or absent).

        A role's capacity is enforced inside the transaction, so simultaneous
        clicks can't overfill it. Returns False when the role is full or isn't
        one of this raid's roles. The signup rank is kept when moving.
        """
        role_id = role_id if status == IN_ROLE else None
        async with self._transaction() as db:
            cursor = await db.execute(
                "SELECT status, roleID FROM Signups WHERE raidID = ? AND userID = ?",
                (raid_id, user_id),
            )
            current = await cursor.fetchone()
            if current is not None and (current["status"], current["roleID"]) == (status, role_id):
                return True
            if role_id is not None:
                cursor = await db.execute(
                    "SELECT slots, (SELECT COUNT(*) FROM Signups s WHERE s.roleID = r.roleID)"
                    " FROM RaidRoles r WHERE r.roleID = ? AND r.raidID = ?",
                    (role_id, raid_id),
                )
                role = await cursor.fetchone()
                if role is None or role[1] >= role[0]:
                    return False
            if current is not None:
                await db.execute(
                    "UPDATE Signups SET status = ?, roleID = ? WHERE raidID = ? AND userID = ?",
                    (status, role_id, raid_id, user_id),
                )
            else:
                await db.execute(
                    "INSERT INTO Signups (raidID, userID, status, roleID, rank)"
                    " SELECT ?, ?, ?, ?, COALESCE(MAX(rank), 0) + 1 FROM Signups WHERE raidID = ?",
                    (raid_id, user_id, status, role_id, raid_id),
                )
        logger.info("User %s -> %s %s in raid %s", user_id, status, role_id or "", raid_id)
        return True

    async def get_signups(self, raid_id: int) -> list[aiosqlite.Row]:
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT userID, status, roleID, rank FROM Signups WHERE raidID = ? ORDER BY rank",
                (raid_id,),
            )
            return list(await cursor.fetchall())

    # -- History -----------------------------------------------------------------------

    async def get_history(self, guild_id: int, limit: int = 50) -> list[aiosqlite.Row]:
        """Started raids of a guild, most recent first."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM Raids WHERE guildID = ? AND status = 'started'"
                " ORDER BY startsAt DESC LIMIT ?",
                (guild_id, limit),
            )
            return list(await cursor.fetchall())
