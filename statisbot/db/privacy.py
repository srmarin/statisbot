"""Registry-driven privacy SQL.

``/forget`` and retention touch every table through :mod:`statisbot.domain.
ownership`; this module is the only place that turns that metadata into SQL.
A new user-owned table therefore becomes deletable by adding one registry entry,
not by editing the handler and the retention job.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime, time

import aiosqlite

from statisbot.db.activity import ACTIVITY_ROLLUP_META
from statisbot.db.connection import Database
from statisbot.domain.ownership import (
    TABLES,
    TABLES_BY_NAME,
    DateKind,
    Retention,
    TablePolicy,
    TableSpecial,
)
from statisbot.domain.time import iso_utc

logger = logging.getLogger(__name__)


class PrivacyRepository:
    """One transaction per privacy operation, driven by the table registry."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def forget_user(
        self,
        chat_ids: Sequence[int],
        user_id: int,
        *,
        now: datetime,
    ) -> dict[str, int]:
        """Delete every registered row owned by ``user_id``.

        ``message_edits`` runs before ``messages`` because pre-v3 audit rows
        have no owner and are matched through their message. The users row is
        anonymised instead of deleted: it is the opt-out tombstone.
        """
        counts: dict[str, int] = {}
        async with self._db.transaction() as connection:
            for policy in TABLES:
                counts[policy.name] = await _forget_table(
                    connection, policy, chat_ids, user_id, now
                )
            # The caller rebuilds the rollup after this transaction. Marking it
            # dirty here means a crash before that rebuild is recovered on the
            # next start, instead of leaving stale reply credits behind.
            await connection.execute(
                "DELETE FROM app_meta WHERE key = ?",
                (ACTIVITY_ROLLUP_META,),
            )
        return counts

    async def opt_out_progression(
        self,
        chat_id: int,
        user_id: int,
        *,
        now: datetime,
    ) -> dict[str, int]:
        """Delete a member's progression in one chat and record the opt-out.

        Messages are untouched. The preference write and the deletes share a
        transaction, so a crash cannot leave the user opted out with their
        progression still present, or vice versa.
        """
        counts: dict[str, int] = {}
        async with self._db.transaction() as connection:
            await _set_pref(connection, chat_id, user_id, "progression", "off", now)
            for policy in TABLES:
                if policy.retention is not Retention.STATS:
                    continue
                counts[policy.name] = await _forget_table(
                    connection, policy, [chat_id], user_id, now
                )
            await connection.execute(
                "DELETE FROM app_meta WHERE key = ?",
                (ACTIVITY_ROLLUP_META,),
            )
        return counts

    async def retention(
        self,
        *,
        message_cutoff: date,
        ledger_cutoff: date,
        stats_cutoff: date | None,
    ) -> dict[str, int]:
        """Prune every registered table according to its retention policy."""
        counts: dict[str, int] = {}
        async with self._db.transaction() as connection:
            for policy in TABLES:
                counts[policy.name] = await _purge_table(
                    connection,
                    policy,
                    message_cutoff=message_cutoff,
                    ledger_cutoff=ledger_cutoff,
                    stats_cutoff=stats_cutoff,
                )
        return counts


async def _set_pref(
    connection: aiosqlite.Connection,
    chat_id: int,
    user_id: int,
    key: str,
    value: str,
    now: datetime,
) -> None:
    await connection.execute(
        """
        INSERT INTO user_prefs (chat_id, user_id, key, value, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (chat_id, user_id, key) DO UPDATE SET
            value = excluded.value,
            updated_at = excluded.updated_at
        """,
        (chat_id, user_id, key, value, iso_utc(now)),
    )


async def _forget_table(
    connection: aiosqlite.Connection,
    policy: TablePolicy,
    chat_ids: Sequence[int],
    user_id: int,
    now: datetime,
) -> int:
    if policy.special is TableSpecial.USERS:
        return await _forget_users(connection, policy, chat_ids, user_id, now)
    if policy.special is TableSpecial.EDITS:
        return await _forget_edits(connection, chat_ids, user_id)

    deleted = 0
    if policy.owner_columns:
        deleted += await _delete_owned(connection, policy, chat_ids, user_id)
    if policy.reference_columns:
        deleted += await _null_references(connection, policy, chat_ids, user_id)
    return deleted


async def _delete_owned(
    connection: aiosqlite.Connection,
    policy: TablePolicy,
    chat_ids: Sequence[int],
    user_id: int,
) -> int:
    predicate = " OR ".join(f"{column} = ?" for column in policy.owner_columns)
    owner_params = [user_id] * len(policy.owner_columns)

    if policy.chat_column is None:
        cursor = await connection.execute(
            f"DELETE FROM {policy.name} WHERE {predicate}",
            owner_params,
        )
        return max(0, cursor.rowcount)

    deleted = 0
    for chat_id in chat_ids:
        cursor = await connection.execute(
            f"DELETE FROM {policy.name} WHERE {policy.chat_column} = ? AND ({predicate})",
            [chat_id, *owner_params],
        )
        deleted += max(0, cursor.rowcount)
    return deleted


