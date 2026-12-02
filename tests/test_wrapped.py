"""Statisbot Wrapped: periods, pure metrics, the service over real storage and /wrapped."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.activity import ActivityRepository
from statisbot.db.privacy import PrivacyRepository
from statisbot.db.repositories import MessageRepository, PrefsRepository, UserRepository
from statisbot.domain.activity import Activity, MemberDayActivity
from statisbot.domain.models import MessageKind
from statisbot.domain.time import ChatClock
from statisbot.domain.words import LAUGH, top_words, words_of
from statisbot.domain.wrapped import (
    Period,
    PeriodKind,
    find_couple,
    longest_thread,
    month_period,
    parse_period,
    rank_members,
    retained_window,
    year_period,
)
from statisbot.handlers.wrapped import WrappedHandlers
from statisbot.rendering.format import split_message
from statisbot.rendering.wrapped import wrapped_text
from statisbot.services.wrapped import WrappedService

CHAT_ID = -100
OTHER_CHAT = -200
MADRID = ZoneInfo("Europe/Madrid")
CLOCK = ChatClock("Europe/Madrid")
TODAY = date(2026, 12, 20)


def at(day: date, hour: int = 12, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=MADRID).astimezone(UTC)


def service(db, *, retention_days: int = 365, stats_retention_days: int | None = None):
    return WrappedService(
        MessageRepository(db),
        UserRepository(db),
        PrefsRepository(db),
        ActivityRepository(db),
        CLOCK,
        retention_days=retention_days,
        stats_retention_days=stats_retention_days,
    )


async def register(db, *people: tuple[int, str]) -> None:
    users = UserRepository(db)
    for user_id, name in people:
        await users.touch(CHAT_ID, user_id, name, None, at(TODAY))


# -- periods -------------------------------------------------------------------


def test_default_period_is_the_month_so_far() -> None:
    period = parse_period([], TODAY)

    assert period == Period(PeriodKind.MONTH, date(2026, 12, 1), TODAY, in_progress=True)
    assert period.label == "diciembre de 2026"


def test_previous_month_and_year_cross_the_new_year() -> None:
    january = date(2027, 1, 5)

    assert parse_period(["mes", "pasado"], january) == Period(
        PeriodKind.MONTH, date(2026, 12, 1), date(2026, 12, 31), in_progress=False
    )
    assert parse_period(["AÑO", "pasado"], january) == Period(
        PeriodKind.YEAR, date(2026, 1, 1), date(2026, 12, 31), in_progress=False
    )
    assert parse_period(["año"], january) == year_period(january)
    assert parse_period(["ano"], january) == year_period(january)


def test_unknown_scope_is_rejected() -> None:
    assert parse_period(["semana"], TODAY) is None
    assert parse_period(["mes", "que", "viene"], TODAY) is None
    assert parse_period(["mes", "siguiente"], TODAY) is None


def test_retained_window_is_bounded_by_retention() -> None:
    year = year_period(TODAY)

    assert retained_window(year, TODAY, None) == (date(2026, 1, 1), TODAY)
    assert retained_window(year, TODAY, 30) == (TODAY - timedelta(days=30), TODAY)
    last_year = year_period(TODAY, previous=True)
    assert retained_window(last_year, TODAY, 30) is None


# -- pure metrics --------------------------------------------------------------


def test_couple_needs_replies_in_both_directions() -> None:
    # Ana fans Bea ten times, Bea never answers: not a couple.
    assert find_couple([(1, 2)] * 10) is None
    # Self-replies are not a relationship either.
    assert find_couple([(1, 1)] * 10) is None
    # No replies at all, however much they talk side by side: nothing.
    assert find_couple([]) is None

    couple = find_couple([(1, 2)] * 3 + [(2, 1)] * 2)
    assert couple is not None
    assert (couple.first, couple.second) == (1, 2)
    assert (couple.first_to_second, couple.second_to_first) == (3, 2)


def test_balanced_pair_beats_a_lopsided_one() -> None:
    replies = [(1, 2)] * 20 + [(2, 1)] * 2 + [(3, 4)] * 4 + [(4, 3)] * 4

    couple = find_couple(replies)

    assert couple is not None
    assert (couple.first, couple.second) == (3, 4)


def day_row(user_id: int, day: date, messages: int, received: int = 0) -> MemberDayActivity:
    return MemberDayActivity(
        chat_id=CHAT_ID,
        user_id=user_id,
        local_date=day,
        activity=Activity(messages=messages, replies_received=received),
    )


def test_ranking_caps_each_day() -> None:
    flood = [day_row(1, TODAY, 500)]
    steady = [day_row(2, TODAY - timedelta(days=d), 20) for d in range(10)]

    ranked = rank_members(flood + steady)

    assert [line.user_id for line in ranked] == [2, 1]
    assert ranked[1].messages == 100
    assert ranked[0].days == 10


def test_replied_to_only_rows_do_not_rank() -> None:
    ranked = rank_members([day_row(1, TODAY, 0, received=5), day_row(2, TODAY, 1)])

    assert [line.user_id for line in ranked] == [2]


def test_words_skip_noise_and_fold_laughs() -> None:
    found = words_of("JAJAJA que @ana mira https://x.com/pizza /stats la Pizza jajajaja")

    assert found == {LAUGH, "mira", "pizza"}


def test_words_count_once_per_message() -> None:
    words = top_words(["pizza pizza pizza pizza", "sushi", "sushi hoy", "pizza"])

    assert words == (("pizza", 2), ("sushi", 2))


def test_longest_thread_follows_reply_trees(make_message) -> None:
    messages = [
        make_message(message_id=1, user_id=1, ts_utc=at(TODAY, 10)),
        make_message(message_id=2, user_id=2, ts_utc=at(TODAY, 10, 1), reply_to=1),
        make_message(message_id=3, user_id=3, ts_utc=at(TODAY, 10, 2), reply_to=2),
        make_message(message_id=4, user_id=1, ts_utc=at(TODAY, 10, 3), reply_to=2),
        # A quote from another chat and a reply to a pruned message stand alone.
        make_message(
            message_id=5,
            user_id=2,
            ts_utc=at(TODAY, 11),
            reply_to=1,
            reply_to_chat_id=OTHER_CHAT,
        ),
        make_message(message_id=6, user_id=2, ts_utc=at(TODAY, 11, 1), reply_to=999),
    ]

    thread = longest_thread(messages, CHAT_ID)

    assert thread is not None
    assert thread.root.message_id == 1
    assert (thread.size, thread.participants) == (4, 3)
    assert longest_thread(messages[:2], CHAT_ID) is None


# -- month ---------------------------------------------------------------------


async def seed_month(repo: MessageRepository, make_message) -> None:
    """A busy December: Ana and Bea answer each other, Carlos reacts."""
    rows = []
    mid = 0

    def add(user_id: int, name: str, when: datetime, **fields: object) -> int:
        nonlocal mid
        mid += 1
        rows.append(
            make_message(message_id=mid, user_id=user_id, username=name, ts_utc=when, **fields)
        )
        return mid

    for offset in range(5):
        day = date(2026, 12, 2 + offset)
        root = add(1, "Ana", at(day, 22), text="¿pizza esta noche?")
        reply = add(2, "Bea", at(day, 22, 5), text="pizza sí", reply_to=root)
        add(1, "Ana", at(day, 22, 6), text="genial jajaja", reply_to=reply)
        add(3, "Carlos", at(day, 9), kind=MessageKind.STICKER, text=None)

    star = add(3, "Carlos", at(date(2026, 12, 10), 18), text="Me caso en junio")
    for offset, (user_id, name) in enumerate(((1, "Ana"), (2, "Bea"), (1, "Ana"))):
        add(
            user_id,
            name,
            at(date(2026, 12, 10), 18, 1 + offset),
            text="¡enhorabuena!",
            reply_to=star,
        )
    await repo.insert_many(rows)


async def test_month_recap_has_every_section(db, repo, make_message) -> None:
    await seed_month(repo, make_message)
    await register(db, (1, "Ana"), (2, "Bea"), (3, "Carlos"))

    recap = await service(db).build(CHAT_ID, month_period(TODAY), TODAY)
    text = wrapped_text(recap)

    assert recap.total_messages == 24
    assert recap.active_members == 3
    assert recap.media_total == 5
    assert recap.couple is not None
    assert {recap.couple.first, recap.couple.second} == {1, 2}
    assert recap.hours[0] == (22, 15)
    assert recap.words[0] == ("pizza", 10)
    assert recap.thread is not None and recap.thread.size == 4
    assert recap.most_replied is not None and recap.most_replied.text == "Me caso en junio"

    assert "Statisbot Wrapped · diciembre de 2026</b> (en curso)" in text
    assert "24 mensajes de 3 personas" in text
    assert "5 stickers" in text
    assert "🥇 Ana" in text
    assert "22:00" in text
    assert "Ana y Bea" in text
    assert "«pizza» (10)" in text
    assert "<blockquote>Me caso en junio</blockquote>" in text
    assert "Recuentos del 01/12/2026 al 20/12/2026" in text
    assert "Palabras, hilo y mensaje citado: del 01/12/2026 al 20/12/2026" in text
    assert all(len(chunk) <= 4096 for chunk in split_message(text))


async def test_previous_month_does_not_leak_into_this_one(db, repo, make_message) -> None:
    await seed_month(repo, make_message)

    recap = await service(db).build(CHAT_ID, month_period(TODAY, previous=True), TODAY)

    assert recap.empty
    assert "Nada que contar" in wrapped_text(recap)


# -- year ----------------------------------------------------------------------


async def seed_old_scandal(repo: MessageRepository, make_message) -> None:
    february = date(2026, 2, 14)
    await repo.insert_many(
        [
            make_message(
                message_id=100,
                user_id=1,
                username="Ana",
                ts_utc=at(february, 20),
                text="Secreto de febrero",
            ),
            make_message(
                message_id=101, user_id=2, username="Bea", ts_utc=at(february, 20, 1), reply_to=100
            ),
            make_message(
                message_id=102,
                user_id=3,
                username="Carlos",
                ts_utc=at(february, 20, 2),
                reply_to=100,
            ),
            make_message(
                message_id=103, user_id=1, username="Ana", ts_utc=at(february, 20, 3), reply_to=101
            ),
            make_message(
                message_id=104, user_id=2, username="Bea", ts_utc=at(february, 20, 4), reply_to=103
            ),
            make_message(
                message_id=105, user_id=1, username="Ana", ts_utc=at(february, 20, 5), reply_to=104
            ),
        ]
    )


async def test_year_recap_counts_the_ledger_but_quotes_only_retained_text(
    db, repo, make_message
) -> None:
    await seed_old_scandal(repo, make_message)
    await seed_month(repo, make_message)
    await register(db, (1, "Ana"), (2, "Bea"), (3, "Carlos"))
    # Retention runs: February's messages are pruned, the ledger stays.
    await PrivacyRepository(db).retention(
        message_cutoff=TODAY - timedelta(days=90),
        ledger_cutoff=TODAY - timedelta(days=90),
        stats_cutoff=None,
    )

    recap = await service(db, retention_days=90).build(CHAT_ID, year_period(TODAY), TODAY)
    text = wrapped_text(recap)

    assert recap.total_messages == 24 + 6
    assert recap.stats_window == (date(2026, 1, 1), TODAY)
    assert recap.text_window == (date(2026, 9, 21), TODAY)
    assert "Secreto de febrero" not in text
    assert "Me caso en junio" in text
    assert "Statisbot Wrapped · 2026</b>" in text
    assert "Recuentos del 01/01/2026 al 20/12/2026" in text
    assert "del 21/09/2026 al 20/12/2026 (los mensajes se guardan 90 días)" in text


async def test_text_window_excludes_unpruned_old_messages_too(db, repo, make_message) -> None:
    # Retention has not run yet today; the window alone keeps old text out.
    await seed_old_scandal(repo, make_message)
    await register(db, (1, "Ana"), (2, "Bea"), (3, "Carlos"))

    recap = await service(db, retention_days=90).build(CHAT_ID, year_period(TODAY), TODAY)

    assert recap.most_replied is None
    assert recap.thread is None
    assert recap.words == ()
    assert recap.total_messages == 6
    assert recap.couple is not None


async def test_last_year_with_everything_pruned_says_so(db) -> None:
    recap = await service(db, retention_days=30, stats_retention_days=30).build(
        CHAT_ID, year_period(TODAY, previous=True), TODAY
    )
    text = wrapped_text(recap)

    assert recap.stats_window is None and recap.text_window is None
    assert "El registro de actividad de este periodo ya se borró" in text
    assert "Palabras, hilo y mensaje citado: sin datos" in text


# -- sparse group --------------------------------------------------------------


async def test_sparse_group_still_gets_a_recap(db, repo, make_message) -> None:
    await repo.insert_many(
        [
            make_message(
                message_id=1, user_id=1, username="Ana", ts_utc=at(TODAY, 9), text="¿hola?"
            ),
            make_message(
                message_id=2, user_id=1, username="Ana", ts_utc=at(TODAY, 21), text="nadie"
            ),
        ]
    )
    await register(db, (1, "Ana"))

    recap = await service(db).build(CHAT_ID, month_period(TODAY), TODAY)
    text = wrapped_text(recap)

    assert recap.total_messages == 2
    assert recap.couple is None and recap.thread is None and recap.most_replied is None
    assert "2 mensajes de 1 persona en 1 día activo" in text
    assert "🥇 Ana" in text
    assert "Desierta" in text
    assert "Hilo más largo" not in text
    assert "Mensaje más respondido" not in text


# -- privacy -------------------------------------------------------------------


async def test_forgotten_member_is_never_quoted_named_or_paired(db, repo, make_message) -> None:
    await seed_month(repo, make_message)
    await register(db, (1, "Ana"), (2, "Bea"), (3, "Carlos"))
    await PrivacyRepository(db).forget_user([CHAT_ID], 3, now=at(TODAY))
    await ActivityRepository(db).rebuild(CLOCK)

    recap = await service(db).build(CHAT_ID, month_period(TODAY), TODAY)
    text = wrapped_text(recap)

    assert "Me caso en junio" not in text
    assert "Carlos" not in text
    assert all(line.user_id != 3 for line in recap.members)


async def test_forgotten_couple_disappears(db, repo, make_message) -> None:
    await seed_month(repo, make_message)
    await register(db, (1, "Ana"), (2, "Bea"), (3, "Carlos"))
    await PrivacyRepository(db).forget_user([CHAT_ID], 2, now=at(TODAY))
    await ActivityRepository(db).rebuild(CLOCK)

    recap = await service(db).build(CHAT_ID, month_period(TODAY), TODAY)

    assert recap.couple is None
    assert "Bea" not in wrapped_text(recap)


async def test_edited_and_deleted_messages_are_not_quoted(db, repo, make_message) -> None:
    await seed_month(repo, make_message)
    await register(db, (1, "Ana"), (2, "Bea"), (3, "Carlos"))
    await repo.apply_edit(CHAT_ID, 21, "nada, era broma", at(TODAY))

    text = wrapped_text(await service(db).build(CHAT_ID, month_period(TODAY), TODAY))
    assert "nada, era broma" not in text
    assert "Me caso en junio" not in text

    await db.execute(
        "UPDATE messages SET deleted_at = ? WHERE chat_id = ?",
        ("2026-12-20T12:00:00.000Z", CHAT_ID),
    )
    text = wrapped_text(await service(db).build(CHAT_ID, month_period(TODAY), TODAY))
    assert "<blockquote>" not in text


async def test_progression_opt_out_leaves_the_ranking_and_couple(db, repo, make_message) -> None:
    await seed_month(repo, make_message)
    await register(db, (1, "Ana"), (2, "Bea"), (3, "Carlos"))
    await PrefsRepository(db).set(CHAT_ID, 1, "progression", "off", at(TODAY))

    recap = await service(db).build(CHAT_ID, month_period(TODAY), TODAY)

    assert all(line.user_id != 1 for line in recap.members)
    assert recap.couple is None


async def test_names_are_escaped(db, repo, make_message) -> None:
    await seed_month(repo, make_message)
    await register(db, (1, "<b>Ana</b>"), (2, "Bea & co"), (3, "Carlos"))

    text = wrapped_text(await service(db).build(CHAT_ID, month_period(TODAY), TODAY))

    assert "&lt;b&gt;Ana&lt;/b&gt; y Bea &amp; co" in text


# -- /wrapped and the LLM ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FixedClock(ChatClock):
    day: date = TODAY

    def today(self) -> date:
        return self.day


class ExplodingSummarizer:
    async def summarize(self, messages: object, *, chat_id: int | None = None) -> str | None:
        raise AssertionError("the recap must not need the LLM")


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


def build_app(db) -> AppContext:
    settings = Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app={"db_path": "unused.db"},
    )
    assert not settings.llm.enabled
    app = AppContext.build(settings, db=db)
    app.clock = FixedClock("Europe/Madrid")
    return app


async def test_wrapped_command_works_with_the_llm_off(db, repo, make_message) -> None:
    await seed_month(repo, make_message)
    await register(db, (1, "Ana"), (2, "Bea"), (3, "Carlos"))
    app = build_app(db)
    app.summarizer = ExplodingSummarizer()
    handler = WrappedHandlers(app)

    update, context = command()
    await handler.wrapped(update, context)  # type: ignore[arg-type]
    text = "\n".join(update.effective_message.texts)
    assert "diciembre de 2026" in text
    assert "Ana y Bea" in text
    assert "Me caso en junio" in text

    update, context = command("año")
    await handler.wrapped(update, context)  # type: ignore[arg-type]
    assert "Statisbot Wrapped · 2026" in update.effective_message.texts[0]


async def test_wrapped_rejects_unknown_scope_and_other_chats(db) -> None:
    handler = WrappedHandlers(build_app(db))

    update, context = command("semana")
    await handler.wrapped(update, context)  # type: ignore[arg-type]
    assert "/wrapped mes" in update.effective_message.texts[0]

    update, context = command(chat_id=OTHER_CHAT)
    await handler.wrapped(update, context)  # type: ignore[arg-type]
    assert update.effective_message.texts == []
