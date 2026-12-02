"""/forget must delete data physically, not just hide it.

Deleting rows is not enough: SQLite keeps the old page images in free pages,
and the backup rotation keeps up to 14 plaintext snapshots. These tests look at
the bytes on disk and at the backup directory.
"""

from __future__ import annotations

import stat
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import aiosqlite

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.connection import Database
from statisbot.db.privacy import PrivacyRepository
from statisbot.db.repositories import MessageRepository, PrefsRepository
from statisbot.handlers.privacy import PrivacyHandlers
from statisbot.rendering.reports import forget_text
from statisbot.services.backups import prune_expired_backups, scrub_user_from_backups

CHAT_ID = -100
SECRET = "ultra-secreto-3f9a2b"


def settings(tmp_path: Path) -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app={"db_path": tmp_path / "live.db"},
    )


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.reply_markup = None

    async def reply_text(self, text: str, reply_markup=None, **kwargs: object) -> None:
        self.texts.append(text)
        self.reply_markup = reply_markup


class FakeQuery:
    def __init__(self, data: str) -> None:
        self.data = data
        self.answers: list[tuple[str, bool]] = []
        self.edited: list[str] = []

    async def answer(self, text: str = "", show_alert: bool = False) -> None:
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text: str, **kwargs: object) -> None:
        self.edited.append(text)


def fake_update(user_id: int, query: FakeQuery | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        callback_query=query,
        effective_chat=SimpleNamespace(id=CHAT_ID),
        effective_user=SimpleNamespace(id=user_id),
        effective_message=FakeMessage(),
    )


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

        removed = await PrivacyRepository(database).forget_user([CHAT_ID], 1, now=datetime.now(UTC))
        await database.vacuum()

        assert removed["messages"] == 1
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

        await PrivacyRepository(database).forget_user([CHAT_ID], 1, now=datetime.now(UTC))
        await database.vacuum()

        scrub = await scrub_user_from_backups(backup_dir, [CHAT_ID], 1)
        assert (scrub.scrubbed, scrub.failed) == (1, 0)
    finally:
        await database.close()

    assert SECRET.encode() not in _db_bytes(backup)
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600


async def test_forget_scrubs_pre_migration_snapshots(tmp_path: Path, make_message) -> None:
    path = tmp_path / "live.db"
    backup_dir = tmp_path / "backups"
    database = Database(path, readers=1)
    await database.connect()
    try:
        repo = MessageRepository(database)
        await repo.insert_many([make_message(message_id=1, user_id=1, text=SECRET)])

        # A pre-migration copy is a full database snapshot too: /forget must
        # reach it even though the daily rotation ignores it.
        safety = backup_dir / "statisbot-pre-v3-20260101T000000Z.db"
        await database.backup_to(safety)
        assert SECRET.encode() in _db_bytes(safety)

        scrub = await scrub_user_from_backups(backup_dir, [CHAT_ID], 1)
        assert (scrub.scrubbed, scrub.failed) == (1, 0)
    finally:
        await database.close()

    assert SECRET.encode() not in _db_bytes(safety)


async def test_forget_scrubs_preferences_from_backups(tmp_path: Path) -> None:
    path = tmp_path / "live.db"
    backup_dir = tmp_path / "backups"
    database = Database(path, readers=1)
    await database.connect()
    try:
        await PrefsRepository(database).set(CHAT_ID, 1, "progression", "off", datetime.now(UTC))
        backup = backup_dir / "statisbot-2026-06-01.db"
        await database.backup_to(backup)
    finally:
        await database.close()

    scrub = await scrub_user_from_backups(backup_dir, [CHAT_ID], 1)
    assert (scrub.scrubbed, scrub.failed) == (1, 0)

    connection = await aiosqlite.connect(backup)
    try:
        async with connection.execute(
            "SELECT COUNT(*) FROM user_prefs WHERE chat_id = ? AND user_id = ?",
            (CHAT_ID, 1),
        ) as cursor:
            row = await cursor.fetchone()
        assert row is not None
        assert row[0] == 0
    finally:
        await connection.close()