async def _null_references(
    connection: aiosqlite.Connection,
    policy: TablePolicy,
    chat_ids: Sequence[int],
    user_id: int,
) -> int:
    assignments = ", ".join(f"{column} = NULL" for column in policy.reference_columns)
    predicate = " OR ".join(f"{column} = ?" for column in policy.reference_columns)
    reference_params = [user_id] * len(policy.reference_columns)

    if policy.chat_column is None:
        cursor = await connection.execute(
            f"UPDATE {policy.name} SET {assignments} WHERE {predicate}",
            reference_params,
        )
        return max(0, cursor.rowcount)

    changed = 0
    for chat_id in chat_ids:
        cursor = await connection.execute(
            f"UPDATE {policy.name} SET {assignments} "
            f"WHERE {policy.chat_column} = ? AND ({predicate})",
            [chat_id, *reference_params],
        )
        changed += max(0, cursor.rowcount)
    return changed


async def _forget_edits(
    connection: aiosqlite.Connection,
    chat_ids: Sequence[int],
    user_id: int,
) -> int:
    deleted = 0
    for chat_id in chat_ids:
        cursor = await connection.execute(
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
        deleted += max(0, cursor.rowcount)
        # Rows written before v3 have neither owner nor date. They cannot be
        # attributed to anyone, so they cannot be the one thing that survives.
        cursor = await connection.execute(
            """
            DELETE FROM message_edits
            WHERE chat_id = ? AND user_id IS NULL AND local_date IS NULL
            """,
            (chat_id,),
        )
        deleted += max(0, cursor.rowcount)
    return deleted


async def _forget_users(
    connection: aiosqlite.Connection,
    policy: TablePolicy,
    chat_ids: Sequence[int],
    user_id: int,
    now: datetime,
) -> int:
    stamp = iso_utc(now)
    changed = 0
    for chat_id in chat_ids:
        cursor = await connection.execute(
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
        changed += max(0, cursor.rowcount)
    return changed


async def _purge_table(
    connection: aiosqlite.Connection,
    policy: TablePolicy,
    *,
    message_cutoff: date,
    ledger_cutoff: date,
    stats_cutoff: date | None,
) -> int:
    if policy.retention is Retention.NEVER or policy.date_column is None:
        return 0

    cutoff = _cutoff_for(
        policy.retention,
        message_cutoff=message_cutoff,
        ledger_cutoff=ledger_cutoff,
        stats_cutoff=stats_cutoff,
    )
    if cutoff is None:
        return 0

    value = _date_value(cutoff, policy.date_kind)
    if policy.special is TableSpecial.EDITS:
        # Orphaned audit rows have no local date and no other way to expire.
        cursor = await connection.execute(
            f"DELETE FROM {policy.name} "
            f"WHERE {policy.date_column} IS NULL OR {policy.date_column} < ?",
            (value,),
        )
    else:
        cursor = await connection.execute(
            f"DELETE FROM {policy.name} WHERE {policy.date_column} < ?",
            (value,),
        )
    return max(0, cursor.rowcount)


def _cutoff_for(
    retention: Retention,
    *,
    message_cutoff: date,
    ledger_cutoff: date,
    stats_cutoff: date | None,
) -> date | None:
    match retention:
        case Retention.CONTENT:
            return message_cutoff
        case Retention.LEDGER:
            return ledger_cutoff
        case Retention.STATS:
            return stats_cutoff
        case Retention.NEVER:
            return None
    raise AssertionError(f"unhandled retention policy: {retention}")


def _date_value(cutoff: date, kind: DateKind) -> str:
    if kind is DateKind.DATE:
        return cutoff.isoformat()
    return iso_utc(datetime.combine(cutoff, time.min, tzinfo=UTC))


async def schema_problems(db: Database) -> list[str]:
    """Return every table that is not covered by the ownership registry.

    The test suite asserts this is empty. It is also the check that fails when
    a future feature adds ``user_id`` without registering the table, which is
    exactly when /forget would otherwise silently miss it.
    """
    rows = await db.fetchall(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    )
    names = {str(row["name"]) for row in rows}
    problems: list[str] = []

    for name in sorted(names):
        policy = TABLES_BY_NAME.get(name)
        if policy is None:
            problems.append(f"table {name!r} is not registered in domain/ownership.py")
            continue

        columns = await _columns(db, name)
        for column in sorted(columns):
            if column == "user_id" or column.endswith("_user_id"):
                registered = column in policy.owner_columns or column in policy.reference_columns
                if not registered:
                    problems.append(
                        f"{name}.{column} holds a user id but is not registered "
                        "as an owner or reference column"
                    )

        for column in (*policy.owner_columns, *policy.reference_columns):
            if column not in columns:
                problems.append(
                    f"{name}.{column} is registered as a user column but does not exist"
                )
        if policy.chat_column is not None and policy.chat_column not in columns:
            problems.append(
                f"{name}.{policy.chat_column} is registered as a chat column but does not exist"
            )
        if policy.date_column is not None and policy.date_column not in columns:
            problems.append(
                f"{name}.{policy.date_column} is registered as a date column but does not exist"
            )

        if name not in {"users", "messages"}:
            for column in ("username", "handle"):
                if column in columns:
                    problems.append(
                        f"{name}.{column} stores a display name; store user_id and "
                        "resolve the name at render time"
                    )

    for name in sorted(TABLES_BY_NAME):
        if name not in names:
            problems.append(f"registered table {name!r} does not exist")

    return problems


async def _columns(db: Database, table: str) -> set[str]:
    rows = await db.fetchall(f"PRAGMA table_info({table})")
    return {str(row["name"]) for row in rows}
