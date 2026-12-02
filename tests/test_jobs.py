"""Scheduled reports: delivery state, catch-up and maintenance jobs."""

from __future__ import annotations

import stat
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.domain.time import iso_utc
from statisbot.handlers.jobs import JobRunner, rotate_backups

CHAT_ID = -100
MADRID = ZoneInfo("Europe/Madrid")

# 2026-06-01 is a Monday.
MONDAY = date(2026, 6, 1)
WEDNESDAY = date(2026, 6, 3)


def settings(retention_days: int = 30, db_path: Path | None = None) -> Settings:
    app: dict = {"retention_days": retention_days}
    if db_path is not None:
        app["db_path"] = db_path
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app=app,
    )


class FixedClock:
    """ChatClock with a frozen date, so a test can sit on any weekday."""

    def __init__(self, day: date) -> None:
        self.day = day

    def now(self) -> datetime:
        return datetime.combine(self.day, time(0, 0, 5), tzinfo=MADRID).astimezone(UTC)

    def today(self) -> date:
        return self.day

    def week_start(self, day: date) -> date:
        return day - timedelta(days=day.weekday())

    def local_parts(self, ts_utc: datetime) -> tuple[date, int]:
        local = ts_utc.astimezone(MADRID)
        return local.date(), local.hour


class FakeBot:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: object) -> None:
        if self.fail:
            raise RuntimeError("telegram is down")
        self.sent.append((chat_id, text))


def local_instant(day: date, hour: int, minute: int, second: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute, second), tzinfo=MADRID).astimezone(UTC)


def build_runner(day: date, db, *, fail: bool = False):
    app = AppContext.build(settings(), db=db)
    app.clock = FixedClock(day)  # type: ignore[assignment]
    bot = FakeBot(fail=fail)
    return JobRunner(app), app, SimpleNamespace(bot=bot), bot


async def test_retention_deletes_only_old_data(db, make_message) -> None:
    app = AppContext.build(settings(retention_days=30), db=db)
    today = app.clock.today()
    old = datetime.combine(today - timedelta(days=60), datetime.min.time(), tzinfo=UTC)
    recent = datetime.combine(today - timedelta(days=1), datetime.min.time(), tzinfo=UTC)
    await app.messages.insert_many(
        [
            make_message(message_id=1, ts_utc=old),
            make_message(message_id=2, ts_utc=recent),
        ]
    )
    await app.messages.apply_edit(CHAT_ID, 1, "editado", old)

    await JobRunner(app).retention(SimpleNamespace())

    assert await app.messages.count(CHAT_ID) == 1
    assert await db.scalar("SELECT COUNT(*) FROM message_edits") == 0


async def test_retention_zero_days_removes_everything_before_today(db, make_message) -> None:
    app = AppContext.build(settings(retention_days=0), db=db)
    yesterday = datetime.combine(
        app.clock.today() - timedelta(days=1), datetime.min.time(), tzinfo=UTC
    )
    await app.messages.insert_many([make_message(message_id=1, ts_utc=yesterday)])

    await JobRunner(app).retention(SimpleNamespace())

    assert await app.messages.count(CHAT_ID) == 0


def test_rotate_backups_keeps_the_newest(tmp_path: Path) -> None:
    for day in range(1, 6):
        (tmp_path / f"statisbot-2026-01-{day:02d}.db").write_text("x")

    removed = rotate_backups(tmp_path, keep=3)

    assert removed == 2
    remaining = sorted(path.name for path in tmp_path.glob("statisbot-*.db"))
    assert remaining == [
        "statisbot-2026-01-03.db",
        "statisbot-2026-01-04.db",
        "statisbot-2026-01-05.db",
    ]


def test_rotate_backups_rejects_zero(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="at least 1"):
        rotate_backups(tmp_path, keep=0)


def test_rotate_backups_ignores_an_interrupted_temp_file(tmp_path: Path) -> None:
    (tmp_path / "statisbot-2026-01-01.db").write_text("x")
    (tmp_path / "statisbot-2026-01-02.db.tmp").write_text("half written")

    assert rotate_backups(tmp_path, keep=1) == 0
    assert (tmp_path / "statisbot-2026-01-02.db.tmp").exists()


