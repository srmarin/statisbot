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
from datetime import date
from pathlib import Path

import aiosqlite

from statisbot.db.migrations import table_columns

logger = logging.getLogger(__name__)

_BACKUP_NAME = re.compile(r"^statisbot-(\d{4}-\d{2}-\d{2})\.db$")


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
) -> ScrubResult:
    """Delete a user's rows from every backup in ``directory``.

    A corrupt or locked backup is recorded and skipped: failing /forget because
    an old snapshot is unreadable would be worse than telling the user that an
    operator has to look at it. The caller renders ``failed`` so the promise
    "also removed from the backups" is never made when it is not true.
    """
    scrubbed = 0
    failed: list[Path] = []
    for path in await asyncio.to_thread(_backup_files, directory):
        try:
            await _scrub_one(path, chat_ids, user_id)
        except Exception:
            # Paths only, never the content that could not be read.
            logger.warning("could not scrub backup %s; an operator must review it", path)
            logger.debug("scrub failure detail", exc_info=True)
            failed.append(path)
            continue
        scrubbed += 1
    return ScrubResult(scrubbed=scrubbed, failed_paths=tuple(failed))


async def _scrub_one(path: Path, chat_ids: Sequence[int], user_id: int) -> None:
    connection = await aiosqlite.connect(path)
    try:
        # Backups written before schema v3 have no owner column on
        # message_edits; fall back to matching edits through their message.
        columns = await table_columns(connection, "message_edits")
        has_owner = "user_id" in columns
        has_date = "local_date" in columns
        await connection.execute("PRAGMA secure_delete = ON")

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
                    # Same orphan rule as live /forget: a row with no owner and
                    # no date cannot be attributed, so it cannot be kept.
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
            await connection.execute(
                "DELETE FROM messages WHERE chat_id = ? AND user_id = ?",
                (chat_id, user_id),
            )

        await connection.commit()
        await connection.execute("VACUUM")
        await connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        await connection.commit()
    finally:
        await connection.close()
    await asyncio.to_thread(path.chmod, 0o600)


def _backup_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    # The glob ends in ".db", so an interrupted atomic backup
    # (statisbot-YYYY-MM-DD.db.tmp) is never picked up as a snapshot.
    return sorted(directory.glob("statisbot-*.db"))


def prune_expired_backups(directory: Path, cutoff: date) -> int:
    """Delete ``statisbot-YYYY-MM-DD.db`` files dated strictly before ``cutoff``."""
    if not directory.is_dir():
        return 0

    removed = 0
    for path in directory.glob("statisbot-*.db"):
        match = _BACKUP_NAME.fullmatch(path.name)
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
