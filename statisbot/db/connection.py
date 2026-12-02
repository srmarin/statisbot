"""Async SQLite access.

SQLite has no async API. What "async" means here, concretely:

* one dedicated writer connection, serialised by a lock, because SQLite allows a
  single writer anyway;
* a small pool of reader connections, safe under WAL. The default of five
  matches ``concurrent_updates(8)`` closely enough that a burst of read-only
  commands does not queue behind the five-second reader timeout;
* every public method is a coroutine, so the event loop never blocks.

This is the pragmatic optimum for a group chat. If the bot ever needs genuine
async storage, replace this module with an asyncpg implementation behind the
same repository API.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from statisbot.db.migrations import LATEST_VERSION, current_version, migrate

logger = logging.getLogger(__name__)

Param = Any
Params = Sequence[Param] | dict[str, Param]

READER_TIMEOUT = 5.0

DIRECTORY_MODE = 0o700
FILE_MODE = 0o600

# Chmodding one of these would take a system directory down with the bot.
# A dedicated subdirectory (the default ``data/``) is required instead.
_SYSTEM_DIRECTORIES = frozenset(
    {
        Path("/"),
        Path("/var"),
        Path("/var/lib"),
        Path("/usr"),
        Path("/etc"),
        Path("/home"),
        Path("/root"),
        Path("/opt"),
        Path("/srv"),
        Path("/tmp"),
    }
)


def _private_directory(directory: Path) -> None:
    """Create ``directory`` if needed and make it owner-only.

    ``mkdir(mode=...)`` is filtered by the process umask, so the explicit
    ``chmod`` is what actually guarantees the mode. Refusing a system directory
    prevents a misconfigured ``db_path`` from locking down ``/var/lib``.
    """
    directory.mkdir(parents=True, exist_ok=True, mode=DIRECTORY_MODE)
    if directory == Path():
        # A bare filename resolves to the current directory. Chmodding that
        # would lock down an unrelated location, so leave it alone.
        return
    resolved = directory.resolve()
    if resolved in _SYSTEM_DIRECTORIES:
        raise RuntimeError(
            f"refusing to chmod system directory {resolved}; "
            "put the database in a dedicated subdirectory"
        )
    directory.chmod(DIRECTORY_MODE)


def _chmod_if_present(path: Path, mode: int) -> None:
    # A reader-only connection may not have created the sidecar yet.
    with suppress(FileNotFoundError):
        path.chmod(mode)


class Database:
    def __init__(self, path: Path | str, *, readers: int = 5) -> None:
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
        await asyncio.to_thread(_private_directory, self._path.parent)

        writer = await aiosqlite.connect(self._path)
        await _configure(writer)
        version = await current_version(writer)
        if 0 < version < LATEST_VERSION and self._path.exists():
            try:
                await _backup_before_migration(writer, self._path, version)
            except BaseException:
                await writer.close()
                raise
        await migrate(writer)
        self._writer = writer

        pool: asyncio.Queue[aiosqlite.Connection] = asyncio.Queue()
        for _ in range(self._reader_count):
            connection = await aiosqlite.connect(self._path)
            await _configure(connection)
            pool.put_nowait(connection)
        self._readers = pool

        # The database and its WAL sidecars hold the same plaintext as the
        # messages table. SQLite recreates them as owner-only under the process
        # umask, but an existing install may have been created by a process with
        # a permissive umask, so tighten them on every connect.
        for path in (self._path, _sidecar(self._path, "-wal"), _sidecar(self._path, "-shm")):
            await asyncio.to_thread(_chmod_if_present, path, FILE_MODE)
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

    async def vacuum(self) -> bool:
        """Rebuild the file so deleted rows stop existing on disk.

        ``secure_delete`` zeroes freed pages, but a plain delete still leaves the
        old page image in the freelist. VACUUM rewrites the database without
        those pages, and the WAL checkpoint removes any copies still in the
        write-ahead log. Neither statement may run inside a transaction, so this
        takes the writer lock directly instead of using :meth:`transaction`.

        Returns ``True`` when the rebuild happened. A locked or otherwise
        failing VACUUM is reported, not raised: a maintenance failure must not
        turn a completed /forget into an error for the user.
        """
        writer = self._require_writer()
        async with self._write_lock:
            try:
                await writer.commit()
                await writer.execute("VACUUM")
                await writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                await writer.commit()
            except aiosqlite.OperationalError:
                logger.warning(
                    "VACUUM failed; deleted rows may remain in free pages until the next run",
                    exc_info=True,
                )
                return False
            return True

    async def backup_to(self, destination: Path) -> None:
        """Consistent online backup; safe while the bot keeps writing.

        The snapshot contains the same plaintext as the live database, so it is
        written owner-only. It is built next to the destination and moved into
        place with :func:`os.replace`, so a crash mid-backup can never leave a
        half-written file under the real name.
        """
        await asyncio.to_thread(destination.parent.mkdir, parents=True, exist_ok=True)
        temporary = _sidecar(destination, ".tmp")
        writer = self._require_writer()
        async with self._write_lock:
            # A leftover temp file from a previous crash would still be opened
            # as a database by aiosqlite; start from a clean path.
            await asyncio.to_thread(temporary.unlink, True)
            try:
                target = await aiosqlite.connect(temporary)
                try:
                    await writer.backup(target)
                    await target.commit()
                finally:
                    await target.close()
            except BaseException:
                await asyncio.to_thread(temporary.unlink, True)
                raise
            await asyncio.to_thread(temporary.chmod, FILE_MODE)
            await asyncio.to_thread(os.replace, temporary, destination)


def _pre_migration_backup_path(path: Path, version: int) -> Path:
    """Pick a timestamped name that no previous attempt has taken."""
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base = f"{path.stem}-pre-v{version}-{timestamp}"
    destination = path.with_name(f"{base}.db")
    counter = 1
    while destination.exists():
        destination = path.with_name(f"{base}-{counter}.db")
        counter += 1
    return destination


async def _backup_before_migration(
    writer: aiosqlite.Connection,
    path: Path,
    version: int,
) -> None:
    """Snapshot ``path`` before an upgrade touches it.

    An upgrade without a backup is riskier than a failed start, so any error
    here is raised and ``connect`` refuses to migrate. The snapshot is built
    under a temporary name and moved into place, matching the nightly backup,
    and it is never written over an existing file.
    """
    destination = _pre_migration_backup_path(path, version)
    temporary = _sidecar(destination, ".tmp")
    try:
        await asyncio.to_thread(temporary.unlink, True)
        target = await aiosqlite.connect(temporary)
        try:
            await writer.backup(target)
            await target.commit()
        finally:
            await target.close()
        await asyncio.to_thread(temporary.chmod, FILE_MODE)
        await asyncio.to_thread(os.replace, temporary, destination)
    except Exception as exc:
        await asyncio.to_thread(temporary.unlink, True)
        raise RuntimeError(
            f"could not back up schema v{version} before migrating {path}: {exc}; "
            "the database was left untouched"
        ) from exc
    logger.info("pre-migration backup written to %s", destination)


def _sidecar(path: Path, suffix: str) -> Path:
    """SQLite sidecar name: ``app.db`` + ``-wal`` -> ``app.db-wal``."""
    return path.with_name(path.name + suffix)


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