async def test_scrub_skips_a_corrupt_backup(tmp_path: Path) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    (backup_dir / "statisbot-2026-01-01.db").write_bytes(b"not a database")
    # An interrupted atomic backup must never be treated as a snapshot.
    (backup_dir / "statisbot-2026-01-02.db.tmp").write_bytes(b"half written")

    scrub = await scrub_user_from_backups(backup_dir, [CHAT_ID], 1)

    assert (scrub.scrubbed, scrub.failed) == (0, 1)
    assert scrub.failed_paths == (backup_dir / "statisbot-2026-01-01.db",)
    assert (backup_dir / "statisbot-2026-01-01.db").exists()
    assert (backup_dir / "statisbot-2026-01-02.db.tmp").exists()


async def test_forget_text_reports_unreadable_backups(tmp_path: Path) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    (backup_dir / "statisbot-2026-01-01.db").write_bytes(b"not a database")

    scrub = await scrub_user_from_backups(backup_dir, [CHAT_ID], 1)
    text = forget_text(1, scrub.scrubbed, scrub.failed)

    assert scrub.failed == 1
    assert "1 copia" in text
    assert "administrador" in text
    assert "También los he borrado" not in text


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

    removed = await PrivacyRepository(db).forget_user([-200, -100], 1, now=datetime.now(UTC))

    assert removed["messages"] == 2
    assert await db.scalar("SELECT COUNT(*) FROM messages") == 1
    rows = await db.fetchall(
        "SELECT chat_id FROM users WHERE user_id = 1 ORDER BY chat_id",
    )
    assert [row["chat_id"] for row in rows] == [-200, -100]


async def test_forget_confirmation_is_bound_to_the_requester(
    db, make_message, tmp_path: Path
) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    await app.messages.insert_many([make_message(message_id=1, user_id=1)])
    handler = PrivacyHandlers(app)

    requester = fake_update(1)
    await handler.forget(requester, SimpleNamespace())

    buttons = requester.effective_message.reply_markup.inline_keyboard[0]
    assert {button.callback_data for button in buttons} == {"forget:yes:1", "forget:no:1"}

    # Someone else taps "yes": nothing is deleted and the tap is refused.
    other = fake_update(2, FakeQuery("forget:yes:1"))
    await handler.forget_callback(other, SimpleNamespace())

    assert other.callback_query.answers == [("Este botón no es para ti.", True)]
    assert other.callback_query.edited == []
    assert await app.messages.count(CHAT_ID) == 1

    # The requester taps "yes": the deletion runs.
    owner = fake_update(1, FakeQuery("forget:yes:1"))
    await handler.forget_callback(owner, SimpleNamespace())

    assert await app.messages.count(CHAT_ID) == 0
    assert owner.callback_query.edited
    assert "He borrado 1 mensaje" in owner.callback_query.edited[0]


async def test_forget_rejects_malformed_callback_data(db, tmp_path: Path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    handler = PrivacyHandlers(app)

    for data in ("forget:yes", "forget:maybe:1", "forget:yes:abc", "forget:yes:1:extra"):
        update = fake_update(1, FakeQuery(data))
        await handler.forget_callback(update, SimpleNamespace())

        assert update.callback_query.answers == [("", False)]
        assert update.callback_query.edited == []


async def test_forget_still_replies_when_vacuum_fails(
    db, make_message, tmp_path: Path, monkeypatch
) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    await app.messages.insert_many([make_message(message_id=1, user_id=1)])

    async def vacuum_fails() -> bool:
        return False

    monkeypatch.setattr(db, "vacuum", vacuum_fails)

    update = fake_update(1, FakeQuery("forget:yes:1"))
    await PrivacyHandlers(app).forget_callback(update, SimpleNamespace())

    # The rows are gone and the user is told so; only the physical rebuild failed.
    assert await app.messages.count(CHAT_ID) == 0
    assert update.callback_query.edited