def test_rotate_backups_ignores_pre_migration_snapshots(tmp_path: Path) -> None:
    (tmp_path / "statisbot-2026-01-01.db").write_text("daily")
    safety = tmp_path / "statisbot-pre-v3-20260101T000000Z.db"
    safety.write_text("safety")

    assert rotate_backups(tmp_path, keep=1) == 0
    assert safety.exists()


async def test_retention_keeps_pre_migration_snapshots_separate(db, tmp_path: Path) -> None:
    app = AppContext.build(settings(retention_days=30, db_path=tmp_path / "live.db"), db=db)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    old = app.clock.today() - timedelta(days=60)

    (backup_dir / f"statisbot-{old.isoformat()}.db").write_text("daily")
    for stamp in ("20260101T000000Z", "20260201T000000Z", "20260301T000000Z"):
        (backup_dir / f"statisbot-pre-v3-{stamp}.db").write_text("safety")

    await JobRunner(app).retention(SimpleNamespace())

    # The old daily snapshot is expired, but pre-migration copies are not
    # daily snapshots and are pruned by version, keeping the newest two.
    assert not (backup_dir / f"statisbot-{old.isoformat()}.db").exists()
    remaining = sorted(path.name for path in backup_dir.glob("statisbot-pre-v3-*.db"))
    assert remaining == [
        "statisbot-pre-v3-20260201T000000Z.db",
        "statisbot-pre-v3-20260301T000000Z.db",
    ]


async def test_backup_writes_a_file(db, make_message, tmp_path: Path) -> None:
    app = AppContext.build(settings(db_path=tmp_path / "live.db"), db=db)
    await app.messages.insert_many([make_message(message_id=1)])

    await JobRunner(app).backup(SimpleNamespace())

    backups = list((tmp_path / "backups").glob("statisbot-*.db"))
    assert len(backups) == 1
    assert backups[0].stat().st_size > 0
    assert stat.S_IMODE(backups[0].stat().st_mode) == 0o600


async def test_retention_prunes_backups_older_than_the_window(db, tmp_path: Path) -> None:
    app = AppContext.build(settings(retention_days=30, db_path=tmp_path / "live.db"), db=db)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    old = app.clock.today() - timedelta(days=60)
    recent = app.clock.today() - timedelta(days=1)
    (backup_dir / f"statisbot-{old.isoformat()}.db").write_text("x")
    (backup_dir / f"statisbot-{recent.isoformat()}.db").write_text("x")
    (backup_dir / f"statisbot-{old.isoformat()}.db.tmp").write_text("x")

    await JobRunner(app).retention(SimpleNamespace())

    remaining = sorted(path.name for path in backup_dir.glob("statisbot-*.db"))
    assert remaining == [f"statisbot-{recent.isoformat()}.db"]
    # An interrupted atomic backup is not a snapshot and must not be pruned.
    assert (backup_dir / f"statisbot-{old.isoformat()}.db.tmp").exists()


async def test_retention_keeps_user_names_for_durable_progression(db) -> None:
    """Names are the render-time lookup for progression that outlives messages."""
    app = AppContext.build(settings(retention_days=30), db=db)
    today = app.clock.today()
    old = datetime.combine(today - timedelta(days=60), time.min, tzinfo=UTC)
    recent = datetime.combine(today - timedelta(days=1), time.min, tzinfo=UTC)

    await app.users.touch(CHAT_ID, 1, "viejo", None, old)
    await app.users.touch(CHAT_ID, 2, "reciente", None, recent)
    await app.users.touch(CHAT_ID, 3, "olvidado", None, recent)
    await db.execute(
        "UPDATE users SET opted_out = 1, last_seen = ? WHERE chat_id = ? AND user_id = ?",
        (iso_utc(old), CHAT_ID, 3),
    )

    await JobRunner(app).retention(SimpleNamespace())

    # Progression is durable, so a name must remain resolvable even after the
    # user's messages have expired. /forget still anonymises the tombstone.
    rows = await db.fetchall("SELECT user_id FROM users ORDER BY user_id")
    assert [row["user_id"] for row in rows] == [1, 2, 3]


