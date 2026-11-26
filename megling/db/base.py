"""Shared plumbing for the per-feature database managers."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

logger = logging.getLogger(__name__)


class Database:
    """One SQLite file per feature.

    Subclasses set ``SCHEMA`` (idempotent ``CREATE ... IF NOT EXISTS``
    statements) and may override ``prepare()`` / ``migrate()`` for upgrades
    that a plain ``CREATE IF NOT EXISTS`` can't express (new columns, data
    moves, table rewrites). Foreign keys are enforced on every connection.
    """

    SCHEMA: str = ""

    def __init__(self, db_path: str):
        self.db_path = db_path

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[aiosqlite.Connection]:
        """A connection whose rows support both row[0] and row["column"]."""
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA foreign_keys = ON")  # off by default in SQLite
            yield db

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """A write transaction that takes the write lock up front.

        ``BEGIN IMMEDIATE`` makes concurrent writers queue (up to the 5 s busy
        timeout) instead of interleaving: use it whenever a write depends on a
        value read in the same operation (balance checks, slot capacity...).
        Commits on success, rolls back on any exception.
        """
        async with self._connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                await db.rollback()
                raise
            await db.commit()

    async def init(self) -> None:
        """Create the database file and schema, then run migrations."""
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        async with self._connect() as db:
            # WAL lets readers proceed while a writer holds the lock.
            await db.execute("PRAGMA journal_mode=WAL")
            await self.prepare(db)
            await db.executescript(self.SCHEMA)
            await self.migrate(db)
            await db.commit()
        logger.debug("%s schema ready", Path(self.db_path).name)

    async def prepare(self, db: aiosqlite.Connection) -> None:
        """Runs before the schema is created: move old tables out of the way."""

    async def migrate(self, db: aiosqlite.Connection) -> None:
        """Upgrade an existing database; runs after the schema is created."""

    @staticmethod
    async def _columns(db: aiosqlite.Connection, table: str) -> list[str]:
        cursor = await db.execute(f"PRAGMA table_info({table})")
        return [row[1] for row in await cursor.fetchall()]
