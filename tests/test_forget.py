"""/forget must delete data physically, not just hide it.

Deleting rows is not enough: SQLite keeps the old page images in free pages,
and the backup rotation keeps up to 14 plaintext snapshots. These tests look at
the bytes on disk and at the backup directory.
"""

from __future__ import annotations

import stat
from datetime import UTC, date, datetime
from pathlib import Path

from statisbot.db.connection import Database
from statisbot.db.repositories import MessageRepository
from statisbot.services.backups import prune_expired_backups, scrub_user_from_backups

CHAT_ID = -100
SECRET = "ultra-secreto-3f9a2b"


def _db_bytes(path: Path) -> bytes:
    """Main database plus any WAL sidecars, since content may live in either."""
    data = path.read_bytes()
    for suffix in ("-wal", "-shm"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists():
            data += sidecar.read_bytes()
    return data


async def test_forget_removes_text_from_disk(tmp_path: Path, make_message) -> None:
    path = tmp_path / "live.db"
    database = Database(path, readers=1)
    await database.connect()
    try:
        repo = MessageRepository(database)
        await repo.insert_many(
            [
                make_message(message_id=1, user_id=1, text=SECRET),
                make_message(message_id=2, user_id=2, text="otra cosa"),
            ]
        )
        await repo.apply_edit(
            CHAT_ID,
            1,
            f"{SECRET} editado",
            datetime(2026, 6, 1, 13, tzinfo=UTC),
        )
        assert SECRET.encode() in _db_bytes(path)

        removed = await repo.forget_user([CHAT_ID], 1)
        await database.vacuum()

        assert removed == 1
        assert await repo.count(CHAT_ID) == 1
        assert await database.scalar("SELECT COUNT(*) FROM message_edits") == 0

        user = await database.fetchone(
            "SELECT username, handle, opted_out FROM users WHERE chat_id = ? AND user_id = ?",
            (CHAT_ID, 1),
        )
        assert user is not None
        assert (user["username"], user["handle"], user["opted_out"]) == ("", None, 1)
    finally:
        await database.close()

    assert SECRET.encode() not in _db_bytes(path)


async def test_forget_scrubs_every_backup(tmp_path: Path, make_message) -> None:
    path = tmp_path / "live.db"
    backup_dir = tmp_path / "backups"
    database = Database(path, readers=1)
    await database.connect()
    try:
        repo = MessageRepository(database)
        await repo.insert_many([make_message(message_id=1, user_id=1, text=SECRET)])

        backup = backup_dir / "statisbot-2026-06-01.db"
        await database.backup_to(backup)
        assert SECRET.encode() in _db_bytes(backup)
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600

        await repo.forget_user([CHAT_ID], 1)
        await database.vacuum()

        assert await scrub_user_from_backups(backup_dir, [CHAT_ID], 1) == 1
    finally:
        await database.close()

    assert SECRET.encode() not in _db_bytes(backup)
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600


async def test_scrub_skips_a_corrupt_backup(tmp_path: Path) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    (backup_dir / "statisbot-2026-01-01.db").write_bytes(b"not a database")

    assert await scrub_user_from_backups(backup_dir, [CHAT_ID], 1) == 0
    assert (backup_dir / "statisbot-2026-01-01.db").exists()


def test_prune_expired_backups_keeps_recent_files(tmp_path: Path) -> None:
    for name in (
        "statisbot-2026-01-01.db",
        "statisbot-2026-03-01.db",
        "statisbot-2026-05-01.db",
        "statisbot-2026-06-01.db",
        "otra-cosa.db",
        "statisbot-no-es-una-fecha.db",
    ):
        (tmp_path / name).write_text("x")

    removed = prune_expired_backups(tmp_path, date(2026, 5, 1))

    assert removed == 2
    remaining = sorted(path.name for path in tmp_path.iterdir())
    assert remaining == [
        "otra-cosa.db",
        "statisbot-2026-05-01.db",
        "statisbot-2026-06-01.db",
        "statisbot-no-es-una-fecha.db",
    ]


async def test_forget_user_covers_every_allowed_chat(db, make_message) -> None:
    repo = MessageRepository(db)
    await repo.insert_many(
        [
            make_message(chat_id=-100, message_id=1, user_id=1),
            make_message(chat_id=-100, message_id=2, user_id=2),
            make_message(chat_id=-200, message_id=1, user_id=1),
        ]
    )

    removed = await repo.forget_user([-200, -100], 1)

    assert removed == 2
    assert await db.scalar("SELECT COUNT(*) FROM messages") == 1
    rows = await db.fetchall(
        "SELECT chat_id FROM users WHERE user_id = 1 ORDER BY chat_id",
    )
    assert [row["chat_id"] for row in rows] == [-200, -100]
