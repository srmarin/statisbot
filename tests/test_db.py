"""Storage behaviour: idempotent ingest, edits, deletes and migrations."""

from __future__ import annotations

import stat
from datetime import UTC, date, datetime, timedelta

import aiosqlite
import pytest

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.connection import Database
from statisbot.db.migrations import LATEST_VERSION
from statisbot.db.privacy import PrivacyRepository
from statisbot.db.repositories import JobRunRepository, UserRepository
from statisbot.domain.models import MessageKind
from statisbot.domain.stats import summarize_day
from statisbot.domain.time import ChatClock, iso_utc

MADRID = ChatClock("Europe/Madrid")


def settings(tz: str = "Europe/Madrid") -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {-100}},
        app={"tz": tz, "db_path": "unused.db"},
    )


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


async def test_for_window_end_is_exclusive(repo, make_message) -> None:
    """The window is half-open, like ``build_window`` promises.

    A message exactly at the next local midnight belongs to the next day; the
    window total must agree with the day's own breakdown.
    """
    start, end = MADRID.day_bounds_utc(date(2026, 6, 1))
    await repo.insert_many(
        [
            make_message(message_id=1, ts_utc=start),
            make_message(message_id=2, ts_utc=end - timedelta(minutes=1)),
            make_message(message_id=3, ts_utc=end),
        ]
    )

    window = await repo.for_window(-100, start, end)
    day = await repo.for_day(-100, date(2026, 6, 1))
    stats = summarize_day(date(2026, 6, 1), day)

    assert [message.message_id for message in window] == [1, 2]
    assert len(window) == stats.total == sum(stats.per_hour) == 2


async def test_leaderboard_ignores_legacy_service_rows(repo, make_message) -> None:
    """``/top`` must not count a row that ``/stats`` filters out as service."""
    await repo.insert_many(
        [
            make_message(message_id=1, user_id=1, text="hola"),
            make_message(message_id=2, user_id=1, kind=MessageKind.OTHER, text="se unió"),
        ]
    )

    rows = await repo.counts_by_user(-100, date(2026, 6, 1), date(2026, 6, 1))

    assert [(row.username, row.count) for row in rows] == [("pablo", 1)]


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


async def test_deleted_messages_disappear_from_queries(repo, db, make_message) -> None:
    await repo.insert_many([make_message(message_id=1), make_message(message_id=2)])
    await db.execute(
        "UPDATE messages SET deleted_at = ? WHERE chat_id = ? AND message_id = ?",
        ("2026-06-01T13:00:00.000Z", -100, 1),
    )

    remaining = await repo.for_day(-100, date(2026, 6, 1))
    assert [message.message_id for message in remaining] == [2]
    assert await repo.count(-100) == 1


async def test_forget_user_removes_every_message(db, repo, make_message) -> None:
    await repo.insert_many(
        [
            make_message(message_id=1, user_id=1),
            make_message(message_id=2, user_id=1),
            make_message(message_id=3, user_id=2),
        ]
    )
    removed = await PrivacyRepository(db).forget_user([-100], 1, now=datetime.now(UTC))
    assert removed["messages"] == 2
    assert await repo.count(-100) == 1


async def test_forget_removes_edit_history(repo, db, make_message) -> None:
    """Regression: /forget used to leave the edited text behind."""
    await repo.insert_many([make_message(message_id=1, text="secreto")])
    await repo.apply_edit(-100, 1, "secreto editado", datetime(2026, 6, 1, 11, tzinfo=UTC))
    assert await db.scalar("SELECT COUNT(*) FROM message_edits") == 1

    await PrivacyRepository(db).forget_user([-100], 1, now=datetime.now(UTC))

    assert await db.scalar("SELECT COUNT(*) FROM messages") == 0
    assert await db.scalar("SELECT COUNT(*) FROM message_edits") == 0

    user = await db.fetchone(
        "SELECT username, handle, opted_out FROM users WHERE chat_id = ? AND user_id = ?",
        (-100, 1),
    )
    assert user is not None
    assert (user["username"], user["handle"], user["opted_out"]) == ("", None, 1)


