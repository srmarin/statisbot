"""Storage behaviour: idempotent ingest, edits, deletes and migrations."""

from __future__ import annotations

from datetime import UTC, date, datetime

import aiosqlite

from statisbot.db.migrations import LATEST_VERSION
from statisbot.db.repositories import JobRunRepository
from statisbot.domain.models import MessageKind
from statisbot.domain.time import ChatClock

MADRID = ChatClock("Europe/Madrid")


async def test_migrations_apply_to_latest(db) -> None:
    assert await db.scalar("PRAGMA user_version") == LATEST_VERSION


async def test_insert_is_idempotent(repo, make_message) -> None:
    batch = [make_message(message_id=i) for i in range(3)]
    first = await repo.insert_many(batch)
    second = await repo.insert_many(batch)

    assert (first.attempted, first.inserted) == (3, 3)
    assert (second.attempted, second.inserted) == (3, 0)
    assert second.duplicates == 3
    assert await repo.count(-100) == 3


async def test_messages_are_stored_in_utc(repo, db, make_message) -> None:
    """Regression: the ingester once stored host-local offsets.

    A Madrid-timestamped instant must land as the same instant in UTC, with a
    trailing Z, so that string ordering equals time ordering.
    """
    instant = datetime(2026, 1, 15, 13, 0, tzinfo=MADRID.tz)  # 12:00 UTC
    await repo.insert_many([make_message(message_id=1, ts_utc=instant)])

    row = await db.fetchone("SELECT ts_utc, local_date, local_hour FROM messages")
    assert row is not None
    assert row["ts_utc"] == "2026-01-15T12:00:00.000Z"
    assert row["local_date"] == "2026-01-15"
    assert row["local_hour"] == 13


async def test_for_range_uses_local_dates(repo, make_message) -> None:
    # 21:30 UTC is 23:30 in Madrid; 22:30 UTC is already 00:30 the next day.
    before_midnight = datetime(2026, 6, 1, 21, 30, tzinfo=UTC)
    after_midnight = datetime(2026, 6, 1, 22, 30, tzinfo=UTC)

    await repo.insert_many(
        [
            make_message(message_id=1, ts_utc=before_midnight),
            make_message(message_id=2, ts_utc=after_midnight),
        ]
    )

    day_one = await repo.for_day(-100, date(2026, 6, 1))
    day_two = await repo.for_day(-100, date(2026, 6, 2))

    assert [message.message_id for message in day_one] == [1]
    assert [message.message_id for message in day_two] == [2]


async def test_for_range_is_inclusive(repo, make_message) -> None:
    await repo.insert_many(
        [
            make_message(message_id=1, ts_utc=datetime(2026, 6, 1, 10, tzinfo=UTC)),
            make_message(message_id=2, ts_utc=datetime(2026, 6, 7, 10, tzinfo=UTC)),
        ]
    )
    messages = await repo.for_range(-100, date(2026, 6, 1), date(2026, 6, 7))
    assert len(messages) == 2


async def test_apply_edit_keeps_audit_trail(repo, db, make_message) -> None:
    await repo.insert_many([make_message(message_id=1, text="hola")])

    changed = await repo.apply_edit(-100, 1, "hola que tal", datetime(2026, 6, 1, 13, tzinfo=UTC))
    assert changed is True

    updated = await repo.for_day(-100, date(2026, 6, 1))
    assert updated[0].text == "hola que tal"
    assert updated[0].revision == 1

    audit = await db.fetchall("SELECT old_text, new_text FROM message_edits")
    assert [(row["old_text"], row["new_text"]) for row in audit] == [("hola", "hola que tal")]


async def test_apply_edit_is_a_noop_for_identical_text(repo, make_message) -> None:
    await repo.insert_many([make_message(message_id=1, text="hola")])
    assert await repo.apply_edit(-100, 1, "hola", datetime(2026, 6, 1, tzinfo=UTC)) is False


async def test_apply_edit_returns_false_for_unknown_message(repo) -> None:
    assert await repo.apply_edit(-100, 999, "x", datetime(2026, 6, 1, tzinfo=UTC)) is False


async def test_deleted_messages_disappear_from_queries(repo, make_message) -> None:
    await repo.insert_many([make_message(message_id=1), make_message(message_id=2)])
    assert await repo.mark_deleted(-100, 1, datetime(2026, 6, 1, 13, tzinfo=UTC)) is True

    remaining = await repo.for_day(-100, date(2026, 6, 1))
    assert [message.message_id for message in remaining] == [2]
    assert await repo.count(-100) == 1


async def test_delete_user_removes_every_message(repo, make_message) -> None:
    await repo.insert_many(
        [
            make_message(message_id=1, user_id=1),
            make_message(message_id=2, user_id=1),
            make_message(message_id=3, user_id=2),
        ]
    )
    removed = await repo.delete_user(-100, 1)
    assert removed == 2
    assert await repo.count(-100) == 1


async def test_latest_message_id(repo, make_message) -> None:
    assert await repo.latest_message_id(-100) is None
    await repo.insert_many([make_message(message_id=7), make_message(message_id=42)])
    assert await repo.latest_message_id(-100) == 42


async def test_media_kind_roundtrips(repo, make_message) -> None:
    await repo.insert_many([make_message(message_id=1, kind=MessageKind.STICKER, text=None)])
    messages = await repo.for_day(-100, date(2026, 6, 1))
    assert messages[0].kind is MessageKind.STICKER
    assert messages[0].text is None


async def test_job_runs_are_idempotent_per_day(db) -> None:
    jobs = JobRunRepository(db)
    now = datetime(2026, 6, 1, 23, 59, tzinfo=UTC)
    day = date(2026, 6, 1)

    assert await jobs.try_acquire("daily_report", day, now) is True
    assert await jobs.try_acquire("daily_report", day, now) is False
    assert await jobs.try_acquire("daily_report", date(2026, 6, 2), now) is True
    assert await jobs.last_run("daily_report") == date(2026, 6, 2)


async def test_backup_creates_a_readable_copy(db, repo, make_message, tmp_path) -> None:
    await repo.insert_many([make_message(message_id=1)])

    destination = tmp_path / "backups" / "copy.db"
    await db.backup_to(destination)

    assert destination.exists()
    copy = await aiosqlite.connect(destination)
    try:
        async with copy.execute("SELECT COUNT(*) FROM messages") as cursor:
            row = await cursor.fetchone()
        assert row is not None
        assert row[0] == 1
    finally:
        await copy.close()
