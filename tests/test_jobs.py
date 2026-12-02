"""Maintenance jobs: retention and backup rotation."""

from __future__ import annotations

import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.handlers.jobs import JobRunner, rotate_backups

CHAT_ID = -100


def settings(retention_days: int = 30, db_path: Path | None = None) -> Settings:
    app: dict = {"retention_days": retention_days}
    if db_path is not None:
        app["db_path"] = db_path
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app=app,
    )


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

    await JobRunner(app).retention(SimpleNamespace())

    remaining = sorted(path.name for path in backup_dir.glob("statisbot-*.db"))
    assert remaining == [f"statisbot-{recent.isoformat()}.db"]
