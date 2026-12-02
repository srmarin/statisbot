"""/sorteo: argument parsing, tickets, the seeded draw and the handler."""

from __future__ import annotations

import random
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from telegram import MessageEntity, User

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.domain.raffle import (
    RAFFLE_WINDOW_DAYS,
    Entrant,
    RaffleMode,
    draw,
    parse_raffle_args,
    tickets_for,
)
from statisbot.handlers.raffle import RaffleHandlers

CHAT_ID = -100
OTHER_CHAT = -200
MADRID = ZoneInfo("Europe/Madrid")
TODAY = date(2026, 6, 10)
BOT_ID = 999


def local(day: date, hour: int = 12) -> datetime:
    return datetime.combine(day, time(hour), tzinfo=MADRID).astimezone(UTC)


# -- parsing ------------------------------------------------------------------


def test_parse_handles_and_flags() -> None:
    request = parse_raffle_args(["@ana,", "@Bea", "@ana", "sin", "MÍ", "Cruel"])

    assert request.handles == ("ana", "Bea")
    assert request.exclude_requester
    assert request.mode is RaffleMode.CRUEL


@pytest.mark.parametrize("args", [["-yo"], ["sin", "mi"], ["sinmí"], ["sin", "yo"]])
def test_every_spelling_of_leave_me_out(args: list[str]) -> None:
    assert parse_raffle_args(args).exclude_requester


def test_defaults_are_everyone_fair_and_me_included() -> None:
    request = parse_raffle_args([])

    assert request.handles == ()
    assert not request.exclude_requester
    assert request.mode is RaffleMode.FAIR
    # "sin" alone, or followed by something else, is just a word.
    assert not parse_raffle_args(["sin", "prisa"]).exclude_requester


# -- tickets and draw ---------------------------------------------------------


def test_fair_mode_gives_one_ticket_each_sorted_by_id() -> None:
    entrants = tickets_for([3, 1, 2, 1], {1: 14, 2: 0}, RaffleMode.FAIR)

    assert entrants == (Entrant(1, 1), Entrant(2, 1), Entrant(3, 1))


def test_cruel_mode_adds_a_ticket_per_silent_day() -> None:
    entrants = tickets_for([1, 2, 3], {1: RAFFLE_WINDOW_DAYS, 2: 4, 3: 99}, RaffleMode.CRUEL)

    # Always active: 1 ticket. Four active days: 1 + 10. Absent: 1 + 14.
    assert entrants == (Entrant(1, 1), Entrant(2, 11), Entrant(3, 1))
    assert tickets_for([4], {}, RaffleMode.CRUEL) == (Entrant(4, 1 + RAFFLE_WINDOW_DAYS),)


def test_seeded_draw_is_reproducible() -> None:
    entrants = tickets_for(range(1, 8), {}, RaffleMode.FAIR)

    first = [draw(entrants, random.Random(42)).user_id for _ in range(5)]
    second = [draw(entrants, random.Random(42)).user_id for _ in range(5)]

    assert first == second


def test_fair_draw_does_not_favour_the_first_name() -> None:
    entrants = tickets_for([1, 2, 3], {}, RaffleMode.FAIR)
    rng = random.Random(1)

    wins = Counter(draw(entrants, rng).user_id for _ in range(6000))

    assert set(wins) == {1, 2, 3}
    for count in wins.values():
        assert 1800 < count < 2200


def test_cruel_draw_follows_the_tickets() -> None:
    entrants = (Entrant(1, 1), Entrant(2, 9))
    rng = random.Random(3)

    wins = Counter(draw(entrants, rng).user_id for _ in range(5000))

    assert 0.85 < wins[2] / 5000 < 0.95


def test_draw_from_nobody_is_an_error() -> None:
    with pytest.raises(ValueError):
        draw((), random.Random(0))


# -- /sorteo --------------------------------------------------------------------


class FixedClock:
    def now(self) -> datetime:
        return local(TODAY, 20)

    def today(self) -> date:
        return TODAY


class FakeMessage:
    def __init__(self, entities: tuple[MessageEntity, ...] = ()) -> None:
        self.texts: list[str] = []
        self.entities = entities

    async def reply_text(self, text: str, **kwargs: object) -> None:
        self.texts.append(text)


def settings(tmp_path: Path) -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app={"db_path": tmp_path / "live.db"},
    )


async def build_app(db, make_message, tmp_path: Path) -> AppContext:
    """Ana (1) every day, Bea (2) on two days, Carlos (3) once; Dani (4) did
    /forget and Eva (5) turned /progreso off, both after speaking."""
    app = AppContext.build(settings(tmp_path), db=db)
    app.clock = FixedClock()  # type: ignore[assignment]
    spoken = [(1, TODAY - timedelta(days=offset)) for offset in range(RAFFLE_WINDOW_DAYS)]
    spoken += [(2, TODAY), (2, TODAY - timedelta(days=3)), (3, TODAY - timedelta(days=5))]
    spoken += [(4, TODAY), (5, TODAY)]
    # Old enough to be outside the window: not "recently active".
    spoken += [(6, TODAY - timedelta(days=RAFFLE_WINDOW_DAYS))]
    names = {1: "Ana", 2: "Bea", 3: "Carlos", 4: "Dani", 5: "Eva", 6: "Fede"}
    await app.messages.insert_many(
        [
            make_message(
                message_id=index,
                user_id=user_id,
                username=names[user_id],
                handle=names[user_id].lower(),
                ts_utc=local(day),
            )
            for index, (user_id, day) in enumerate(spoken, start=1)
        ]
    )
    for user_id, name in names.items():
        await app.users.touch(CHAT_ID, user_id, name, name.lower(), local(TODAY))
    await app.users.set_opted_out(CHAT_ID, 4, "Dani", "dani", True)
    await app.prefs.set(CHAT_ID, 5, "progression", "off", local(TODAY))
    return app


