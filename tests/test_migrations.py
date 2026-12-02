"""Migration safety: replaying a half-applied step must recover, not fail."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import aiosqlite
import pytest

from statisbot.db.connection import Database
from statisbot.db.migrations import (
    LATEST_VERSION,
    add_column_if_missing,
    current_version,
    drop_column_if_present,
    migrate,
    table_columns,
)


@pytest.fixture
async def connection(tmp_path: Path) -> AsyncIterator[aiosqlite.Connection]:
    conn = await aiosqlite.connect(tmp_path / "test.db")
    try:
        yield conn
    finally:
        await conn.close()


async def test_fresh_database_reaches_latest(connection: aiosqlite.Connection) -> None:
    assert await migrate(connection) == LATEST_VERSION
    assert await current_version(connection) == LATEST_VERSION

    catalog = await table_columns(connection, "model_catalog")
    assert "audio_input" not in catalog
    assert "max_completion_tokens" in catalog

    jobs = await table_columns(connection, "job_runs")
    assert {"state", "delivered_at"} <= jobs

    usage = await table_columns(connection, "llm_usage")
    assert {"status", "reserved_until"} <= usage

    assert await table_columns(connection, "app_meta") == {"key", "value"}


async def test_upgrade_snapshots_the_database_at_its_current_version(
    tmp_path: Path,
) -> None:
    path = tmp_path / "statisbot.db"
    conn = await aiosqlite.connect(path)
    try:
        assert await migrate(conn, target=3) == 3
    finally:
        await conn.close()

    database = Database(path, readers=1)
    try:
        await database.connect()
        assert await database.scalar("PRAGMA user_version") == LATEST_VERSION
    finally:
        await database.close()

    backups = await asyncio.to_thread(lambda: list(tmp_path.glob("statisbot-pre-v3-*.db")))
    assert len(backups) == 1
    mode = await asyncio.to_thread(lambda: backups[0].stat().st_mode & 0o777)
    assert mode == 0o600


async def test_v5_is_idempotent(connection: aiosqlite.Connection) -> None:
    assert await migrate(connection, target=4) == 4
    assert await migrate(connection, target=5) == 5
    # Replaying the whole v5 step must not fail or lose metadata.
    await connection.execute("INSERT INTO app_meta (key, value) VALUES ('tz', 'Europe/Madrid')")
    await connection.commit()
    await connection.execute("PRAGMA user_version = 4")
    await connection.commit()

    assert await migrate(connection, target=5) == 5
    async with connection.execute("SELECT value FROM app_meta WHERE key = 'tz'") as cursor:
        row = await cursor.fetchone()
    assert row is not None
    assert row[0] == "Europe/Madrid"


async def test_v6_backfills_reply_target_chat_and_adds_prefs(
    connection: aiosqlite.Connection,
) -> None:
    assert await migrate(connection, target=5) == 5
    await connection.execute(
        """
        INSERT INTO messages (
            chat_id, message_id, user_id, username, ts_utc, local_date, local_hour, reply_to
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (-100, 1, 1, "pablo", "2026-06-01T10:00:00.000Z", "2026-06-01", 12, 7),
    )
    await connection.commit()

    assert await migrate(connection, target=6) == 6
    async with connection.execute(
        "SELECT reply_to_chat_id FROM messages WHERE message_id = 1"
    ) as cursor:
        row = await cursor.fetchone()
    assert row is not None
    assert row[0] == -100
    assert await table_columns(connection, "user_prefs") == {
        "chat_id",
        "user_id",
        "key",
        "value",
        "updated_at",
    }

    # Replaying v6 must not fail on the existing column or lose the backfill.
    await connection.execute("PRAGMA user_version = 5")
    await connection.commit()
    assert await migrate(connection, target=6) == 6
    async with connection.execute(
        "SELECT reply_to_chat_id FROM messages WHERE message_id = 1"
    ) as cursor:
        row = await cursor.fetchone()
    assert row is not None
    assert row[0] == -100


async def test_v7_adds_activity_ledger_and_rollup(connection: aiosqlite.Connection) -> None:
    assert await migrate(connection, target=7) == 7
    events = await table_columns(connection, "activity_events")
    assert {
        "chat_id",
        "message_id",
        "user_id",
        "ts_utc",
        "kind",
        "reply_to",
        "reply_to_chat_id",
        "reply_to_user_id",
        "response_seconds",
    } <= events
    activity = await table_columns(connection, "member_daily_activity")
    assert {"chat_id", "user_id", "local_date", "messages", "rt_gte_24h"} <= activity

    # Replaying v7 must be a no-op.
    await connection.execute("PRAGMA user_version = 6")
    await connection.commit()
    assert await migrate(connection, target=7) == 7


