"""Preguntas sin responder: heuristic, filters, rendering, edition and /preguntas."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.privacy import PrivacyRepository
from statisbot.db.repositories import MessageRepository, UserRepository
from statisbot.domain.models import MessageKind
from statisbot.handlers.jobs import JobRunner
from statisbot.handlers.questions import QuestionHandlers
from statisbot.rendering.format import split_message
from statisbot.rendering.moments import QUOTE_LIMIT
from statisbot.rendering.questions import message_link
from statisbot.services.editions import EditionComposer, EditionContext
from statisbot.services.questions import (
    MAX_QUESTIONS,
    QuestionSection,
    find_unanswered,
    is_question,
)

CHAT_ID = -1001234
OTHER_CHAT = -200
MADRID = ZoneInfo("Europe/Madrid")
DAY = date(2026, 6, 1)


def at(hour: int, minute: int = 0, day: date = DAY) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=MADRID).astimezone(UTC)


NOW = at(21)


def msg(make_message, message_id: int, user_id: int, ts: datetime, **fields):
    fields.setdefault("username", f"user{user_id}")
    return make_message(
        chat_id=CHAT_ID, message_id=message_id, user_id=user_id, ts_utc=ts, **fields
    )


async def seed_question(repo, make_message, **fields) -> None:
    """Message 1 by Ana at 12:00, a real question nobody answered."""
    fields.setdefault("text", "¿Alguien sabe a qué hora abre el súper el domingo?")
    fields.setdefault("username", "Ana")
    await repo.insert_many([msg(make_message, 1, 1, at(12), **fields)])


async def unanswered_ids(db, now: datetime = NOW) -> list[int]:
    found = await find_unanswered(MessageRepository(db), UserRepository(db), CHAT_ID, now)
    return [message.message_id for message in found]


def edition_context(now: datetime = NOW) -> EditionContext:
    return EditionContext(chat_id=CHAT_ID, day=DAY, now=now, seed="edition")


# -- heuristic -------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("¿Quién viene mañana?", True),
        ("quién viene mañana?", True),
        ("¿Quién viene mañana", True),
        ("y entonces ¿qué hacemos con la cena? yo voto pizza", True),
        ("?", False),
        ("¿?", False),
        ("¿eh?", False),
        ("¿qué?", False),
        ("Mañana quedamos a las 8.", False),
        ("", False),
        (None, False),
    ],
)
def test_is_question(text: str | None, expected: bool) -> None:
    assert is_question(text) is expected


async def test_unanswered_question_is_listed(db, repo, make_message) -> None:
    await seed_question(repo, make_message)

    assert await unanswered_ids(db) == [1]


async def test_reply_from_someone_else_answers_it(db, repo, make_message) -> None:
    await seed_question(repo, make_message)
    await repo.insert_many([msg(make_message, 2, 2, at(18), text="A las 10", reply_to=1)])

    assert await unanswered_ids(db) == []


async def test_self_reply_does_not_answer_it(db, repo, make_message) -> None:
    await seed_question(repo, make_message)
    await repo.insert_many([msg(make_message, 2, 1, at(13), text="porfa", reply_to=1)])

    assert await unanswered_ids(db) == [1]


async def test_cross_chat_quote_does_not_answer_it(db, repo, make_message) -> None:
    await seed_question(repo, make_message)
    await repo.insert_many(
        [msg(make_message, 2, 2, at(13), text="ni idea", reply_to=1, reply_to_chat_id=OTHER_CHAT)]
    )

    assert await unanswered_ids(db) == [1]


async def test_deleted_reply_does_not_answer_it(db, repo, make_message) -> None:
    await seed_question(repo, make_message)
    await repo.insert_many([msg(make_message, 2, 2, at(13), text="A las 10", reply_to=1)])
    await db.execute(
        "UPDATE messages SET deleted_at = ? WHERE chat_id = ? AND message_id = 2",
        ("2026-06-01T13:00:00.000Z", CHAT_ID),
    )

    assert await unanswered_ids(db) == [1]


async def test_quick_follow_up_without_reply_counts_as_answered(db, repo, make_message) -> None:
    await seed_question(repo, make_message)
    await repo.insert_many([msg(make_message, 2, 2, at(12, 3), text="a las 10 creo")])

    assert await unanswered_ids(db) == []


async def test_late_or_unrelated_chatter_does_not_answer_it(db, repo, make_message) -> None:
    await repo.insert_many(
        [
            msg(make_message, 9, 3, at(11, 59), text="hola"),
            msg(make_message, 1, 1, at(12), text="¿Alguien tiene el cargador del portátil?"),
            # The asker talking to themselves is not a conversation.
            msg(make_message, 2, 1, at(12, 1), text="lo necesito ya"),
            # Someone else, but replying to a different message.
            msg(make_message, 3, 2, at(12, 2), text="jaja", reply_to=9),
            # Someone else without a reply, but well after the window.
            msg(make_message, 4, 3, at(12, 30), text="qué calor hace"),
        ]
    )

    assert await unanswered_ids(db) == [1]


async def test_short_question_is_skipped(db, repo, make_message) -> None:
    await seed_question(repo, make_message, text="¿eh?")

    assert await unanswered_ids(db) == []


async def test_too_recent_question_waits(db, repo, make_message) -> None:
    await repo.insert_many([msg(make_message, 1, 1, at(19), text="¿Cenamos fuera esta noche?")])

    assert await unanswered_ids(db) == []
    assert await unanswered_ids(db, at(22, 1)) == [1]


async def test_each_question_is_a_candidate_for_one_evening_only(db, repo, make_message) -> None:
    # Asked at 19:00: too fresh for tonight, still eligible tomorrow at 21:00.
    await repo.insert_many([msg(make_message, 1, 1, at(19), text="¿Cenamos fuera esta noche?")])
    tomorrow = DAY + timedelta(days=1)

    assert await unanswered_ids(db, at(21)) == []
    assert await unanswered_ids(db, at(21, day=tomorrow)) == [1]
    assert await unanswered_ids(db, at(21, day=tomorrow + timedelta(days=1))) == []


async def test_cap_keeps_the_longest_waiting(db, repo, make_message) -> None:
    await repo.insert_many(
        [
            msg(make_message, 10 + hour, 1, at(hour), text=f"¿Pregunta número {hour} de hoy?")
            for hour in range(8, 14)
        ]
    )

    assert await unanswered_ids(db) == [10 + hour for hour in range(8, 8 + MAX_QUESTIONS)]


# -- privacy ---------------------------------------------------------------


async def test_deleted_question_never_appears(db, repo, make_message) -> None:
    await seed_question(repo, make_message)
    await db.execute(
        "UPDATE messages SET deleted_at = ? WHERE chat_id = ? AND message_id = 1",
        ("2026-06-01T13:00:00.000Z", CHAT_ID),
    )

    assert await unanswered_ids(db) == []


async def test_edited_question_never_appears(db, repo, make_message) -> None:
    await seed_question(repo, make_message)
    await repo.apply_edit(CHAT_ID, 1, "¿Alguien sabe...? Ya lo encontré", at(12, 10))

    assert await unanswered_ids(db) == []


async def test_forgotten_author_never_appears(db, repo, make_message) -> None:
    await seed_question(repo, make_message)
    await PrivacyRepository(db).forget_user([CHAT_ID], 1, now=datetime.now(UTC))

    assert await unanswered_ids(db) == []


async def test_opted_out_author_never_appears(db, repo, make_message) -> None:
    await seed_question(repo, make_message)
    await UserRepository(db).set_opted_out(CHAT_ID, 1, "Ana", None, True)

    assert await unanswered_ids(db) == []


async def test_other_chats_are_never_read(db, repo, make_message) -> None:
    await repo.insert_many(
        [
            make_message(
                chat_id=OTHER_CHAT,
                message_id=1,
                user_id=1,
                ts_utc=at(12),
                text="¿Esto es de otro chat, verdad?",
            )
        ]
    )

    assert await unanswered_ids(db) == []


async def test_media_without_caption_is_not_a_question(db, repo, make_message) -> None:
    await seed_question(repo, make_message, kind=MessageKind.PHOTO, text=None)

    assert await unanswered_ids(db) == []


# -- rendering -------------------------------------------------------------


async def test_section_quotes_context_escapes_and_does_not_mention(db, repo, make_message) -> None:
    await seed_question(
        repo,
        make_message,
        username="<Ana & co>",
        handle="ana",
        text="<b>¿Quién</b> trae\nla tortilla & el vino?",
    )

    block = await QuestionSection(MessageRepository(db), UserRepository(db)).build(
        edition_context()
    )

    assert block is not None
    assert "Preguntas sin responder" in block
    assert "<blockquote>&lt;b&gt;¿Quién&lt;/b&gt; trae la tortilla &amp; el vino?</blockquote>" in (
        block
    )
    assert "&lt;Ana &amp; co&gt;" in block
    assert "hace 9 h" in block
    assert "@ana" not in block
    assert '<a href="https://t.me/c/1234/1">ir a la pregunta</a>' in block


def test_links_only_for_supergroups(make_message) -> None:
    assert message_link(make_message(chat_id=-1001234, message_id=7)) == "https://t.me/c/1234/7"
    assert message_link(make_message(chat_id=-4567, message_id=7)) is None
    assert message_link(make_message(chat_id=-100, message_id=7)) is None


async def test_long_questions_are_truncated_and_split_cleanly(db, repo, make_message) -> None:
    await repo.insert_many(
        [msg(make_message, i, i, at(8 + i), text="¿" + "a&" * 1_000 + "?") for i in range(1, 4)]
    )

    block = await QuestionSection(MessageRepository(db), UserRepository(db)).build(
        edition_context()
    )

    assert block is not None
    assert block.count("<blockquote>") == 3
    assert block.count("&amp;") <= 3 * QUOTE_LIMIT
    chunks = split_message("x" * 3_500 + "\n\n" + block)
    assert len(chunks) > 1
    assert all(chunk.count("<blockquote>") == chunk.count("</blockquote>") for chunk in chunks)


async def test_quiet_day_has_no_section(db, repo, make_message) -> None:
    await repo.insert_many([msg(make_message, 1, 1, at(12), text="Buenos días a todos")])
    composer = EditionComposer([QuestionSection(MessageRepository(db), UserRepository(db))])

    assert await composer.compose(edition_context()) is None


# -- scheduled edition -----------------------------------------------------


class FixedClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def today(self) -> date:
        return self._now.astimezone(MADRID).date()

    def local_parts(self, ts_utc: datetime) -> tuple[date, int]:
        local = ts_utc.astimezone(MADRID)
        return local.date(), local.hour


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: object) -> None:
        self.sent.append((chat_id, text))


def build_app(db, now: datetime = NOW) -> AppContext:
    settings = Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app={"db_path": "unused.db"},
    )
    app = AppContext.build(settings, db=db)
    app.clock = FixedClock(now)  # type: ignore[assignment]
    return app


async def test_edition_posts_the_digest_once(db, repo, make_message) -> None:
    await seed_question(repo, make_message)
    runner = JobRunner(build_app(db))
    bot = FakeBot()

    await runner.edition(SimpleNamespace(bot=bot))  # type: ignore[arg-type]
    await runner.edition(SimpleNamespace(bot=bot))  # type: ignore[arg-type]

    assert len(bot.sent) == 1
    assert "Preguntas sin responder" in bot.sent[0][1]
    assert "súper el domingo" in bot.sent[0][1]


async def test_quiet_day_sends_no_edition(db, repo, make_message) -> None:
    await seed_question(repo, make_message)
    await repo.insert_many([msg(make_message, 2, 2, at(12, 30), text="A las 10", reply_to=1)])
    runner = JobRunner(build_app(db))
    bot = FakeBot()

    await runner.edition(SimpleNamespace(bot=bot))  # type: ignore[arg-type]

    assert bot.sent == []


# -- /preguntas ------------------------------------------------------------


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def reply_text(self, text: str, **kwargs: object) -> None:
        self.texts.append(text)


def command(chat_id: int = CHAT_ID) -> tuple[SimpleNamespace, SimpleNamespace]:
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=SimpleNamespace(id=1),
        effective_message=FakeMessage(),
    )
    return update, SimpleNamespace(args=[])


async def test_preguntas_lists_or_says_nothing_is_pending(db, repo, make_message) -> None:
    handler = QuestionHandlers(build_app(db))

    update, context = command()
    await handler.questions(update, context)  # type: ignore[arg-type]
    assert "Ni una pregunta en el aire" in update.effective_message.texts[0]

    await seed_question(repo, make_message)
    update, context = command()
    await handler.questions(update, context)  # type: ignore[arg-type]
    assert "súper el domingo" in update.effective_message.texts[0]


async def test_preguntas_ignores_other_chats(db) -> None:
    handler = QuestionHandlers(build_app(db))

    update, context = command(OTHER_CHAT)
    await handler.questions(update, context)  # type: ignore[arg-type]

    assert update.effective_message.texts == []