async def sorteo(
    app: AppContext,
    *args: str,
    seed: int = 0,
    user_id: int = 1,
    chat_id: int = CHAT_ID,
    entities: tuple[MessageEntity, ...] = (),
) -> str:
    handler = RaffleHandlers(app, rng=random.Random(seed))
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=SimpleNamespace(id=user_id),
        effective_message=FakeMessage(entities),
    )
    context = SimpleNamespace(args=list(args), bot=SimpleNamespace(id=BOT_ID))
    await handler.raffle(update, context)  # type: ignore[arg-type]
    texts = update.effective_message.texts
    assert len(texts) <= 1  # one message, suspense included
    return texts[0] if texts else ""


def winner(text: str) -> str:
    return text.rsplit("Le toca a <b>", 1)[1].split("</b>", 1)[0]


async def test_whole_group_draw_never_includes_opted_out_members(
    db, make_message, tmp_path
) -> None:
    app = await build_app(db, make_message, tmp_path)

    winners = set()
    for seed in range(40):
        text = await sorteo(app, seed=seed)
        assert "Modo justo" in text
        assert "En el bombo (3): Ana, Bea, Carlos" in text
        for absent in ("Dani", "Eva", "Fede"):
            assert absent not in text
        winners.add(winner(text))

    assert winners == {"Ana", "Bea", "Carlos"}


async def test_same_seed_same_result(db, make_message, tmp_path) -> None:
    app = await build_app(db, make_message, tmp_path)

    assert await sorteo(app, "cruel", seed=7) == await sorteo(app, "cruel", seed=7)


async def test_one_participant_wins_without_suspense(db, make_message, tmp_path) -> None:
    app = await build_app(db, make_message, tmp_path)

    text = await sorteo(app, "@bea")

    assert "En el bombo (1): Bea" in text
    assert "Solo había una papeleta" in text
    assert winner(text) == "Bea"


async def test_named_opted_out_members_are_dropped_without_being_named(
    db, make_message, tmp_path
) -> None:
    app = await build_app(db, make_message, tmp_path)

    text = await sorteo(app, "@ana", "@dani", "@eva", "@nadie")

    assert "En el bombo (1): Ana" in text
    assert "3 menciones fuera" in text
    assert "Dani" not in text and "Eva" not in text and "nadie" not in text

    only_opted_out = await sorteo(app, "@dani")
    assert "Nadie de esa lista" in only_opted_out
    assert "Dani" not in only_opted_out


async def test_sin_mi_leaves_the_requester_out(db, make_message, tmp_path) -> None:
    app = await build_app(db, make_message, tmp_path)

    text = await sorteo(app, "sin", "mí", user_id=1)
    assert "En el bombo (2): Bea, Carlos" in text

    named = await sorteo(app, "@ana", "@bea", "-yo", user_id=1)
    assert "En el bombo (1): Bea" in named
    assert "fuera" not in named


async def test_cruel_mode_is_labelled_and_shows_tickets(db, make_message, tmp_path) -> None:
    app = await build_app(db, make_message, tmp_path)

    text = await sorteo(app, "cruel")

    assert "Modo cruel" in text
    assert "ponderado por inactividad" in text
    assert "Carlos (14 papeletas), Bea (13 papeletas), Ana (1 papeleta)" in text


async def test_text_mentions_count_and_bots_never_enter(db, make_message, tmp_path) -> None:
    app = await build_app(db, make_message, tmp_path)
    gema = User(id=7, first_name="Gema <3", is_bot=False)
    robot = User(id=8, first_name="Robot", is_bot=True)
    entities = (
        MessageEntity(type=MessageEntity.TEXT_MENTION, offset=8, length=4, user=gema),
        MessageEntity(type=MessageEntity.TEXT_MENTION, offset=13, length=5, user=robot),
    )

    text = await sorteo(app, "Gema", "Robot", entities=entities)

    # Never seen, so no stored name: the mention's own name, escaped.
    assert "En el bombo (1): Gema &lt;3" in text
    assert "1 mención fuera" in text
    assert "Robot" not in text


async def test_the_bot_itself_is_never_drawn(db, make_message, tmp_path) -> None:
    app = await build_app(db, make_message, tmp_path)
    await app.users.touch(CHAT_ID, BOT_ID, "Statisbot", "statisbot", local(TODAY))

    assert "Nadie de esa lista" in await sorteo(app, "@statisbot")


async def test_names_are_escaped(db, make_message, tmp_path) -> None:
    app = await build_app(db, make_message, tmp_path)
    await app.users.touch(CHAT_ID, 2, "<i>Bea</i>", "bea", local(TODAY))

    text = await sorteo(app, "@bea")

    assert "&lt;i&gt;Bea&lt;/i&gt;" in text
    assert "<i>Bea</i>" not in text


async def test_empty_chat_and_other_chats(db, tmp_path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    app.clock = FixedClock()  # type: ignore[assignment]

    assert "No hay nadie para el sorteo" in await sorteo(app)
    assert await sorteo(app, chat_id=OTHER_CHAT) == ""
