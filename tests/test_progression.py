"""The scoped progression opt-out, separate from /forget."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import aiosqlite

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.repositories import PrefsRepository
from statisbot.handlers.privacy import PrivacyHandlers

CHAT_ID = -100
OTHER_CHAT = -200


def settings(tmp_path: Path) -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID, OTHER_CHAT}},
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


def update(
    *,
    user_id: int = 1,
    chat_id: int = CHAT_ID,
    query: FakeQuery | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        callback_query=query,
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=SimpleNamespace(id=user_id),
        effective_message=FakeMessage(),
    )


async def test_progreso_off_confirms_then_deletes_only_this_chat(
    db,
    make_message,
    tmp_path: Path,
) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    await app.messages.insert_many(
        [
            make_message(chat_id=CHAT_ID, message_id=1, user_id=1),
            make_message(chat_id=CHAT_ID, message_id=2, user_id=2, reply_to=1),
            make_message(chat_id=OTHER_CHAT, message_id=1, user_id=1),
        ]
    )

    first = update()
    await PrivacyHandlers(app).progression(first, SimpleNamespace(args=["off"]))
    assert first.effective_message.reply_markup is not None
    assert "borro tus datos de progreso" in first.effective_message.texts[0].lower()

    query = FakeQuery("progress:yes:1")
    await PrivacyHandlers(app).progression_callback(update(query=query), SimpleNamespace())

    assert query.edited and "borrado" in query.edited[0]
    assert await PrefsRepository(db).get(CHAT_ID, 1, "progression") == "off"
    assert await PrefsRepository(db).get(OTHER_CHAT, 1, "progression") is None
    assert (
        await db.scalar(
            "SELECT COUNT(*) FROM activity_events WHERE chat_id = ? AND user_id = 1",
            (CHAT_ID,),
        )
        == 0
    )
    assert (
        await db.scalar(
            "SELECT COUNT(*) FROM activity_events WHERE chat_id = ? AND user_id = 1",
            (OTHER_CHAT,),
        )
        == 1
    )
    # Messages are untouched.
    assert await app.messages.count(CHAT_ID) == 2
    # The other user's reply reference is nulled and the rollup is rebuilt.
    row = await db.fetchone(
        "SELECT reply_to_user_id FROM activity_events WHERE chat_id = ? AND user_id = 2",
        (CHAT_ID,),
    )
    assert row is not None
    assert row["reply_to_user_id"] is None
    by_user = {
        item.user_id: item.activity
        for item in await app.activity.for_day(CHAT_ID, date(2026, 6, 1))
    }
    assert by_user[2].replies_given == 0


async def test_progreso_confirmation_is_bound_to_the_requester(db, tmp_path: Path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    query = FakeQuery("progress:yes:1")

    await PrivacyHandlers(app).progression_callback(
        update(user_id=2, query=query), SimpleNamespace()
    )

    assert query.answers == [("Este botón no es para ti.", True)]
    assert query.edited == []
    assert await PrefsRepository(db).get(CHAT_ID, 1, "progression") is None


async def test_progreso_on_does_not_backfill(db, make_message, tmp_path: Path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    await app.messages.insert_many([make_message(message_id=1, user_id=1)])
    await app.privacy.opt_out_progression(CHAT_ID, 1)

    update_on = update()
    await PrivacyHandlers(app).progression(update_on, SimpleNamespace(args=["on"]))

    assert await PrefsRepository(db).get(CHAT_ID, 1, "progression") == "on"
    assert "cero" in update_on.effective_message.texts[0]
    assert await db.scalar("SELECT COUNT(*) FROM activity_events") == 0


async def test_progreso_shows_state_and_refuses_after_forget(
    db,
    tmp_path: Path,
) -> None:
    app = AppContext.build(settings(tmp_path), db=db)

    enabled = update()
    await PrivacyHandlers(app).progression(enabled, SimpleNamespace(args=[]))
    assert "activado" in enabled.effective_message.texts[0]

    await app.privacy.opt_out_progression(CHAT_ID, 1)
    disabled = update()
    await PrivacyHandlers(app).progression(disabled, SimpleNamespace(args=[]))
    assert "desactivado" in disabled.effective_message.texts[0]

    await app.users.set_opted_out(CHAT_ID, 1, "pablo", None, True)
    forgotten = update()
    await PrivacyHandlers(app).progression(forgotten, SimpleNamespace(args=["on"]))
    assert "también está desactivado" in forgotten.effective_message.texts[0]


async def test_progreso_scrubs_only_progression_from_backups(
    db,
    make_message,
    tmp_path: Path,
) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    await app.messages.insert_many([make_message(message_id=1, user_id=1)])
    backup = tmp_path / "backups" / "statisbot-2026-06-01.db"
    await db.backup_to(backup)

    await app.privacy.opt_out_progression(CHAT_ID, 1)

    connection = await aiosqlite.connect(backup)
    try:
        assert (
            await connection.execute_fetchall(
                "SELECT COUNT(*) FROM activity_events WHERE user_id = 1"
            )
        )[0][0] == 0
        assert (
            await connection.execute_fetchall(
                "SELECT COUNT(*) FROM member_daily_activity WHERE user_id = 1"
            )
        )[0][0] == 0
        # The message text is not part of the progression opt-out.
        assert (await connection.execute_fetchall("SELECT COUNT(*) FROM messages"))[0][0] == 1
    finally:
        await connection.close()
