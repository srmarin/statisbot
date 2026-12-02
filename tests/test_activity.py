"""Durable activity ledger, rollup and their privacy behaviour."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.activity import ActivityRepository
from statisbot.db.connection import Database
from statisbot.db.privacy import PrivacyRepository
from statisbot.db.repositories import MessageRepository, PrefsRepository
from statisbot.domain.activity import Activity, response_bucket
from statisbot.domain.time import ChatClock

CHAT_ID = -100
MADRID = ChatClock("Europe/Madrid")
DAY = date(2026, 6, 1)


def settings(tmp_path: Path, **app: object) -> Settings:
    values = {"db_path": tmp_path / "live.db", **app}
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app=values,
    )


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 6, 1, hour, minute, tzinfo=UTC)


def test_response_bucket_boundaries() -> None:
    assert response_bucket(0) == "rt_lt_1m"
    assert response_bucket(59) == "rt_lt_1m"
    assert response_bucket(60) == "rt_lt_5m"
    assert response_bucket(299) == "rt_lt_5m"
    assert response_bucket(300) == "rt_lt_15m"
    assert response_bucket(900) == "rt_lt_1h"
    assert response_bucket(3_600) == "rt_lt_6h"
    assert response_bucket(21_600) == "rt_lt_24h"
    assert response_bucket(86_400) == "rt_gte_24h"


def test_activity_merge_is_additive() -> None:
    left = Activity(
        messages=2,
        response_count=1,
        response_seconds=30,
        rt_lt_1m=1,
        first_ts_utc=at(10),
    )
    right = Activity(
        messages=1,
        response_count=1,
        response_seconds=120,
        rt_lt_5m=1,
        last_ts_utc=at(12),
    )

    merged = left.merge(right)

    assert merged.messages == 3
    assert merged.response_count == 2
    assert merged.mean_response_seconds == 75
    assert merged.median_response_seconds == 60
    assert merged.first_ts_utc == at(10)
    assert merged.last_ts_utc == at(12)


async def test_ingest_records_one_event_and_one_rollup_row(db, make_message) -> None:
    activity = ActivityRepository(db)
    repo = MessageRepository(db, activity)
    message = make_message(message_id=1, ts_utc=at(10))

    await repo.insert_many([message])
    await repo.insert_many([message])

    assert await activity.count_events(CHAT_ID) == 1
    rows = await activity.for_day(CHAT_ID, DAY)
    assert len(rows) == 1
    assert rows[0].activity.messages == 1


async def test_reply_credits_target_and_response_bucket(db, make_message) -> None:
    activity = ActivityRepository(db)
    repo = MessageRepository(db, activity)

    await repo.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=at(10)),
            make_message(message_id=2, user_id=2, ts_utc=at(10, 2), reply_to=1),
        ]
    )

    by_user = {row.user_id: row.activity for row in await activity.for_day(CHAT_ID, DAY)}
    assert by_user[1].replies_received == 1
    assert by_user[1].response_count == 1
    assert by_user[1].rt_lt_5m == 1
    assert by_user[2].replies_given == 1


async def test_self_reply_is_not_a_reply_for_scoring(db, make_message) -> None:
    activity = ActivityRepository(db)
    repo = MessageRepository(db, activity)

    await repo.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=at(10)),
            make_message(message_id=2, user_id=1, ts_utc=at(10, 1), reply_to=1),
        ]
    )

    row = (await activity.for_day(CHAT_ID, DAY))[0].activity
    assert row.messages == 2
    assert row.replies_given == 0
    assert row.replies_received == 0
    assert row.response_count == 0


async def test_cross_chat_reply_does_not_credit_the_target(db, make_message) -> None:
    activity = ActivityRepository(db)
    repo = MessageRepository(db, activity)

    await repo.insert_many(
        [
            make_message(chat_id=-200, message_id=1, user_id=1, ts_utc=at(10)),
            make_message(
                chat_id=CHAT_ID,
                message_id=2,
                user_id=2,
                ts_utc=at(10, 2),
                reply_to=1,
                reply_to_chat_id=-200,
            ),
        ]
    )

    by_user = {row.user_id: row.activity for row in await activity.for_day(CHAT_ID, DAY)}
    assert by_user[2].messages == 1
    assert by_user[2].replies_given == 0

    target_rows = {row.user_id: row.activity for row in await activity.for_day(-200, DAY)}
    assert target_rows[1].messages == 1
    assert target_rows[1].replies_received == 0


async def test_progression_opt_out_stops_events_and_target_credit(db, make_message) -> None:
    prefs = PrefsRepository(db)
    activity = ActivityRepository(db)
    repo = MessageRepository(db, activity)
    await prefs.set(CHAT_ID, 1, "progression", "off", at(9))

    await repo.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=at(10)),
            make_message(message_id=2, user_id=2, ts_utc=at(10, 2), reply_to=1),
        ]
    )

    assert await activity.count_events(CHAT_ID) == 1
    rows = await activity.for_day(CHAT_ID, DAY)
    assert [row.user_id for row in rows] == [2]
    assert rows[0].activity.replies_given == 0


async def test_backfill_matches_incremental_rollup(db, make_message) -> None:
    activity = ActivityRepository(db)
    repo = MessageRepository(db, activity)
    await repo.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=at(10)),
            make_message(message_id=2, user_id=2, ts_utc=at(10, 2), reply_to=1),
        ]
    )
    before = [(row.user_id, row.activity) for row in await activity.for_day(CHAT_ID, DAY)]

    # Simulate a database that predates the ledger but has the messages.
    await db.execute("DELETE FROM activity_events")
    await db.execute("DELETE FROM member_daily_activity")
    await db.execute("DELETE FROM app_meta WHERE key = 'activity_events_version'")
    await db.execute("DELETE FROM app_meta WHERE key = 'activity_rollup_version'")

    assert await activity.backfill_events() == 2
    assert await activity.rebuild(MADRID) == 2

    after = [(row.user_id, row.activity) for row in await activity.for_day(CHAT_ID, DAY)]
    assert after == before


async def test_timezone_change_rebuilds_rollup_without_messages(
    tmp_path: Path,
    make_message,
) -> None:
    path = tmp_path / "live.db"
    madrid = AppContext.build(settings(tmp_path, tz="Europe/Madrid"))
    await madrid.start()
    try:
        # 23:30 UTC is already the next local day in Madrid.
        await madrid.messages.insert_many(
            [make_message(message_id=1, ts_utc=datetime(2026, 6, 1, 23, 30, tzinfo=UTC))]
        )
    finally:
        await madrid.stop()

    # The text is gone; only the event ledger remains.
    database = Database(path, readers=1)
    await database.connect()
    try:
        await database.execute("DELETE FROM messages")
    finally:
        await database.close()

    utc = AppContext.build(settings(tmp_path, tz="UTC"))
    await utc.start()
    try:
        assert await utc.activity.for_day(CHAT_ID, date(2026, 6, 1)) != ()
        assert await utc.activity.for_day(CHAT_ID, date(2026, 6, 2)) == ()
    finally:
        await utc.stop()


async def test_stats_retention_is_independent_of_message_retention(
    db, make_message, tmp_path: Path
) -> None:
    app = AppContext.build(
        settings(tmp_path, retention_days=365, stats_retention_days=1),
        db=db,
    )
    old = datetime(2026, 5, 1, 10, tzinfo=UTC)
    await app.messages.insert_many([make_message(message_id=1, ts_utc=old)])

    await app.privacy.retention()

    assert await db.scalar("SELECT COUNT(*) FROM messages") == 1
    assert await db.scalar("SELECT COUNT(*) FROM activity_events") == 0
    assert await db.scalar("SELECT COUNT(*) FROM member_daily_activity") == 0


async def test_forget_deletes_activity_and_rebuilds_other_rollups(
    db, make_message, tmp_path: Path
) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    await app.messages.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=at(10)),
            make_message(message_id=2, user_id=2, ts_utc=at(10, 2), reply_to=1),
        ]
    )

    report = await app.privacy.forget_user([CHAT_ID], 1)

    assert report.messages == 1
    assert await db.scalar("SELECT COUNT(*) FROM activity_events WHERE user_id = 1") == 0
    row = await db.fetchone("SELECT reply_to_user_id FROM activity_events WHERE user_id = 2")
    assert row is not None
    assert row["reply_to_user_id"] is None

    by_user = {row.user_id: row.activity for row in await app.activity.for_day(CHAT_ID, DAY)}
    assert 1 not in by_user
    assert by_user[2].messages == 1
    assert by_user[2].replies_given == 0


async def test_privacy_changes_mark_the_rollup_dirty_for_crash_recovery(
    db,
    make_message,
    tmp_path: Path,
) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    await app.messages.insert_many([make_message(message_id=1, user_id=1)])

    await PrivacyRepository(db).forget_user([CHAT_ID], 1, now=app.clock.now())

    # The service rebuilds immediately, but a crash before that must leave a
    # marker that startup can see.
    assert (
        await db.scalar("SELECT value FROM app_meta WHERE key = 'activity_rollup_version'") is None
    )
    await app.activity.ensure_ready(app.clock)
    assert (
        await db.scalar("SELECT value FROM app_meta WHERE key = 'activity_rollup_version'") == "1"
    )
