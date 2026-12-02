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
from datetime import date
from pathlib import Path

import aiosqlite

from statisbot.db.migrations import table_columns

logger = logging.getLogger(__name__)

_BACKUP_NAME = re.compile(r"^statisbot-(\d{4}-\d{2}-\d{2})\.db$")


async def scrub_user_from_backups(
    directory: Path,
    chat_ids: Sequence[int],
    user_id: int,
) -> int:
    """Delete a user's rows from every backup in ``directory``.

    Returns the number of files successfully scrubbed. A corrupt or locked
    backup is logged and skipped: failing /forget because an old snapshot is
    unreadable would be worse than leaving that snapshot for an operator.
    """
    scrubbed = 0
    for path in await asyncio.to_thread(_backup_files, directory):
        try:
            await _scrub_one(path, chat_ids, user_id)
        except Exception:
            logger.exception("could not scrub backup %s; skipping it", path)
            continue
        scrubbed += 1
    return scrubbed


async def _scrub_one(path: Path, chat_ids: Sequence[int], user_id: int) -> None:
    connection = await aiosqlite.connect(path)
    try:
        # Backups written before schema v3 have no owner column on
        # message_edits; fall back to matching edits through their message.
        has_owner = "user_id" in await table_columns(connection, "message_edits")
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
