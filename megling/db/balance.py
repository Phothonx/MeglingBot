"""Persistence for the balance feature (db/balance.db).

Each member has one balance per guild; balances may go negative (debt). Every
change is recorded in Transactions for accountability. Who may add or remove
currency is a per-guild setting (see megling.db.settings, feature BANKER).

Tables:
    Balances(guildID, userID, amount)
    Transactions(txID, guildID, userID, delta, actorID, reason, txTime)

Every read-then-write runs in a single BEGIN IMMEDIATE transaction, so
concurrent commands can't double-spend or lose an update.
"""

import logging
from collections.abc import Callable

import aiosqlite

from megling.db.base import Database

logger = logging.getLogger(__name__)


class BalanceDB(Database):
    SCHEMA = """
    CREATE TABLE IF NOT EXISTS Balances (
        guildID INTEGER NOT NULL,
        userID INTEGER NOT NULL,
        amount INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guildID, userID)
    );
    CREATE TABLE IF NOT EXISTS Transactions (
        txID INTEGER PRIMARY KEY AUTOINCREMENT,
        guildID INTEGER NOT NULL,
        userID INTEGER NOT NULL,
        delta INTEGER NOT NULL,
        actorID INTEGER NOT NULL,
        reason TEXT,
        txTime TEXT DEFAULT CURRENT_TIMESTAMP
    );
    """

    def __init__(self, db_path: str = "db/balance.db"):
        super().__init__(db_path)

    # -- Internal helpers (run inside an open transaction) ------------------------

    @staticmethod
    async def _read(db: aiosqlite.Connection, guild_id: int, user_id: int) -> int:
        cursor = await db.execute(
            "SELECT amount FROM Balances WHERE guildID = ? AND userID = ?", (guild_id, user_id)
        )
        row = await cursor.fetchone()
        return row[0] if row else 0

    @staticmethod
    async def _write(
        db: aiosqlite.Connection,
        guild_id: int,
        user_id: int,
        amount: int,
        delta: int,
        actor_id: int,
        reason: str | None,
    ) -> None:
        await db.execute(
            "INSERT OR REPLACE INTO Balances (guildID, userID, amount) VALUES (?, ?, ?)",
            (guild_id, user_id, amount),
        )
        await db.execute(
            "INSERT INTO Transactions (guildID, userID, delta, actorID, reason)"
            " VALUES (?, ?, ?, ?, ?)",
            (guild_id, user_id, delta, actor_id, reason),
        )

    # -- Balances -----------------------------------------------------------------

    async def get_balance(self, guild_id: int, user_id: int) -> int:
        async with self._connect() as db:
            return await self._read(db, guild_id, user_id)

    async def update(
        self,
        guild_id: int,
        user_id: int,
        compute: Callable[[int], int],
        actor_id: int,
        reason: str | None = None,
    ) -> tuple[int, int]:
        """Atomically replace a balance by ``compute(current)`` and log the change.

        Balances may go negative (debt). Returns ``(before, after)``; nothing
        is written when the value doesn't change.
        """
        async with self._transaction() as db:
            before = await self._read(db, guild_id, user_id)
            after = compute(before)
            if after != before:
                await self._write(db, guild_id, user_id, after, after - before, actor_id, reason)
        if after != before:
            logger.info(
                "Balance of user %s in guild %s: %d -> %d (by %s)",
                user_id,
                guild_id,
                before,
                after,
                actor_id,
            )
        return before, after

    async def adjust(
        self, guild_id: int, user_id: int, delta: int, actor_id: int, reason: str | None = None
    ) -> int:
        """Add `delta` (may be negative) to a balance. Returns the new balance."""
        _, after = await self.update(
            guild_id, user_id, lambda current: current + delta, actor_id, reason
        )
        return after

    async def transfer(self, guild_id: int, sender_id: int, recipient_id: int, amount: int) -> bool:
        """Move `amount` between two members atomically.

        Returns False (and changes nothing) when the sender's funds are insufficient.
        """
        async with self._transaction() as db:
            sender_balance = await self._read(db, guild_id, sender_id)
            if sender_balance < amount:
                return False
            recipient_balance = await self._read(db, guild_id, recipient_id)
            await self._write(
                db,
                guild_id,
                sender_id,
                sender_balance - amount,
                -amount,
                sender_id,
                f"transfer to {recipient_id}",
            )
            await self._write(
                db,
                guild_id,
                recipient_id,
                recipient_balance + amount,
                amount,
                sender_id,
                f"transfer from {sender_id}",
            )
        logger.info(
            "Transfer of %d from %s to %s in guild %s", amount, sender_id, recipient_id, guild_id
        )
        return True

    async def top(self, guild_id: int, limit: int = 10) -> list[aiosqlite.Row]:
        """Highest balances of a guild."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT userID, amount FROM Balances WHERE guildID = ? AND amount > 0"
                " ORDER BY amount DESC LIMIT ?",
                (guild_id, limit),
            )
            return list(await cursor.fetchall())

    async def bottom(self, guild_id: int, limit: int = 10) -> list[aiosqlite.Row]:
        """Deepest debts of a guild (negative balances, most indebted first)."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT userID, amount FROM Balances WHERE guildID = ? AND amount < 0"
                " ORDER BY amount ASC LIMIT ?",
                (guild_id, limit),
            )
            return list(await cursor.fetchall())

    async def get_log(
        self, guild_id: int, user_id: int | None = None, limit: int = 10
    ) -> list[aiosqlite.Row]:
        """Latest transactions of a guild, optionally for a single member."""
        async with self._connect() as db:
            if user_id is None:
                cursor = await db.execute(
                    "SELECT * FROM Transactions WHERE guildID = ? ORDER BY txID DESC LIMIT ?",
                    (guild_id, limit),
                )
            else:
                cursor = await db.execute(
                    "SELECT * FROM Transactions WHERE guildID = ? AND userID = ?"
                    " ORDER BY txID DESC LIMIT ?",
                    (guild_id, user_id, limit),
                )
            return list(await cursor.fetchall())
