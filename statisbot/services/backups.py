"""Backup maintenance: scrubbing forgotten users and expiring old snapshots.

A backup is a full copy of the database, including the text a user just asked
to forget. Rotating files is not enough: /forget has to reach into every
snapshot that may still hold the data, and retention has to delete snapshots
that outlive the retention window even when the rotation would have kept them.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import aiosqlite

from statisbot.db.migrations import table_columns
from statisbot.domain.ownership import TABLES, TablePolicy, TableSpecial
from statisbot.domain.time import iso_utc

logger = logging.getLogger(__name__)

# Two families of snapshots live in the same directory and must not be
# confused. Daily backups rotate by date; pre-migration backups are safety
# copies named after the schema version they protect and are pruned separately.
_DAILY_BACKUP = re.compile(r"^statisbot-(\d{4}-\d{2}-\d{2})\.db$")
_PRE_MIGRATION_BACKUP = re.compile(
    r"^statisbot-pre-v(?P<version>\d+)-(?P<stamp>\d{8}T\d{6}Z)(?:-\d+)?\.db$"
)

PRE_MIGRATION_KEEP_PER_VERSION = 2


@dataclass(frozen=True, slots=True)
class ScrubResult:
    """Outcome of scrubbing every backup: how many worked, and which did not."""

    scrubbed: int
    failed_paths: tuple[Path, ...] = ()

    @property
    def failed(self) -> int:
        return len(self.failed_paths)


async def scrub_user_from_backups(
    directory: Path,
    chat_ids: Sequence[int],
    user_id: int,
    *,
    tables: Sequence[TablePolicy] | None = None,
) -> ScrubResult:
    """Delete a user's rows from every backup in ``directory``.

    A corrupt or locked backup is recorded and skipped: failing /forget because
    an old snapshot is unreadable would be worse than telling the user that an
    operator has to look at it. The caller renders ``failed`` so the promise
    "also removed from the backups" is never made when it is not true.
    """
    scrubbed = 0
    failed: list[Path] = []
    for path in await asyncio.to_thread(snapshot_files, directory):
        try:
            await _scrub_one(path, chat_ids, user_id, tables)
        except Exception:
            # Paths only, never the content that could not be read.
            logger.warning("could not scrub backup %s; an operator must review it", path)
            logger.debug("scrub failure detail", exc_info=True)
            failed.append(path)
            continue
        scrubbed += 1
    return ScrubResult(scrubbed=scrubbed, failed_paths=tuple(failed))


async def _scrub_one(
    path: Path,
    chat_ids: Sequence[int],
    user_id: int,
    tables: Sequence[TablePolicy] | None,
) -> None:
    connection = await aiosqlite.connect(path)
    try:
        await connection.execute("PRAGMA secure_delete = ON")
        existing = await _table_names(connection)
        for policy in TABLES if tables is None else tables:
            if policy.name not in existing:
                # A backup from before this table existed cannot contain the
                # user's rows in it.
                continue
            columns = await table_columns(connection, policy.name)
            if policy.special is TableSpecial.USERS:
                await _scrub_users(connection, chat_ids, user_id)
            elif policy.special is TableSpecial.EDITS:
                await _scrub_edits(connection, chat_ids, user_id, columns)
            else:
                await _scrub_owned(connection, policy, chat_ids, user_id, columns)
                await _scrub_references(connection, policy, chat_ids, user_id, columns)

        await connection.commit()
        await connection.execute("VACUUM")
        await connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        await connection.commit()
    finally:
        await connection.close()
    await asyncio.to_thread(path.chmod, 0o600)


async def _table_names(connection: aiosqlite.Connection) -> set[str]:
    async with connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'") as cursor:
        rows = await cursor.fetchall()
    return {str(row[0]) for row in rows}


async def _scrub_users(
    connection: aiosqlite.Connection,
    chat_ids: Sequence[int],
    user_id: int,
) -> None:
    stamp = iso_utc(datetime.now(UTC))
    for chat_id in chat_ids:
        await connection.execute(
            """
            INSERT INTO users (
                chat_id, user_id, username, handle, opted_out, first_seen, last_seen
            ) VALUES (?, ?, '', NULL, 1, ?, ?)
            ON CONFLICT (chat_id, user_id) DO UPDATE SET
                username = excluded.username,
                handle = excluded.handle,
                opted_out = excluded.opted_out,
                first_seen = excluded.first_seen,
                last_seen = excluded.last_seen
            """,
            (chat_id, user_id, stamp, stamp),
        )


async def _scrub_edits(
    connection: aiosqlite.Connection,
    chat_ids: Sequence[int],
    user_id: int,
    columns: set[str],
) -> None:
    # Backups written before schema v3 have no owner column on message_edits;
    # fall back to matching edits through their message.
    has_owner = "user_id" in columns
    has_date = "local_date" in columns
    for chat_id in chat_ids:
        if has_owner:
            await connection.execute(
                """
                DELETE FROM message_edits
                WHERE chat_id = ?
                  AND (
                    user_id = ?
                    OR message_id IN (
                        SELECT message_id FROM messages
                        WHERE chat_id = ? AND user_id = ?
                    )
                  )
                """,
                (chat_id, user_id, chat_id, user_id),
            )
            if has_date:
                await connection.execute(
                    """
                    DELETE FROM message_edits
                    WHERE chat_id = ? AND user_id IS NULL AND local_date IS NULL
                    """,
                    (chat_id,),
                )
        else:
            await connection.execute(
                """
                DELETE FROM message_edits
                WHERE chat_id = ?
                  AND message_id IN (
                    SELECT message_id FROM messages
                    WHERE chat_id = ? AND user_id = ?
                  )
                """,
                (chat_id, chat_id, user_id),
            )


async def _scrub_owned(
    connection: aiosqlite.Connection,
    policy: TablePolicy,
    chat_ids: Sequence[int],
    user_id: int,
    columns: set[str],
) -> None:
    owner_columns = [column for column in policy.owner_columns if column in columns]
    if not owner_columns:
        return
    predicate = " OR ".join(f"{column} = ?" for column in owner_columns)
    params = [user_id] * len(owner_columns)
    if policy.chat_column is not None and policy.chat_column in columns:
        for chat_id in chat_ids:
            await connection.execute(
                f"DELETE FROM {policy.name} WHERE {policy.chat_column} = ? AND ({predicate})",
                [chat_id, *params],
            )
    else:
        await connection.execute(f"DELETE FROM {policy.name} WHERE {predicate}", params)


async def _scrub_references(
    connection: aiosqlite.Connection,
    policy: TablePolicy,
    chat_ids: Sequence[int],
    user_id: int,
    columns: set[str],
) -> None:
    reference_columns = [column for column in policy.reference_columns if column in columns]
    if not reference_columns:
        return
    assignments = ", ".join(f"{column} = NULL" for column in reference_columns)
    predicate = " OR ".join(f"{column} = ?" for column in reference_columns)
    params = [user_id] * len(reference_columns)
    if policy.chat_column is not None and policy.chat_column in columns:
        for chat_id in chat_ids:
            await connection.execute(
                f"UPDATE {policy.name} SET {assignments} "
                f"WHERE {policy.chat_column} = ? AND ({predicate})",
                [chat_id, *params],
            )
    else:
        await connection.execute(
            f"UPDATE {policy.name} SET {assignments} WHERE {predicate}",
            params,
        )


def daily_backups(directory: Path) -> list[Path]:
    """Rotating ``statisbot-YYYY-MM-DD.db`` snapshots, oldest first."""
    if not directory.is_dir():
        return []
    # The pattern ends in ".db", so an interrupted atomic backup
    # (statisbot-YYYY-MM-DD.db.tmp) is never picked up as a snapshot.
    return sorted(
        path for path in directory.glob("statisbot-*.db") if _DAILY_BACKUP.fullmatch(path.name)
    )


def pre_migration_backups(directory: Path) -> list[Path]:
    """``statisbot-pre-vN-*.db`` safety copies, oldest first."""
    if not directory.is_dir():
        return []
    return sorted(
        path
        for path in directory.glob("statisbot-pre-v*.db")
        if _PRE_MIGRATION_BACKUP.fullmatch(path.name)
    )


def snapshot_files(directory: Path) -> list[Path]:
    """Every snapshot /forget must scrub, regardless of family."""
    return sorted([*daily_backups(directory), *pre_migration_backups(directory)])


def prune_expired_backups(directory: Path, cutoff: date) -> int:
    """Delete daily backups dated strictly before ``cutoff``.

    Pre-migration copies are deliberately excluded: they are not daily
    snapshots and their names do not carry a calendar date.
    """
    removed = 0
    for path in daily_backups(directory):
        match = _DAILY_BACKUP.fullmatch(path.name)
        if match is None:
            continue
        try:
            written = date.fromisoformat(match.group(1))
        except ValueError:
            continue
        if written < cutoff:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def prune_pre_migration_backups(
    directory: Path,
    keep_per_version: int = PRE_MIGRATION_KEEP_PER_VERSION,
) -> int:
    """Keep only the newest ``keep_per_version`` copies for each schema version.

    A pre-migration snapshot exists to rescue an upgrade that went wrong. Once
    several upgrades have succeeded, older copies of the same version are just
    extra plaintext. Grouping by version means a fresh upgrade never prunes the
    safety copy of a different version.
    """
    if keep_per_version < 1:
        raise ValueError("keep_per_version must be at least 1")

    grouped: dict[int, list[tuple[str, float, Path]]] = {}
    for path in pre_migration_backups(directory):
        match = _PRE_MIGRATION_BACKUP.fullmatch(path.name)
        if match is None:
            continue
        version = int(match.group("version"))
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
        grouped.setdefault(version, []).append((match.group("stamp"), mtime, path))

    removed = 0
    for entries in grouped.values():
        entries.sort(key=lambda entry: (entry[0], entry[1]))
        for _, _, path in entries[:-keep_per_version]:
            path.unlink(missing_ok=True)
            removed += 1
    return removed