async def test_v8_adds_weekly_titles(connection: aiosqlite.Connection) -> None:
    assert await migrate(connection, target=8) == 8
    assert await table_columns(connection, "weekly_titles") == {
        "chat_id",
        "week_start",
        "title",
        "user_id",
        "value",
        "rules_version",
        "awarded_at",
    }

    # Replaying v8 must be a no-op.
    await connection.execute("PRAGMA user_version = 7")
    await connection.commit()
    assert await migrate(connection, target=8) == 8


async def test_v9_adds_duel_tables(connection: aiosqlite.Connection) -> None:
    assert await migrate(connection, target=9) == 9
    weeks = await table_columns(connection, "duel_weeks")
    assert {"chat_id", "week_start", "rules_version", "created_at", "settled_at"} <= weeks
    entries = await table_columns(connection, "duel_entries")
    assert {
        "chat_id",
        "week_start",
        "user_id",
        "match_no",
        "rival_user_id",
        "is_bye",
        "outcome",
        "score",
        "capped_points",
    } <= entries

    # Replaying v9 must be a no-op.
    await connection.execute("PRAGMA user_version = 8")
    await connection.commit()
    assert await migrate(connection, target=9) == 9


async def test_half_applied_v3_recovers(connection: aiosqlite.Connection) -> None:
    """A crash after ADD COLUMN but before the version bump used to be fatal."""
    assert await migrate(connection, target=2) == 2
    await connection.execute("ALTER TABLE message_edits ADD COLUMN user_id INTEGER")
    await connection.commit()
    assert await current_version(connection) == 2

    assert await migrate(connection) == LATEST_VERSION
    assert "local_date" in await table_columns(connection, "message_edits")


async def test_half_applied_v4_recovers(connection: aiosqlite.Connection) -> None:
    assert await migrate(connection, target=3) == 3
    await connection.execute(
        "ALTER TABLE model_catalog ADD COLUMN max_completion_tokens INTEGER NOT NULL DEFAULT 0"
    )
    await connection.execute(
        "INSERT INTO model_catalog "
        "(model_id, context_length, prompt_price, completion_price, strict_zdr, "
        " audio_input, fetched_at) "
        "VALUES ('stale/model', 1, 0, 0, 1, 0, '2026-06-01T00:00:00.000Z')"
    )
    await connection.commit()

    assert await migrate(connection) == LATEST_VERSION
    catalog = await table_columns(connection, "model_catalog")
    assert "audio_input" not in catalog
    assert "max_completion_tokens" in catalog
    async with connection.execute("SELECT COUNT(*) FROM model_catalog") as cursor:
        row = await cursor.fetchone()
    assert row is not None
    assert row[0] == 0


async def test_add_column_if_missing_is_a_noop_for_existing_columns(
    connection: aiosqlite.Connection,
) -> None:
    await migrate(connection)

    assert await add_column_if_missing(connection, "messages", "user_id", "INTEGER") is False
    assert await add_column_if_missing(connection, "messages", "scratch", "TEXT") is True
    assert await add_column_if_missing(connection, "messages", "scratch", "TEXT") is False
    assert "scratch" in await table_columns(connection, "messages")

    assert await drop_column_if_present(connection, "messages", "scratch") is True
    assert await drop_column_if_present(connection, "messages", "scratch") is False
    assert "scratch" not in await table_columns(connection, "messages")


async def test_newer_database_is_refused(connection: aiosqlite.Connection) -> None:
    await connection.execute(f"PRAGMA user_version = {LATEST_VERSION + 1}")
    await connection.commit()

    with pytest.raises(RuntimeError, match="newer than this build"):
        await migrate(connection)


async def test_v3_backfill_fills_owner_and_date(connection: aiosqlite.Connection) -> None:
    await migrate(connection, target=2)
    await connection.execute(
        "INSERT INTO messages "
        "(chat_id, message_id, user_id, username, handle, ts_utc, local_date, local_hour, text) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (-100, 1, 7, "pablo", "pablo", "2026-06-01T10:00:00.000Z", "2026-06-01", 12, "hola"),
    )
    await connection.execute(
        "INSERT INTO message_edits (chat_id, message_id, old_text, new_text, edited_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (-100, 1, "hola", "adios", "2026-06-01T11:00:00.000Z"),
    )
    await connection.commit()

    assert await migrate(connection) == LATEST_VERSION

    async with connection.execute("SELECT user_id, local_date FROM message_edits") as cursor:
        row = await cursor.fetchone()
    assert row is not None
    assert row[0] == 7
    assert row[1] == "2026-06-01"