async def test_retention_prunes_llm_usage_and_job_runs(db) -> None:
    app = AppContext.build(settings(retention_days=30), db=db)
    today = app.clock.today()
    # The ledger floor is 90 days even when message retention is shorter.
    old = datetime.combine(today - timedelta(days=120), time.min, tzinfo=UTC)
    recent = datetime.combine(today - timedelta(days=1), time.min, tzinfo=UTC)

    for stamp, cost in ((old, 0.01), (recent, 0.02)):
        await db.execute(
            """
            INSERT INTO llm_usage (
                chat_id, role, model, prompt_tokens, completion_tokens, cost_usd, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (CHAT_ID, "fast", "test/model", 1, 2, cost, iso_utc(stamp)),
        )
    old_day = today - timedelta(days=120)
    recent_day = today - timedelta(days=1)
    assert await app.jobs.try_acquire("daily:old", old_day, old)
    assert await app.jobs.try_acquire("daily:recent", recent_day, recent)
    await app.jobs.mark_done("daily:recent", recent_day, recent)

    await JobRunner(app).retention(SimpleNamespace())

    assert await db.scalar("SELECT COUNT(*) FROM llm_usage") == 1
    assert await db.scalar("SELECT cost_usd FROM llm_usage") == 0.02
    assert await db.scalar("SELECT COUNT(*) FROM job_runs") == 1
    assert await app.jobs.last_run("daily:old") is None
    assert await app.jobs.last_run("daily:recent") == recent_day


async def test_retention_zero_days_keeps_current_ledgers(db) -> None:
    """Message retention must not wipe the budget ledger or yesterday's claim."""
    app = AppContext.build(settings(retention_days=0), db=db)
    today = app.clock.today()
    now = app.clock.now()

    await db.execute(
        """
        INSERT INTO llm_usage (
            chat_id, role, model, prompt_tokens, completion_tokens, cost_usd, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (CHAT_ID, "fast", "test/model", 1, 2, 0.02, iso_utc(now)),
    )
    recent_day = today - timedelta(days=1)
    assert await app.jobs.try_acquire("daily:recent", recent_day, now)
    await app.jobs.mark_done("daily:recent", recent_day, now)

    old = datetime.combine(today - timedelta(days=120), time.min, tzinfo=UTC)
    old_day = today - timedelta(days=120)
    await db.execute(
        """
        INSERT INTO llm_usage (
            chat_id, role, model, prompt_tokens, completion_tokens, cost_usd, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (CHAT_ID, "fast", "test/model", 1, 2, 0.01, iso_utc(old)),
    )
    assert await app.jobs.try_acquire("daily:old", old_day, old)
    await app.jobs.mark_done("daily:old", old_day, old)

    await JobRunner(app).retention(SimpleNamespace())

    assert await db.scalar("SELECT COUNT(*) FROM llm_usage") == 1
    assert await app.jobs.last_run("daily:recent") == recent_day
    assert await app.jobs.last_run("daily:old") is None


async def test_retention_completes_when_vacuum_fails(db, monkeypatch) -> None:
    app = AppContext.build(settings(retention_days=30), db=db)

    async def vacuum_fails() -> bool:
        return False

    monkeypatch.setattr(db, "vacuum", vacuum_fails)

    await JobRunner(app).retention(SimpleNamespace())


# -- delivery state ------------------------------------------------------


async def test_last_run_only_counts_delivered_runs(db) -> None:
    app = AppContext.build(settings(), db=db)
    today = date(2026, 6, 1)
    now = datetime(2026, 6, 1, 12, tzinfo=UTC)

    assert await app.jobs.try_acquire("daily:1", today, now)
    assert not await app.jobs.try_acquire("daily:1", today, now)
    assert await app.jobs.last_run("daily:1") is None

    await app.jobs.mark_done("daily:1", today, now)
    assert await app.jobs.last_run("daily:1") == today


async def test_reset_claims_drops_claimed_rows_only(db) -> None:
    app = AppContext.build(settings(), db=db)
    today = date(2026, 6, 1)
    now = datetime(2026, 6, 1, 12, tzinfo=UTC)
    await app.jobs.try_acquire("daily:claimed", today, now)
    await app.jobs.try_acquire("daily:done", today, now)
    await app.jobs.mark_done("daily:done", today, now)

    assert await app.jobs.reset_claims() == 1
    assert await app.jobs.last_run("daily:claimed") is None
    assert await app.jobs.last_run("daily:done") == today


# -- catch-up ------------------------------------------------------------


async def test_catch_up_retries_a_claim_left_by_a_crash(db, make_message) -> None:
    runner, app, context, bot = build_runner(WEDNESDAY, db)
    yesterday = WEDNESDAY - timedelta(days=1)
    await app.messages.insert_many(
        [make_message(message_id=1, ts_utc=local_instant(yesterday, 12, 0))]
    )

    key = f"daily:{CHAT_ID}"
    assert await app.jobs.try_acquire(key, yesterday, app.clock.now())
    # Crash before mark_done; startup then clears the stale claim.
    await app.jobs.reset_claims()

    await runner.catch_up(context)

    assert len(bot.sent) == 1
    assert await app.jobs.last_run(key) == yesterday


async def test_failed_send_releases_the_claim(db) -> None:
    runner, app, context, bot = build_runner(WEDNESDAY, db, fail=True)

    await runner.catch_up(context)

    assert bot.sent == []
    assert await app.jobs.last_run(f"daily:{CHAT_ID}") is None
    # Quests post nothing, so their silent catch-up is the only completed run.
    assert await db.scalar("SELECT COUNT(*) FROM job_runs WHERE job_name NOT LIKE 'quests:%'") == 0


async def test_catch_up_sends_yesterday_exactly_once(db, make_message) -> None:
    runner, app, context, bot = build_runner(WEDNESDAY, db)

    await runner.catch_up(context)
    await runner.catch_up(context)

    assert len(bot.sent) == 1
    assert bot.sent[0][0] == CHAT_ID
    assert await app.jobs.last_run(f"daily:{CHAT_ID}") == WEDNESDAY - timedelta(days=1)


async def test_catch_up_on_monday_sends_last_weeks_report(db) -> None:
    runner, app, context, bot = build_runner(MONDAY, db)

    await runner.catch_up(context)
    await runner.catch_up(context)

    # One daily (Sunday) and one weekly (the Monday-Sunday week before it).
    assert len(bot.sent) == 2
    assert await app.jobs.last_run(f"weekly:{CHAT_ID}") == MONDAY - timedelta(days=7)


async def test_catch_up_on_tuesday_sends_the_week_that_ended_sunday(db) -> None:
    tuesday = MONDAY + timedelta(days=1)
    runner, app, context, _bot = build_runner(tuesday, db)

    await runner.catch_up(context)

    # Regression: week_start(yesterday) on Tuesday is the current Monday, not
    # the Monday-Sunday week that actually ended two days ago.
    assert await app.jobs.last_run(f"weekly:{CHAT_ID}") == MONDAY - timedelta(days=7)


async def test_catch_up_on_wednesday_does_not_send_the_old_week(db) -> None:
    runner, _app, context, bot = build_runner(WEDNESDAY, db)

    await runner.catch_up(context)

    assert len(bot.sent) == 1
    assert await db.scalar("SELECT COUNT(*) FROM job_runs WHERE job_name LIKE 'weekly:%'") == 0


async def test_daily_report_includes_the_last_minute_of_the_day(db, make_message) -> None:
    # 23:59:30 local. The bot wakes at 00:00:05 the next day and must still
    # count it in the previous day's report.
    runner, app, context, bot = build_runner(WEDNESDAY, db)
    tuesday = WEDNESDAY - timedelta(days=1)
    await app.messages.insert_many(
        [make_message(message_id=1, ts_utc=local_instant(tuesday, 23, 59, 30))]
    )

    await runner.catch_up(context)

    assert len(bot.sent) == 1
    text = bot.sent[0][1]
    assert "1 mensaje" in text
    assert "Hoy no ha hablado" not in text
    assert await app.jobs.last_run(f"daily:{CHAT_ID}") == tuesday
