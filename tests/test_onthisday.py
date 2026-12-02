"""Tal día como hoy: date math, selection, stability, the section and /taldia."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.privacy import PrivacyRepository
from statisbot.db.repositories import MessageRepository, UserRepository
from statisbot.domain.models import MessageKind
from statisbot.handlers.jobs import JobRunner
from statisbot.handlers.moments import MomentHandlers
from statisbot.rendering.moments import QUOTE_LIMIT
from statisbot.services.editions import EditionComposer, EditionContext
from statisbot.services.onthisday import (
    OnThisDaySection,
    find_on_this_day,
    within_retention,
    year_ago,
)

CHAT_ID = -100
OTHER_CHAT = -200
MADRID = ZoneInfo("Europe/Madrid")
TODAY = date(2026, 12, 2)
LAST_YEAR = date(2025, 12, 2)


def at(hour: int, minute: int = 0, day: date = LAST_YEAR) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=MADRID).astimezone(UTC)


async def pick(db, today: date = TODAY, retention_days: int = 400, chat_id: int = CHAT_ID):
    return await find_on_this_day(
        MessageRepository(db),
        UserRepository(db),
        chat_id,
        today,
        retention_days=retention_days,
    )


async def seed_plain_day(repo, make_message, day: date = LAST_YEAR, count: int = 8) -> None:
    """A quiet day: several messages, no replies at all."""
    await repo.insert_many(
        [
            make_message(
                message_id=100 + i,
                user_id=1 + i % 3,
                username=["Ana", "Bea", "Carlos"][i % 3],
                text=f"mensaje {i}",
                ts_utc=at(9, i, day=day),
            )
            for i in range(count)
        ]
    )


async def seed_replied(repo, make_message, day: date = LAST_YEAR, **target) -> None:
    fields = {
        "message_id": 1,
        "user_id": 1,
        "username": "Ana",
        "ts_utc": at(10, day=day),
        "text": "¿Quedamos el año que viene?",
    }
    fields.update(target)
    await repo.insert_many(
        [
            make_message(**fields),
            make_message(message_id=2, user_id=2, ts_utc=at(10, 5, day), reply_to=1),
            make_message(message_id=3, user_id=3, ts_utc=at(10, 6, day), reply_to=1),
        ]
    )


async def delete(db, message_id: int) -> None:
    await db.execute(
        "UPDATE messages SET deleted_at = ? WHERE chat_id = ? AND message_id = ?",
        ("2026-01-01T00:00:00.000Z", CHAT_ID, message_id),
    )


# -- dates -----------------------------------------------------------------


def test_year_ago_is_the_same_local_date() -> None:
    assert year_ago(TODAY) == LAST_YEAR
    assert year_ago(date(2025, 3, 1)) == date(2024, 3, 1)


def test_29_february_looks_at_the_28th() -> None:
    assert year_ago(date(2028, 2, 29)) == date(2027, 2, 28)


def test_retention_window_matches_the_prune_cutoff() -> None:
    assert within_retention(TODAY, LAST_YEAR, 365)
    assert not within_retention(TODAY, LAST_YEAR, 364)
    # 2028 is a leap year, so a year ago is 366 days and outlives 365.
    assert not within_retention(date(2028, 3, 1), date(2027, 3, 1), 365)


# -- empty states ----------------------------------------------------------


async def test_less_than_a_year_of_data_is_a_clean_empty_state(db, repo, make_message) -> None:
    await seed_plain_day(repo, make_message, day=date(2026, 6, 1))
    await seed_plain_day(repo, make_message, day=TODAY)

    assert await pick(db) is None


async def test_beyond_retention_is_empty_even_before_the_prune(db, repo, make_message) -> None:
    await seed_replied(repo, make_message)

    assert await pick(db, retention_days=200) is None
    assert await pick(db, retention_days=365) is not None


async def test_pruned_message_is_never_selected(db, repo, make_message) -> None:
    await seed_replied(repo, make_message)
    await PrivacyRepository(db).retention(
        message_cutoff=date(2026, 1, 1),
        ledger_cutoff=date(2026, 1, 1),
        stats_cutoff=None,
    )

    assert await pick(db) is None


async def test_only_unquotable_messages_is_empty(db, repo, make_message) -> None:
    await repo.insert_many(
        [
            make_message(message_id=1, kind=MessageKind.PHOTO, text=None, ts_utc=at(9)),
            make_message(message_id=2, text="/stats", ts_utc=at(10)),
            make_message(message_id=3, text="   ", ts_utc=at(11)),
        ]
    )

    assert await pick(db) is None


# -- selection -------------------------------------------------------------


async def test_most_replied_is_preferred(db, repo, make_message) -> None:
    await seed_plain_day(repo, make_message)
    await seed_replied(repo, make_message)

    found = await pick(db)

    assert found is not None
    assert found.message.message_id == 1
    assert found.replies == 2
    assert found.day == LAST_YEAR


async def test_other_dates_and_chats_are_ignored(db, repo, make_message) -> None:
    await seed_replied(repo, make_message, day=date(2025, 12, 1))
    await repo.insert_many(
        [make_message(chat_id=OTHER_CHAT, message_id=50, text="ajeno", ts_utc=at(12))]
    )

    assert await pick(db) is None
    assert await pick(db, chat_id=OTHER_CHAT) is not None


async def test_fallback_picks_a_quotable_message_from_that_day(db, repo, make_message) -> None:
    await seed_plain_day(repo, make_message)

    found = await pick(db)

    assert found is not None
    assert found.replies == 0
    assert found.message.local_date == LAST_YEAR
    assert found.message.text is not None
    assert found.message.text.startswith("mensaje ")


async def test_forgotten_author_is_never_selected(db, repo, make_message) -> None:
    await seed_replied(repo, make_message)
    await PrivacyRepository(db).forget_user([CHAT_ID], 1, now=datetime.now(UTC))

    # Ana's message is gone; only the replies to it are left to fall back on.
    found = await pick(db)
    assert found is not None
    assert found.message.user_id != 1
    assert found.replies == 0


async def test_forgotten_author_is_skipped_by_the_fallback(db, repo, make_message) -> None:
    await seed_plain_day(repo, make_message)
    await PrivacyRepository(db).forget_user([CHAT_ID], 1, now=datetime.now(UTC))
    await PrivacyRepository(db).forget_user([CHAT_ID], 2, now=datetime.now(UTC))

    found = await pick(db)

    assert found is not None
    assert found.message.user_id == 3


async def test_opted_out_edited_and_deleted_are_never_selected(db, repo, make_message) -> None:
    await repo.insert_many(
        [
            make_message(message_id=1, user_id=1, text="me fui", ts_utc=at(9)),
            make_message(message_id=2, user_id=2, text="lo cambio", ts_utc=at(10)),
            make_message(message_id=3, user_id=3, text="lo borro", ts_utc=at(11)),
        ]
    )
    await UserRepository(db).set_opted_out(CHAT_ID, 1, "Ana", None, True)
    await repo.apply_edit(CHAT_ID, 2, "otra cosa", at(12))
    await delete(db, 3)

    assert await pick(db) is None


async def test_selection_is_stable_for_the_day(db, repo, make_message) -> None:
    await seed_plain_day(repo, make_message, count=20)

    first = await pick(db)
    # A message written today must not reshuffle last year's pick.
    await repo.insert_many([make_message(message_id=999, text="hoy", ts_utc=at(10, day=TODAY))])
    again = [await pick(db) for _ in range(5)]

    assert first is not None
    assert all(found is not None for found in again)
    assert {found.message.message_id for found in again if found} == {first.message.message_id}


async def test_removing_another_candidate_keeps_the_pick(db, repo, make_message) -> None:
    await seed_plain_day(repo, make_message, count=20)
    first = await pick(db)
    assert first is not None

    other = next(i for i in range(100, 120) if i != first.message.message_id)
    await delete(db, other)
    again = await pick(db)

    assert again is not None
    assert again.message.message_id == first.message.message_id


async def test_different_days_can_pick_differently(db, repo, make_message) -> None:
    picks = set()
    for offset in range(5):
        day = date(2025, 11, 1 + offset)
        await seed_plain_day(repo, make_message, day=day, count=20)
        # Ids must stay unique across days.
        await db.execute(
            "UPDATE messages SET message_id = message_id + ? WHERE local_date = ?",
            (1_000 * (offset + 1), day.isoformat()),
        )
        found = await pick(db, today=date(2026, 11, 1 + offset))
        assert found is not None
        picks.add(found.message.message_id % 1_000)

    assert len(picks) > 1


# -- rendering and the edition --------------------------------------------


def edition_context(day: date = TODAY) -> EditionContext:
    return EditionContext(chat_id=CHAT_ID, day=day, now=at(21, day=day), seed="edition")


def section(db, retention_days: int = 400) -> OnThisDaySection:
    return OnThisDaySection(MessageRepository(db), UserRepository(db), retention_days)


async def test_section_quotes_without_mentions_and_truncates(db, repo, make_message) -> None:
    await seed_replied(
        repo,
        make_message,
        username="<Ana & co>",
        handle="ana",
        text="<b>hola</b> & " + "bla " * 200,
    )

    block = await section(db).build(edition_context())

    assert block is not None
    assert "Tal día como hoy" in block
    assert "&lt;b&gt;hola&lt;/b&gt; &amp;" in block
    assert "&lt;Ana &amp; co&gt;" in block
    assert "@ana" not in block
    assert "02/12/2025" in block
    assert "2 respuestas" in block
    quote = block.split("<blockquote>")[1].split("</blockquote>")[0]
    assert quote.endswith("…")
    assert len(quote) <= QUOTE_LIMIT + 20


async def test_fallback_block_does_not_claim_replies(db, repo, make_message) -> None:
    await seed_plain_day(repo, make_message, count=1)

    block = await section(db).build(edition_context())

    assert block is not None
    assert "mensaje 0" in block
    assert "respuesta" not in block


async def test_section_is_silent_without_history(db) -> None:
    composer = EditionComposer([section(db)])

    assert await composer.compose(edition_context()) is None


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


def build_app(db, retention_days: int = 400) -> AppContext:
    settings = Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app={"db_path": "unused.db", "retention_days": retention_days},
    )
    app = AppContext.build(settings, db=db)
    app.clock = FixedClock(TODAY)  # type: ignore[assignment]
    return app


async def test_edition_job_includes_the_year_old_message(db, repo, make_message) -> None:
    await seed_replied(repo, make_message)
    bot = FakeBot()

    await JobRunner(build_app(db)).edition(SimpleNamespace(bot=bot))  # type: ignore[arg-type]

    assert len(bot.sent) == 1
    assert "Tal día como hoy" in bot.sent[0][1]
    assert "¿Quedamos el año que viene?" in bot.sent[0][1]


async def test_edition_job_posts_nothing_without_history(db) -> None:
    bot = FakeBot()

    await JobRunner(build_app(db)).edition(SimpleNamespace(bot=bot))  # type: ignore[arg-type]

    assert bot.sent == []


# -- /taldia ---------------------------------------------------------------


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.kwargs: list[dict[str, object]] = []

    async def reply_text(self, text: str, **kwargs: object) -> None:
        self.texts.append(text)
        self.kwargs.append(kwargs)


def command(chat_id: int = CHAT_ID) -> tuple[SimpleNamespace, SimpleNamespace]:
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=SimpleNamespace(id=1),
        effective_message=FakeMessage(),
    )
    return update, SimpleNamespace(args=[])


async def test_taldia_quotes_last_year_without_preview(db, repo, make_message) -> None:
    await seed_replied(repo, make_message)
    handler = MomentHandlers(build_app(db))

    update, context = command()
    await handler.on_this_day(update, context)  # type: ignore[arg-type]

    assert "¿Quedamos el año que viene?" in update.effective_message.texts[0]
    options = update.effective_message.kwargs[0]["link_preview_options"]
    assert options.is_disabled  # type: ignore[attr-defined]


async def test_taldia_says_so_kindly_when_empty(db) -> None:
    handler = MomentHandlers(build_app(db))

    update, context = command()
    await handler.on_this_day(update, context)  # type: ignore[arg-type]

    assert "no tengo nada que rescatar" in update.effective_message.texts[0]


async def test_taldia_ignores_other_chats(db) -> None:
    handler = MomentHandlers(build_app(db))

    update, context = command(chat_id=OTHER_CHAT)
    await handler.on_this_day(update, context)  # type: ignore[arg-type]

    assert update.effective_message.texts == []