async def test_forget_removes_legacy_edit_rows_without_owner(repo, db, make_message) -> None:
    """Rows written before the owner column existed are matched by message."""
    await repo.insert_many([make_message(message_id=1, user_id=1)])
    await db.execute(
        """
        INSERT INTO message_edits (chat_id, message_id, old_text, new_text, edited_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (-100, 1, "viejo", "nuevo", "2026-06-01T10:00:00.000Z"),
    )
    await PrivacyRepository(db).forget_user([-100], 1, now=datetime.now(UTC))
    assert await db.scalar("SELECT COUNT(*) FROM message_edits") == 0


async def test_edit_rows_carry_owner_and_date(repo, db, make_message) -> None:
    await repo.insert_many([make_message(message_id=1, user_id=7, text="hola")])
    await repo.apply_edit(-100, 1, "adios", datetime(2026, 6, 1, 11, tzinfo=UTC))

    row = await db.fetchone("SELECT user_id, local_date FROM message_edits")
    assert row is not None
    assert row["user_id"] == 7
    assert row["local_date"] == "2026-06-01"


async def test_purge_before_removes_messages_and_edits(repo, db, make_message) -> None:
    old = datetime(2026, 5, 1, 10, tzinfo=UTC)
    recent = datetime(2026, 6, 1, 10, tzinfo=UTC)
    await repo.insert_many(
        [
            make_message(message_id=1, ts_utc=old),
            make_message(message_id=2, ts_utc=recent),
        ]
    )
    await repo.apply_edit(-100, 1, "editado", old)

    deleted = await PrivacyRepository(db).retention(
        message_cutoff=date(2026, 6, 1),
        ledger_cutoff=date(2026, 6, 1),
        stats_cutoff=None,
    )

    assert (deleted["messages"], deleted["message_edits"]) == (1, 1)
    assert await repo.count(-100) == 1
    assert await db.scalar("SELECT COUNT(*) FROM message_edits") == 0


async def test_leaderboard_uses_the_latest_username(repo, make_message) -> None:
    await repo.insert_many(
        [
            make_message(
                message_id=1,
                user_id=3,
                username="NombreViejo",
                ts_utc=datetime(2026, 6, 1, 10, tzinfo=UTC),
            ),
            make_message(
                message_id=2,
                user_id=3,
                username="NombreNuevo",
                ts_utc=datetime(2026, 6, 1, 12, tzinfo=UTC),
            ),
        ]
    )
    rows = await repo.counts_by_user(-100, date(2026, 6, 1), date(2026, 6, 1))
    assert [(row.username, row.count) for row in rows] == [("NombreNuevo", 2)]


async def test_resolve_is_case_insensitive_for_accents(db) -> None:
    users = UserRepository(db)
    await users.touch(-100, 1, "JOSÉ", "JOSÉ", datetime(2026, 6, 1, tzinfo=UTC))

    assert await users.resolve(-100, "@josé") == (1, "JOSÉ")
    assert await users.resolve(-100, "josÉ") == (1, "JOSÉ")
    assert await users.resolve(-100, "nadie") is None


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
    await jobs.mark_done("daily_report", day, now)

    assert await jobs.try_acquire("daily_report", date(2026, 6, 2), now) is True
    await jobs.mark_done("daily_report", date(2026, 6, 2), now)
    assert await jobs.last_run("daily_report") == date(2026, 6, 2)


async def test_releasing_a_claim_allows_a_retry(db) -> None:
    jobs = JobRunRepository(db)
    now = datetime(2026, 6, 1, 23, 59, tzinfo=UTC)
    day = date(2026, 6, 1)

    assert await jobs.try_acquire("daily_report", day, now) is True
    await jobs.release("daily_report", day)
    assert await jobs.last_run("daily_report") is None
    # The retry is accepted, which is the point: a failed send must not be
    # recorded as a delivered report.
    assert await jobs.try_acquire("daily_report", day, now) is True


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


async def test_database_and_sidecars_are_owner_only(tmp_path) -> None:
    path = tmp_path / "nested" / "private.db"
    database = Database(path, readers=1)
    await database.connect()
    try:
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        for suffix in ("-wal", "-shm"):
            sidecar = path.with_name(path.name + suffix)
            assert sidecar.exists(), f"{suffix} sidecar missing"
            assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600
    finally:
        await database.close()


async def test_backup_is_atomic_and_leaves_no_temp_file(db, repo, make_message, tmp_path) -> None:
    await repo.insert_many([make_message(message_id=1)])
    destination = tmp_path / "backups" / "statisbot-2026-06-01.db"

    await db.backup_to(destination)

    assert [path.name for path in destination.parent.iterdir()] == [destination.name]
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600


async def test_forget_removes_orphaned_edits_without_owner_or_date(repo, db, make_message) -> None:
    await repo.insert_many([make_message(message_id=1, user_id=1)])
    await repo.apply_edit(-100, 1, "editado", datetime(2026, 6, 1, 11, tzinfo=UTC))
    await db.execute(
        """
        INSERT INTO message_edits (chat_id, message_id, old_text, new_text, edited_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (-100, 99, "viejo", "nuevo", "2026-06-01T10:00:00.000Z"),
    )
    assert await db.scalar("SELECT COUNT(*) FROM message_edits") == 2

    await PrivacyRepository(db).forget_user([-100], 1, now=datetime.now(UTC))

    assert await db.scalar("SELECT COUNT(*) FROM message_edits") == 0


async def test_forget_leaves_a_minimal_tombstone(db, repo, make_message) -> None:
    users = UserRepository(db)
    await users.touch(-100, 1, "pablo", "pablo", datetime(2026, 5, 1, tzinfo=UTC))
    await repo.insert_many([make_message(message_id=1, user_id=1)])

    before = iso_utc(datetime.now(UTC))
    await PrivacyRepository(db).forget_user([-100], 1, now=datetime.now(UTC))
    after = iso_utc(datetime.now(UTC))

    row = await db.fetchone(
        """
        SELECT username, handle, opted_out, first_seen, last_seen
        FROM users WHERE chat_id = ? AND user_id = ?
        """,
        (-100, 1),
    )
    assert row is not None
    assert (row["username"], row["handle"], row["opted_out"]) == ("", None, 1)
    assert row["first_seen"] == row["last_seen"]
    assert before <= row["first_seen"] <= after


async def test_timezone_change_recomputes_local_fields(tmp_path, make_message) -> None:
    path = tmp_path / "tz.db"
    instant = datetime(2026, 6, 1, 23, 30, tzinfo=UTC)

    # 23:30 UTC is already the next day in Madrid (CEST, UTC+2).
    madrid = AppContext.build(settings("Europe/Madrid"), db=Database(path, readers=1))
    await madrid.start()
    await madrid.messages.insert_many([make_message(message_id=1, ts_utc=instant)])
    await madrid.stop()

    utc = AppContext.build(settings("UTC"), db=Database(path, readers=1))
    await utc.start()
    try:
        row = await utc.db.fetchone(
            "SELECT local_date, local_hour FROM messages WHERE message_id = 1"
        )
        assert row is not None
        assert (row["local_date"], row["local_hour"]) == ("2026-06-01", 23)
        assert await utc.db.scalar("SELECT value FROM app_meta WHERE key = 'tz'") == "UTC"
    finally:
        await utc.stop()


async def test_timezone_is_recorded_on_the_first_start(tmp_path, make_message) -> None:
    app = AppContext.build(settings("Europe/Madrid"), db=Database(tmp_path / "tz.db", readers=1))
    await app.start()
    try:
        assert await app.db.scalar("SELECT value FROM app_meta WHERE key = 'tz'") == "Europe/Madrid"
    finally:
        await app.stop()


async def test_database_refuses_to_chmod_a_system_directory() -> None:
    # A db_path directly under /tmp must not lock down /tmp for everyone.
    db = Database("/tmp/statisbot-guard.db", readers=1)
    with pytest.raises(RuntimeError, match="system directory"):
        await db.connect()
