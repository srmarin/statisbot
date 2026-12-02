"""Monologue detector: the pure tracker, the opt-in gate and the ingest hook."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.domain.models import Message
from statisbot.domain.monologues import MonologueRules, MonologueTracker
from statisbot.domain.prefs import JOKES_PREF, PREF_OFF, PREF_ON
from statisbot.handlers.ingest import IngestHandlers
from statisbot.rendering.monologues import monologue_callout
from statisbot.services.monologues import MonologueService

CHAT_ID = -100
T0 = datetime(2026, 6, 1, 10, tzinfo=UTC)
RULES = MonologueRules()


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def feed(tracker: MonologueTracker, user_id: int, start: float, count: int) -> list[int]:
    """Feed ``count`` messages a minute apart; return the indexes that hit."""
    hits: list[int] = []
    for index in range(count):
        if tracker.observe(CHAT_ID, user_id, at(start + index)) is not None:
            hits.append(index + 1)
    return hits


# -- pure tracker -------------------------------------------------------------


def test_fifth_consecutive_message_is_a_monologue() -> None:
    tracker = MonologueTracker()
    tracker.observe(CHAT_ID, 2, at(0))
    assert feed(tracker, 1, 1, 5) == [5]


def test_no_repeated_callout_during_the_same_monologue() -> None:
    tracker = MonologueTracker()
    tracker.observe(CHAT_ID, 2, at(0))
    assert feed(tracker, 1, 1, 30) == [5]


def test_a_skipped_run_is_not_reconsidered_later_in_the_same_monologue() -> None:
    tracker = MonologueTracker()
    # No other voice before the run: the chat is flat, so the 5th is skipped
    # and the 6th..20th must not reopen the question.
    assert feed(tracker, 1, 0, 20) == []


def test_somebody_else_writing_breaks_the_run() -> None:
    tracker = MonologueTracker()
    tracker.observe(CHAT_ID, 2, at(0))
    assert feed(tracker, 1, 1, 4) == []
    tracker.observe(CHAT_ID, 2, at(5))
    assert feed(tracker, 1, 6, 4) == []


def test_a_long_pause_starts_a_new_run() -> None:
    tracker = MonologueTracker()
    tracker.observe(CHAT_ID, 2, at(0))
    assert feed(tracker, 1, 1, 4) == []
    gap = RULES.max_gap.total_seconds() / 60 + 1
    # Four more after the pause make four, not eight.
    assert feed(tracker, 1, 4 + gap, 4) == []
    assert feed(tracker, 1, 8 + gap, 1) == [1]


def test_flat_chat_is_skipped() -> None:
    tracker = MonologueTracker()
    tracker.observe(CHAT_ID, 2, at(0))
    quiet = RULES.flat_window.total_seconds() / 60 + 1
    assert feed(tracker, 1, quiet, 5) == []


def test_member_cooldown_survives_a_new_monologue() -> None:
    tracker = MonologueTracker()
    tracker.observe(CHAT_ID, 2, at(0))
    hit = tracker.observe(CHAT_ID, 1, at(1))
    assert hit is None
    assert feed(tracker, 1, 2, 4) == [4]
    tracker.record_callout(CHAT_ID, 1, at(5))

    # After the chat cooldown, but inside the member cooldown.
    later = RULES.chat_cooldown.total_seconds() / 60 + 10
    tracker.observe(CHAT_ID, 2, at(later))
    assert feed(tracker, 1, later + 1, 10) == []

    # After the member cooldown, a new monologue can be called out.
    much_later = RULES.member_cooldown.total_seconds() / 60 + 10
    tracker.observe(CHAT_ID, 2, at(much_later))
    assert feed(tracker, 1, much_later + 1, 5) == [5]


def test_chat_cooldown_prevents_a_pile_on() -> None:
    tracker = MonologueTracker()
    tracker.observe(CHAT_ID, 2, at(0))
    assert feed(tracker, 1, 1, 5) == [5]
    tracker.record_callout(CHAT_ID, 1, at(5))
    # Somebody else monologues straight after: no second callout in the chat.
    assert feed(tracker, 3, 6, 10) == []


def test_chats_are_independent() -> None:
    tracker = MonologueTracker()
    tracker.observe(CHAT_ID, 2, at(0))
    tracker.observe(-200, 2, at(0))
    for index in range(4):
        assert tracker.observe(CHAT_ID, 1, at(1 + index)) is None
        assert tracker.observe(-200, 1, at(1 + index)) is None
    assert tracker.observe(CHAT_ID, 1, at(5)) is not None
    assert tracker.observe(-200, 1, at(5)) is not None


def test_an_untracked_interruption_breaks_the_run_and_keeps_the_chat_alive() -> None:
    tracker = MonologueTracker()
    tracker.observe(CHAT_ID, 2, at(0))
    assert feed(tracker, 1, 1, 4) == []
    tracker.interrupt(CHAT_ID, at(5))
    # The run restarted, and the interruption counts as somebody else.
    assert feed(tracker, 1, 6, 5) == [5]


def test_rules_are_validated() -> None:
    with pytest.raises(ValueError):
        MonologueRules(threshold=1)
    with pytest.raises(ValueError):
        MonologueRules(max_gap=timedelta(0))


def test_callout_uses_the_escaped_display_name_and_no_mention() -> None:
    for seed in range(10):
        text = monologue_callout("Ana <b> & co", 5, random.Random(seed))
        assert "Ana &lt;b&gt; &amp; co" in text
        assert "@" not in text
        assert "5" in text


# -- opt-in gate ---------------------------------------------------------------


class FakePrefs:
    def __init__(self, values: dict[int, str] | None = None) -> None:
        self.values = values or {}
        self.lookups = 0

    async def get(self, chat_id: int, user_id: int, key: str) -> str | None:
        assert key == JOKES_PREF
        self.lookups += 1
        return self.values.get(user_id)


def msg(user_id: int, minute: float, name: str = "Ana", message_id: int = 1) -> Message:
    instant = at(minute)
    return Message(
        chat_id=CHAT_ID,
        message_id=message_id,
        user_id=user_id,
        username=name,
        ts_utc=instant,
        local_date=instant.date(),
        local_hour=instant.hour,
        text="hola",
    )


async def run_monologue(service: MonologueService, user_id: int, count: int) -> list[str]:
    out: list[str] = []
    await service.observe(msg(99, 0, name="Luis"))
    for index in range(count):
        text = await service.observe(msg(user_id, 1 + index))
        if text is not None:
            out.append(text)
    return out


async def test_no_callout_for_a_member_who_has_not_opted_in() -> None:
    for value in (None, PREF_OFF):
        prefs = FakePrefs({} if value is None else {1: value})
        service = MonologueService(prefs)  # type: ignore[arg-type]
        assert await run_monologue(service, 1, 12) == []


async def test_opted_in_member_gets_one_gentle_callout() -> None:
    prefs = FakePrefs({1: PREF_ON})
    service = MonologueService(prefs, rng=random.Random(1))  # type: ignore[arg-type]
    callouts = await run_monologue(service, 1, 12)
    assert len(callouts) == 1
    assert "Ana" in callouts[0]
    assert "@" not in callouts[0]
    # The preference is read once, at the threshold, not per message.
    assert prefs.lookups == 1


async def test_a_declined_member_does_not_use_up_the_chat_cooldown() -> None:
    prefs = FakePrefs({3: PREF_ON})
    service = MonologueService(prefs, rng=random.Random(1))  # type: ignore[arg-type]
    assert await run_monologue(service, 1, 6) == []
    # Somebody who opted in, right after: still called out.
    texts = [await service.observe(msg(3, 10 + index, name="Eva")) for index in range(5)]
    assert [text for text in texts if text] != []


# -- ingest hook -------------------------------------------------------------


class FakeBot:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[tuple[int, str]] = []
        self.fail = fail

    async def send_message(self, chat_id: int, text: str, **kwargs: object) -> None:
        if self.fail:
            raise RuntimeError("telegram is down")
        self.sent.append((chat_id, text))


def settings() -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app={"db_path": "unused.db"},
    )


def telegram_update(user_id: int, message_id: int, minute: float, name: str) -> SimpleNamespace:
    user = SimpleNamespace(
        id=user_id,
        is_bot=False,
        full_name=name,
        first_name=name,
        last_name=None,
        username=name.lower(),
    )
    message = SimpleNamespace(
        message_id=message_id,
        date=at(minute),
        from_user=user,
        text=f"mensaje {message_id}",
        caption=None,
        sticker=None,
        animation=None,
        photo=None,
        video=None,
        video_note=None,
        voice=None,
        audio=None,
        document=None,
        reply_to_message=None,
    )
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=CHAT_ID),
        effective_message=message,
        effective_user=user,
    )


async def ingest_monologue(handler: IngestHandlers, bot: FakeBot, count: int = 8) -> None:
    context = SimpleNamespace(bot=bot)
    await handler.message(telegram_update(2, 1, 0, "Luis"), context)  # type: ignore[arg-type]
    for index in range(count):
        await handler.message(
            telegram_update(1, 10 + index, 1 + index, "Ana"),
            context,  # type: ignore[arg-type]
        )


async def test_ingest_calls_out_an_opted_in_monologue_once(db) -> None:
    app = AppContext.build(settings(), db=db)
    await app.prefs.set(CHAT_ID, 1, JOKES_PREF, PREF_ON, T0)
    bot = FakeBot()

    await ingest_monologue(IngestHandlers(app), bot, count=12)

    assert len(bot.sent) == 1
    chat_id, text = bot.sent[0]
    assert chat_id == CHAT_ID
    assert "Ana" in text and "@ana" not in text
    assert await app.messages.count(CHAT_ID) == 13


async def test_ingest_never_calls_out_without_opt_in(db) -> None:
    app = AppContext.build(settings(), db=db)
    bot = FakeBot()
    await ingest_monologue(IngestHandlers(app), bot, count=12)
    assert bot.sent == []


async def test_a_failed_callout_never_blocks_ingest(db) -> None:
    app = AppContext.build(settings(), db=db)
    await app.prefs.set(CHAT_ID, 1, JOKES_PREF, PREF_ON, T0)

    await ingest_monologue(IngestHandlers(app), FakeBot(fail=True))
    assert await app.messages.count(CHAT_ID) == 9

    class BrokenPrefs:
        async def get(self, *args: object) -> str | None:
            raise RuntimeError("database is locked")

    app.prefs = BrokenPrefs()  # type: ignore[assignment]
    handler = IngestHandlers(app)
    bot = FakeBot()
    context = SimpleNamespace(bot=bot)
    await handler.message(telegram_update(2, 100, 100, "Luis"), context)  # type: ignore[arg-type]
    for index in range(6):
        await handler.message(
            telegram_update(1, 101 + index, 101 + index, "Ana"),
            context,  # type: ignore[arg-type]
        )
    assert bot.sent == []
    assert await app.messages.count(CHAT_ID) == 16


async def test_forgotten_member_breaks_a_run_without_being_tracked(db) -> None:
    app = AppContext.build(settings(), db=db)
    await app.prefs.set(CHAT_ID, 1, JOKES_PREF, PREF_ON, T0)
    await app.users.set_opted_out(CHAT_ID, 3, "Eva", None, True)
    handler = IngestHandlers(app)
    bot = FakeBot()
    context = SimpleNamespace(bot=bot)

    await handler.message(telegram_update(2, 1, 0, "Luis"), context)  # type: ignore[arg-type]
    for index in range(4):
        await handler.message(
            telegram_update(1, 10 + index, 1 + index, "Ana"),
            context,  # type: ignore[arg-type]
        )
    await handler.message(telegram_update(3, 20, 5, "Eva"), context)  # type: ignore[arg-type]
    await handler.message(telegram_update(1, 21, 6, "Ana"), context)  # type: ignore[arg-type]

    assert bot.sent == []
