"""Handler-level tests.

These exercise a command end to end with a fake Telegram message, which is the
layer that previously had no coverage at all.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.handlers.stats import StatsHandlers

CHAT_ID = -100


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def reply_text(self, text: str, **kwargs) -> None:
        self.texts.append(text)


def fake_update(chat_id: int = CHAT_ID) -> SimpleNamespace:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=SimpleNamespace(id=1),
        effective_message=FakeMessage(),
    )


def settings() -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app={"db_path": "unused.db"},
    )


async def test_stats_replies_with_the_day_report(db, make_message) -> None:
    app = AppContext.build(settings(), db=db)
    await app.messages.insert_many(
        [
            make_message(
                message_id=1,
                user_id=1,
                username="Pablo",
                ts_utc=datetime(2026, 6, 1, 10, tzinfo=UTC),
            ),
            make_message(
                message_id=2, user_id=2, username="Ana", ts_utc=datetime(2026, 6, 1, 11, tzinfo=UTC)
            ),
        ]
    )

    update = fake_update()
    await StatsHandlers(app).stats(update, SimpleNamespace(args=["01/06/2026"]))

    assert update.effective_message.texts
    report = update.effective_message.texts[0]
    assert "Total" in report
    assert "Pablo" in report and "Ana" in report


async def test_stats_ignores_chats_that_are_not_allowlisted(db) -> None:
    app = AppContext.build(settings(), db=db)
    update = fake_update(chat_id=-999)

    await StatsHandlers(app).stats(update, SimpleNamespace(args=[]))

    assert update.effective_message.texts == []


async def test_unknown_date_is_reported(db) -> None:
    app = AppContext.build(settings(), db=db)
    update = fake_update()

    await StatsHandlers(app).stats(update, SimpleNamespace(args=["no-es-una-fecha"]))

    assert "No entiendo esa fecha" in update.effective_message.texts[0]


async def test_summary_single_flight_and_cooldown(db) -> None:
    app = AppContext.build(settings(), db=db)
    app.summary_cooldown = 0.0

    assert app.try_begin_summary(CHAT_ID) is True
    assert app.try_begin_summary(CHAT_ID) is False  # already running

    app.end_summary(CHAT_ID)
    assert app.try_begin_summary(CHAT_ID) is True  # cooldown disabled

    app.summary_cooldown = 60.0
    app.end_summary(CHAT_ID)
    assert app.try_begin_summary(CHAT_ID) is False  # cooling down


async def test_llm_status_without_a_key(db) -> None:
    app = AppContext.build(settings(), db=db)
    status = await app.llm_status()
    assert status.enabled is False
    assert status.remaining_usd == app.settings.llm.monthly_budget_usd
