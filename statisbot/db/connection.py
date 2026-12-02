"""Async SQLite access.

SQLite has no async API. What "async" means here, concretely:

* one dedicated writer connection, serialised by a lock, because SQLite allows a
  single writer anyway;
* a small pool of reader connections, safe under WAL;
* every public method is a coroutine, so the event loop never blocks.

This is the pragmatic optimum for a group chat. If the bot ever needs genuine
async storage, replace this module with an asyncpg implementation behind the
same repository API.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiosqlite

from statisbot.db.migrations import migrate

Param = Any
Params = Sequence[Param] | dict[str, Param]

READER_TIMEOUT = 5.0


class Database:
    def __init__(self, path: Path | str, *, readers: int = 3) -> None:
        self._path = Path(path)
        self._reader_count = max(1, readers)
        self._writer: aiosqlite.Connection | None = None
        self._readers: asyncio.Queue[aiosqlite.Connection] | None = None
        self._write_lock = asyncio.Lock()
        self._connected = False

    # -- lifecycle ---------------------------------------------------------

    async def connect(self) -> None:
        if self._connected:
            raise RuntimeError("database is already connected")
        self._path.parent.mkdir(parents=True, exist_ok=True)

        writer = await aiosqlite.connect(self._path)
        await _configure(writer)
        await migrate(writer)
        self._writer = writer

        pool: asyncio.Queue[aiosqlite.Connection] = asyncio.Queue()
        for _ in range(self._reader_count):
            connection = await aiosqlite.connect(self._path)
            await _configure(connection)
            pool.put_nowait(connection)
        self._readers = pool
        self._connected = True

    async def close(self) -> None:
        if not self._connected:
            return
        self._connected = False

        if self._readers is not None:
            while not self._readers.empty():
                connection = self._readers.get_nowait()
                await connection.close()
            self._readers = None

        if self._writer is not None:
            await self._writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            await self._writer.close()
            self._writer = None

    # -- contexts ----------------------------------------------------------

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Serialised write transaction. Commits on success, rolls back on error."""
        writer = self._require_writer()
        async with self._write_lock:
            try:
                yield writer
            except BaseException:
                await writer.rollback()
                raise
            else:
                await writer.commit()

    @asynccontextmanager
    async def reader(self) -> AsyncIterator[aiosqlite.Connection]:
        pool = self._readers
        if pool is None:
            raise RuntimeError("database is not connected")
        try:
            connection = await asyncio.wait_for(pool.get(), timeout=READER_TIMEOUT)
        except TimeoutError as exc:
            # A leaked reader context would otherwise hang the whole bot with no
            # explanation.
            raise RuntimeError("no database reader available: a connection leaked") from exc
        try:
            yield connection
        finally:
            pool.put_nowait(connection)

    def _require_writer(self) -> aiosqlite.Connection:
        if self._writer is None:
            raise RuntimeError("database is not connected")
        return self._writer

    # -- helpers -----------------------------------------------------------

    async def execute(self, sql: str, params: Params = ()) -> int:
        async with self.transaction() as connection:
            cursor = await connection.execute(sql, params)
            return cursor.rowcount

    async def executemany(self, sql: str, rows: Iterable[Sequence[Param]]) -> int:
        materialised = list(rows)
        if not materialised:
            return 0
        async with self.transaction() as connection:
            cursor = await connection.executemany(sql, materialised)
            return cursor.rowcount

    async def fetchall(self, sql: str, params: Params = ()) -> list[aiosqlite.Row]:
        async with self.reader() as connection, connection.execute(sql, params) as cursor:
            return list(await cursor.fetchall())

    async def fetchone(self, sql: str, params: Params = ()) -> aiosqlite.Row | None:
        async with self.reader() as connection, connection.execute(sql, params) as cursor:
            return await cursor.fetchone()

    async def scalar(self, sql: str, params: Params = ()) -> Any:
        row = await self.fetchone(sql, params)
        return None if row is None else row[0]

    async def vacuum(self) -> None:
        """Rebuild the file so deleted rows stop existing on disk.

        ``secure_delete`` zeroes freed pages, but a plain delete still leaves the
        old page image in the freelist. VACUUM rewrites the database without
        those pages, and the WAL checkpoint removes any copies still in the
        write-ahead log. Neither statement may run inside a transaction, so this
        takes the writer lock directly instead of using :meth:`transaction`.
        """
        writer = self._require_writer()
        async with self._write_lock:
            await writer.commit()
            await writer.execute("VACUUM")
            await writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            await writer.commit()

    async def backup_to(self, destination: Path) -> None:
        """Consistent online backup; safe while the bot keeps writing.

        The snapshot contains the same plaintext as the live database, so it is
        written owner-only.
        """
        destination.parent.mkdir(parents=True, exist_ok=True)
        writer = self._require_writer()
        async with self._write_lock:
            try:
                target = await aiosqlite.connect(destination)
                try:
                    await writer.backup(target)
                    await target.commit()
                finally:
                    await target.close()
            finally:
                if await asyncio.to_thread(destination.exists):
                    await asyncio.to_thread(destination.chmod, 0o600)


async def _configure(connection: aiosqlite.Connection) -> None:
    connection.row_factory = aiosqlite.Row
    await connection.execute("PRAGMA journal_mode = WAL")
    await connection.execute("PRAGMA synchronous = NORMAL")
    await connection.execute("PRAGMA foreign_keys = ON")
    await connection.execute("PRAGMA busy_timeout = 5000")
    # Zero freed pages on delete. Without it, deleted text stays readable in
    # the file until something else happens to reuse the page.
    await connection.execute("PRAGMA secure_delete = ON")
    await connection.commit()
