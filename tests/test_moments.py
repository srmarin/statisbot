"""Momento del día: selection, rendering, the edition section and /momento."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.privacy import PrivacyRepository
from statisbot.db.repositories import MessageRepository, UserRepository
from statisbot.domain.models import MessageKind
from statisbot.handlers.jobs import JobRunner
from statisbot.handlers.moments import MomentHandlers
from statisbot.rendering.format import split_message
from statisbot.rendering.moments import QUOTE_LIMIT, truncate
from statisbot.services.editions import EditionComposer, EditionContext
from statisbot.services.moments import MomentSection, find_moment

CHAT_ID = -100
OTHER_CHAT = -200
MADRID = ZoneInfo("Europe/Madrid")
DAY = date(2026, 6, 1)


def at(hour: int, minute: int = 0, day: date = DAY) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=MADRID).astimezone(UTC)


async def seed_moment(repo: MessageRepository, make_message, **target) -> None:
    """Message 1 by user 1, answered by users 2 and 3."""
    fields = {"message_id": 1, "user_id": 1, "username": "Ana", "ts_utc": at(10), "text": "¿Pizza?"}
    fields.update(target)
    await repo.insert_many(
        [
            make_message(**fields),
            make_message(message_id=2, user_id=2, username="Bea", ts_utc=at(10, 5), reply_to=1),
            make_message(message_id=3, user_id=3, username="Carlos", ts_utc=at(10, 6), reply_to=1),
        ]
    )


async def moment_for(db, day: date = DAY):
    return await find_moment(MessageRepository(db), UserRepository(db), CHAT_ID, day)


async def delete(db, message_id: int) -> None:
    await db.execute(
        "UPDATE messages SET deleted_at = ? WHERE chat_id = ? AND message_id = ?",
        ("2026-06-01T13:00:00.000Z", CHAT_ID, message_id),
    )


def edition_context(day: date = DAY) -> EditionContext:
    return EditionContext(chat_id=CHAT_ID, day=day, now=at(21, day=day), seed="edition")


# -- selection -------------------------------------------------------------


async def test_most_replied_message_is_chosen(db, repo, make_message) -> None:
    await seed_moment(repo, make_message)
    await repo.insert_many(
        [
            make_message(message_id=10, user_id=2, text="otro", ts_utc=at(11)),
            make_message(message_id=11, user_id=1, ts_utc=at(11, 1), reply_to=10),
        ]
    )

    moment = await moment_for(db)

    assert moment is not None
    assert moment.message.message_id == 1
    assert moment.replies == 2


async def test_nothing_without_two_replies(db, repo, make_message) -> None:
    await repo.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=at(10)),
            make_message(message_id=2, user_id=2, ts_utc=at(10, 1), reply_to=1),
        ]
    )

    assert await moment_for(db) is None


async def test_self_replies_do_not_count(db, repo, make_message) -> None:
    await repo.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=at(10)),
            make_message(message_id=2, user_id=1, ts_utc=at(10, 1), reply_to=1),
            make_message(message_id=3, user_id=1, ts_utc=at(10, 2), reply_to=1),
        ]
    )

    assert await moment_for(db) is None


async def test_cross_chat_quotes_are_not_replies_here(db, repo, make_message) -> None:
    await repo.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=at(10)),
            make_message(
                message_id=2, user_id=2, ts_utc=at(10, 1), reply_to=1, reply_to_chat_id=OTHER_CHAT
            ),
            make_message(
                message_id=3, user_id=3, ts_utc=at(10, 2), reply_to=1, reply_to_chat_id=OTHER_CHAT
            ),
        ]
    )

    assert await moment_for(db) is None


async def test_deleted_target_never_appears(db, repo, make_message) -> None:
    await seed_moment(repo, make_message)
    await delete(db, 1)

    assert await moment_for(db) is None


async def test_deleted_replies_do_not_count(db, repo, make_message) -> None:
    await repo.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=at(10)),
            make_message(message_id=2, user_id=2, ts_utc=at(10, 1), reply_to=1),
            make_message(message_id=3, user_id=3, ts_utc=at(10, 2), reply_to=1),
        ]
    )
    await delete(db, 3)

    assert await moment_for(db) is None


async def test_edited_message_never_appears(db, repo, make_message) -> None:
    await seed_moment(repo, make_message)
    await repo.apply_edit(CHAT_ID, 1, "en realidad, sushi", at(12))

    assert await moment_for(db) is None


async def test_forgotten_author_never_appears(db, repo, make_message) -> None:
    await seed_moment(repo, make_message)
    await PrivacyRepository(db).forget_user([CHAT_ID], 1, now=datetime.now(UTC))

    assert await moment_for(db) is None


async def test_opted_out_author_never_appears(db, repo, make_message) -> None:
    await seed_moment(repo, make_message)
    await UserRepository(db).set_opted_out(CHAT_ID, 1, "Ana", None, True)

    assert await moment_for(db) is None


async def test_media_without_text_falls_back_to_the_next_candidate(db, repo, make_message) -> None:
    await seed_moment(repo, make_message, kind=MessageKind.PHOTO, text=None)
    await repo.insert_many(
        [
            make_message(message_id=20, user_id=4, username="Dani", text="Y yo", ts_utc=at(12)),
            make_message(message_id=21, user_id=1, ts_utc=at(12, 1), reply_to=20),
            make_message(message_id=22, user_id=2, ts_utc=at(12, 2), reply_to=20),
        ]
    )

    moment = await moment_for(db)

    assert moment is not None
    assert moment.message.message_id == 20


async def test_media_with_caption_is_quoted(db, repo, make_message) -> None:
    await seed_moment(repo, make_message, kind=MessageKind.PHOTO, text="mirad esto")

    moment = await moment_for(db)

    assert moment is not None
    assert moment.message.text == "mirad esto"


async def test_only_messages_from_the_day_are_candidates(db, repo, make_message) -> None:
    previous = DAY - timedelta(days=1)
    await seed_moment(repo, make_message, ts_utc=at(23, day=previous))

    assert await moment_for(db) is None
    assert await moment_for(db, previous) is not None


async def test_late_replies_after_midnight_count(db, repo, make_message) -> None:
    await repo.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=at(23, 50)),
            make_message(message_id=2, user_id=2, ts_utc=at(23, 55), reply_to=1),
            make_message(
                message_id=3, user_id=3, ts_utc=at(0, 10, DAY + timedelta(days=1)), reply_to=1
            ),
        ]
    )

    assert await moment_for(db) is not None


async def test_distinct_repliers_beat_one_chatty_replier(db, repo, make_message) -> None:
    await seed_moment(repo, make_message)
    await repo.insert_many(
        [make_message(message_id=30, user_id=5, text="hilo", ts_utc=at(9))]
        + [
            make_message(message_id=31 + i, user_id=6, ts_utc=at(9, 1 + i), reply_to=30)
            for i in range(4)
        ]
    )

    moment = await moment_for(db)

    assert moment is not None
    assert moment.message.message_id == 1


# -- rendering -------------------------------------------------------------


def test_truncate_keeps_short_text_and_cuts_long_text() -> None:
    assert truncate("hola\n\nque  tal") == "hola que tal"
    long = "palabra " * 100
    cut = truncate(long)
    assert cut.endswith("…")
    assert len(cut) <= QUOTE_LIMIT + 1


async def test_section_escapes_html_and_does_not_mention(db, repo, make_message) -> None:
    await seed_moment(
        repo,
        make_message,
        username="<Ana & co>",
        handle="ana",
        text="<b>hola</b> & adiós\nsegunda línea",
    )

    block = await MomentSection(MessageRepository(db), UserRepository(db)).build(edition_context())

    assert block is not None
    assert "&lt;b&gt;hola&lt;/b&gt; &amp; adiós segunda línea" in block
    assert "&lt;Ana &amp; co&gt;" in block
    assert "@ana" not in block
    assert "2 respuestas" in block


async def test_long_quote_is_truncated_and_splits_cleanly(db, repo, make_message) -> None:
    await seed_moment(repo, make_message, text="&" * 2_000)

    block = await MomentSection(MessageRepository(db), UserRepository(db)).build(edition_context())

    assert block is not None
    assert block.count("&amp;") <= QUOTE_LIMIT
    # The quote is a single line, so a split never lands inside the tag.
    edition = "x" * 4_000 + "\n\n" + block
    chunks = split_message(edition)
    assert len(chunks) > 1
    assert any("<blockquote>" in chunk and "</blockquote>" in chunk for chunk in chunks)
    assert all(chunk.count("<blockquote>") == chunk.count("</blockquote>") for chunk in chunks)


async def test_section_is_silent_when_nothing_was_replied(db) -> None:
    composer = EditionComposer([MomentSection(MessageRepository(db), UserRepository(db))])

    assert await composer.compose(edition_context()) is None


# -- scheduled edition -----------------------------------------------------


class FixedClock:
    def __init__(self, day: date) -> None:
        self.day = day

    def now(self) -> datetime:
        return at(21, day=self.day)

    def today(self) -> date:
        return self.day


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: object) -> None:
        self.sent.append((chat_id, text))


def settings() -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app={"db_path": "unused.db"},
    )


def build_app(db) -> AppContext:
    app = AppContext.build(settings(), db=db)
    app.clock = FixedClock(DAY)  # type: ignore[assignment]
    return app


async def test_edition_job_posts_the_moment_once(db, repo, make_message) -> None:
    await seed_moment(repo, make_message)
    app = build_app(db)
    runner = JobRunner(app)
    bot = FakeBot()

    await runner.edition(SimpleNamespace(bot=bot))  # type: ignore[arg-type]
    await runner.edition(SimpleNamespace(bot=bot))  # type: ignore[arg-type]

    assert len(bot.sent) == 1
    assert "Momento del día" in bot.sent[0][1]
    assert "¿Pizza?" in bot.sent[0][1]


async def test_edition_job_sends_nothing_without_a_moment(db) -> None:
    runner = JobRunner(build_app(db))
    bot = FakeBot()

    await runner.edition(SimpleNamespace(bot=bot))  # type: ignore[arg-type]

    assert bot.sent == []


# -- /momento --------------------------------------------------------------


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def reply_text(self, text: str, **kwargs: object) -> None:
        self.texts.append(text)


def command(*args: str, chat_id: int = CHAT_ID) -> tuple[SimpleNamespace, SimpleNamespace]:
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=SimpleNamespace(id=1),
        effective_message=FakeMessage(),
    )
    return update, SimpleNamespace(args=list(args))


async def test_momento_today_and_yesterday(db, repo, make_message) -> None:
    await seed_moment(repo, make_message, ts_utc=at(10, day=DAY - timedelta(days=1)))
    handler = MomentHandlers(build_app(db))

    update, context = command()
    await handler.moment(update, context)  # type: ignore[arg-type]
    assert "Hoy nadie ha respondido" in update.effective_message.texts[0]

    update, context = command("ayer")
    await handler.moment(update, context)  # type: ignore[arg-type]
    assert "Momento de ayer" in update.effective_message.texts[0]
    assert "¿Pizza?" in update.effective_message.texts[0]


async def test_momento_rejects_unknown_scope_and_other_chats(db) -> None:
    handler = MomentHandlers(build_app(db))

    update, context = command("mañana")
    await handler.moment(update, context)  # type: ignore[arg-type]
    assert "/momento ayer" in update.effective_message.texts[0]

    update, context = command(chat_id=OTHER_CHAT)
    await handler.moment(update, context)  # type: ignore[arg-type]
    assert update.effective_message.texts == []
