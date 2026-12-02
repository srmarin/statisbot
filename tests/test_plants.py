"""La planta: growth math, wilting, the weekly gardener, /planta, /jardin and privacy."""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.domain.plants import (
    GARDEN_CAP,
    STAGES,
    Gardener,
    PlantRules,
    best_gardeners,
    compute_plant,
    growth_on,
    stage_for,
    week_growth,
)
from statisbot.domain.time import ChatClock
from statisbot.handlers.jobs import JobRunner
from statisbot.handlers.plants import PlantHandlers, build_plant_service
from statisbot.rendering import plants as plant_rendering
from statisbot.rendering.format import split_message
from statisbot.rendering.plants import garden_text, gardener_section, plant_text
from statisbot.rendering.reports import help_text, privacy_text
from statisbot.services.plants import GardenerSection
from statisbot.services.reports import WeeklyReportTask

CHAT_ID = -100
MADRID = ZoneInfo("Europe/Madrid")
# 2026-06-01 is a Monday; the week runs to Sunday 2026-06-07.
WEEK = date(2026, 6, 1)
NEXT_MONDAY = date(2026, 6, 8)


def run(start: date, length: int) -> list[date]:
    return [start + timedelta(days=offset) for offset in range(length)]


def local(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=MADRID).astimezone(UTC)


# -- pure growth math ---------------------------------------------------------


def test_growth_is_monotonic_and_rises_on_every_active_day() -> None:
    start = date(2026, 5, 1)
    days = run(start, 10) + run(start + timedelta(days=20), 5)

    previous = 0
    for offset in range(40):
        today = start + timedelta(days=offset)
        growth = growth_on(days, today)
        assert growth >= previous
        if today in days:
            assert growth > previous
        else:
            assert growth == previous
        previous = growth


def test_a_streak_doubles_the_daily_growth_from_the_third_day() -> None:
    start = date(2026, 6, 1)
    # Days 1 and 2 give one point each; from day 3 the streak gives two.
    assert [growth_on(run(start, 5), start + timedelta(days=n)) for n in range(5)] == [
        1,
        2,
        4,
        6,
        8,
    ]
    # Alternate days never build a streak.
    alternate = [start + timedelta(days=2 * n) for n in range(5)]
    assert growth_on(alternate, start + timedelta(days=10)) == 5


def test_a_plant_wilts_after_the_configured_gap_and_recovers() -> None:
    rules = PlantRules(wilt_after_days=3)
    start = date(2026, 6, 1)
    days = run(start, 5)
    last = start + timedelta(days=4)
    grown = compute_plant(1, days, last, rules)
    assert not grown.wilted
    assert grown.growth == 8

    two_idle = compute_plant(1, days, last + timedelta(days=2), rules)
    assert not two_idle.wilted
    three_idle = compute_plant(1, days, last + timedelta(days=3), rules)
    assert three_idle.wilted
    assert three_idle.idle_days == 3
    # Wilting is gentle: nothing grown is lost.
    assert three_idle.growth == grown.growth
    assert three_idle.stage == grown.stage

    back = last + timedelta(days=10)
    revived = compute_plant(1, [*days, back], back, rules)
    assert not revived.wilted
    assert revived.growth == grown.growth + 1
    assert revived.streak == 1

    # And it keeps growing once a new streak builds up.
    again = run(back, 3)
    assert compute_plant(1, [*days, *again], again[-1], rules).growth == grown.growth + 4


def test_a_member_who_never_spoke_has_a_seed_that_does_not_wilt() -> None:
    plant = compute_plant(1, [], date(2026, 6, 1))

    assert plant.growth == 0
    assert plant.stage.name == "Semilla"
    assert not plant.wilted


def test_future_dates_and_duplicates_are_ignored() -> None:
    today = date(2026, 6, 10)
    plant = compute_plant(1, [today, today, today + timedelta(days=1)], today)

    assert plant.growth == 1
    assert plant.active_days == 1


def test_stages_are_ascending_and_each_has_a_drawing() -> None:
    thresholds = [stage.min_growth for stage in STAGES]
    assert thresholds == sorted(set(thresholds))
    assert len(plant_rendering._ART) == len(STAGES)
    assert stage_for(0).name == "Semilla"
    assert stage_for(1).name == "Brote"
    assert stage_for(10_000) == STAGES[-1]


def test_wilt_days_must_be_positive() -> None:
    with pytest.raises(ValueError):
        PlantRules(wilt_after_days=0)
    with pytest.raises(ValidationError):
        Settings(app={"plant_wilt_days": 0})
    assert Settings().app.plant_wilt_days == 4


# -- the weekly gardener ------------------------------------------------------


def test_the_gardener_is_the_weekly_delta_not_the_age() -> None:
    # An old tree that spoke once this week against a newcomer who wrote daily.
    old = [*run(WEEK - timedelta(days=200), 199), WEEK + timedelta(days=2)]
    new = run(WEEK, 7)

    assert growth_on(old, WEEK + timedelta(days=6)) > growth_on(new, WEEK + timedelta(days=6))
    gains = {1: week_growth(old, WEEK), 2: week_growth(new, WEEK)}
    assert gains == {1: 1, 2: 12}
    assert best_gardeners(gains) == (Gardener(2, 12),)


def test_the_gardener_ignores_days_outside_the_week() -> None:
    days = run(WEEK - timedelta(days=3), 3) + run(NEXT_MONDAY, 5)

    assert week_growth(days, WEEK) == 0


def test_a_streak_carried_into_the_week_counts_from_its_first_day() -> None:
    # Saturday and Sunday before plus Monday: Monday is already day 3.
    days = run(WEEK - timedelta(days=2), 3)

    assert week_growth(days, WEEK) == 2


def test_ties_share_the_crown_and_a_still_week_crowns_nobody() -> None:
    assert best_gardeners({3: 5, 1: 5, 2: 4}) == (Gardener(1, 5), Gardener(3, 5))
    assert best_gardeners({1: 0, 2: 0}) == ()
    assert best_gardeners({}) == ()


# -- with the database --------------------------------------------------------


def settings(tmp_path: Path, **app: object) -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app={"db_path": tmp_path / "live.db", **app},
    )


@dataclass(frozen=True)
class FrozenClock(ChatClock):
    at: datetime = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self.at


def build_app(db, tmp_path: Path, now: datetime, **app: object) -> AppContext:
    context = AppContext.build(settings(tmp_path, **app), db=db)
    context.clock = FrozenClock("Europe/Madrid", now)
    return context


async def seed(
    app: AppContext,
    make_message,
    spoken: list[tuple[int, datetime]],
    names: dict[int, str] | None = None,
) -> None:
    messages = [
        make_message(message_id=index, user_id=user_id, username=f"user{user_id}", ts_utc=ts)
        for index, (user_id, ts) in enumerate(spoken, start=1)
    ]
    await app.messages.insert_many(messages)
    for user_id in sorted({user_id for user_id, _ in spoken}):
        name = (names or {}).get(user_id, f"user{user_id}")
        await app.users.touch(CHAT_ID, user_id, name, None, spoken[0][1])


def daily(user_id: int, days: list[date], hour: int = 12) -> list[tuple[int, datetime]]:
    return [(user_id, local(day, hour)) for day in days]


async def test_plants_follow_progression_off_and_forget(db, make_message, tmp_path) -> None:
    today = date(2026, 6, 10)
    app = build_app(db, tmp_path, local(today, 20))
    days = run(today - timedelta(days=4), 5)
    await seed(app, make_message, daily(1, days) + daily(2, days) + daily(3, days))
    service = build_plant_service(app)

    assert [plant.user_id for plant in await service.for_chat(CHAT_ID, today)] == [1, 2, 3]

    await app.privacy.opt_out_progression(CHAT_ID, 1)
    await app.privacy.forget_user([CHAT_ID], 2)

    assert [plant.user_id for plant in await service.for_chat(CHAT_ID, today)] == [3]
    assert await service.for_member(CHAT_ID, 1, today) is None
    # Coming back starts from scratch: the old days were deleted, not hidden.
    await app.privacy.enable_progression(CHAT_ID, 1)
    found = await service.for_member(CHAT_ID, 1, today)
    assert found is not None
    assert found[0].growth == 0


async def test_being_replied_to_does_not_water_a_plant(db, make_message, tmp_path) -> None:
    today = date(2026, 6, 10)
    app = build_app(db, tmp_path, local(today, 20))
    await app.messages.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=local(today - timedelta(days=1), 12)),
            make_message(message_id=2, user_id=2, ts_utc=local(today, 12), reply_to=1),
        ]
    )

    found = await build_plant_service(app).for_member(CHAT_ID, 1, today)

    assert found is not None
    assert found[0].active_days == 1


async def test_gardeners_read_nothing_after_sunday(db, make_message, tmp_path) -> None:
    tuesday = NEXT_MONDAY + timedelta(days=1)
    app = build_app(db, tmp_path, local(tuesday, 9))
    spoken = daily(1, run(WEEK, 4)) + daily(2, run(WEEK, 3))
    # User 2 writes a lot on Monday and Tuesday of the following week.
    spoken += daily(2, [NEXT_MONDAY, tuesday]) + daily(2, [NEXT_MONDAY], hour=18)
    await seed(app, make_message, spoken)

    crowned = await build_plant_service(app).gardeners(CHAT_ID, WEEK)

    assert crowned == (Gardener(1, 6),)


async def test_weekly_report_crowns_the_gardener(db, make_message, tmp_path) -> None:
    app = build_app(db, tmp_path, local(NEXT_MONDAY, 0, 1))
    weird = "<b>Ana</b> & co"
    await seed(
        app,
        make_message,
        daily(1, run(WEEK, 7)) + daily(2, run(WEEK, 2)),
        names={1: weird},
    )

    task = WeeklyReportTask(app.messages, sections=[GardenerSection(build_plant_service(app))])
    await task.compute(CHAT_ID, WEEK, random.Random(0))
    report = await task.render(CHAT_ID, WEEK)

    assert "👑 <b>Mejor jardinero de la semana</b>: &lt;b&gt;Ana&lt;/b&gt; &amp; co (+12" in report
    assert report.rstrip().endswith("¡Que el ritmo no pare!")
    assert len(split_message(report)) == 1


async def test_weekly_report_survives_a_broken_section(db, tmp_path) -> None:
    class Broken:
        name = "broken"

        async def build(self, chat_id: int, week_start: date) -> str | None:
            raise RuntimeError("boom")

    app = build_app(db, tmp_path, local(NEXT_MONDAY, 0, 1))
    task = WeeklyReportTask(app.messages, sections=[Broken()])

    assert "Resumen del chat semanal" in await task.render(CHAT_ID, WEEK)


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: object) -> None:
        self.sent.append((chat_id, text))


async def test_monday_job_includes_the_gardener(db, make_message, tmp_path) -> None:
    app = build_app(db, tmp_path, local(NEXT_MONDAY, 0, 0) + timedelta(seconds=5))
    await seed(app, make_message, daily(1, run(WEEK, 3)))
    bot = FakeBot()

    await JobRunner(app).weekly(SimpleNamespace(bot=bot))  # type: ignore[arg-type]

    (report,) = [text for _, text in bot.sent if "Resumen del chat semanal" in text]
    assert "Mejor jardinero de la semana</b>: user1 (+4 puntos)" in report


# -- rendering ----------------------------------------------------------------


def test_garden_fits_one_telegram_message_for_a_big_group() -> None:
    today = date(2026, 6, 10)
    plants = [
        compute_plant(user_id, run(today - timedelta(days=user_id), user_id % 40 + 1), today)
        for user_id in range(1, 201)
    ]
    long_name = "Nombre larguísimo 🌵 " * 7
    names = dict.fromkeys(range(1, 201), long_name)

    text = garden_text(plants, names, last_week=[Gardener(1, 9), Gardener(2, 9)])

    assert len(split_message(text)) == 1
    plant_lines = [line for line in text.splitlines() if "Nombre" in line and "👑" not in line]
    assert len(plant_lines) == GARDEN_CAP
    assert f"…y {200 - GARDEN_CAP} plantas más." in text
    assert "cada uno" in text


def test_garden_marks_wilted_plants_and_handles_an_empty_chat() -> None:
    today = date(2026, 6, 10)
    wilted = compute_plant(1, run(today - timedelta(days=20), 3), today)
    healthy = compute_plant(2, [today], today)

    text = garden_text([wilted, healthy], {1: "Ana", 2: "Luis"})

    assert "🥀 Ana · Brote · 4 · mustia" in text
    assert "🌱 Luis · Brote · 1" in text
    assert "jardinero" not in text
    assert "vacío" in garden_text([], {})


def test_plant_text_explains_progress_wilting_and_opt_out() -> None:
    today = date(2026, 6, 10)
    plant = compute_plant(1, run(today - timedelta(days=12), 5), today)

    text = plant_text(plant, "Ana <3", gained_this_week=0)

    assert "La planta de Ana &lt;3" in text
    assert "<pre>" in text
    assert "<b>Plantita</b> · 8 puntos de crecimiento" in text
    assert "Le faltan 7 puntos para Arbusto." in text
    assert "mustia" in text
    assert "No pierde lo crecido" in text
    assert "/progreso on" in plant_text(None, "")
    assert "semilla" in plant_text(compute_plant(1, [], today), "Ana")


def test_gardener_section_is_silent_without_growth() -> None:
    assert gardener_section((), {}) is None
    assert gardener_section([Gardener(1, 1)], {1: "Ana"}) == (
        "👑 <b>Mejor jardinero de la semana</b>: Ana (+1 punto)"
    )


def test_help_and_privacy_mention_the_plant() -> None:
    assert "/planta" in help_text()
    assert "/jardin" in help_text()
    privacy = privacy_text(365, "zdr_strict")
    assert "/planta" in privacy
    assert "/progreso off" in privacy


# -- handlers -----------------------------------------------------------------


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def reply_text(self, text: str, **kwargs: object) -> None:
        self.texts.append(text)


def fake_update(user_id: int = 1) -> SimpleNamespace:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=CHAT_ID),
        effective_user=SimpleNamespace(id=user_id),
        effective_message=FakeMessage(),
    )


async def test_planta_shows_the_callers_plant_and_weekly_gain(db, make_message, tmp_path) -> None:
    wednesday = NEXT_MONDAY + timedelta(days=2)
    app = build_app(db, tmp_path, local(wednesday, 20))
    await seed(app, make_message, daily(1, run(WEEK + timedelta(days=5), 5)))

    update = fake_update()
    await PlantHandlers(app).plant(update, SimpleNamespace(args=[]))  # type: ignore[arg-type]

    (text,) = update.effective_message.texts
    assert "La planta de user1" in text
    assert "<b>Plantita</b> · 8 puntos" in text
    # Sat, Sun last week: 1 + 1; Mon, Tue, Wed this week: 2 + 2 + 2.
    assert "Esta semana: +6" in text
    assert "racha de 5 días" in text


async def test_planta_with_progression_off(db, make_message, tmp_path) -> None:
    today = date(2026, 6, 10)
    app = build_app(db, tmp_path, local(today, 20))
    await seed(app, make_message, daily(1, [today]))
    await app.privacy.opt_out_progression(CHAT_ID, 1)

    update = fake_update()
    await PlantHandlers(app).plant(update, SimpleNamespace(args=[]))  # type: ignore[arg-type]

    assert "progreso desactivado" in update.effective_message.texts[0]


async def test_jardin_lists_plants_and_last_weeks_gardener(db, make_message, tmp_path) -> None:
    wednesday = NEXT_MONDAY + timedelta(days=2)
    app = build_app(db, tmp_path, local(wednesday, 20), plant_wilt_days=2)
    spoken = daily(1, run(WEEK - timedelta(days=30), 20)) + daily(2, run(WEEK, 7))
    await seed(app, make_message, spoken, names={1: "Ana", 2: "Luis"})

    update = fake_update()
    await PlantHandlers(app).garden(update, SimpleNamespace(args=[]))  # type: ignore[arg-type]

    (text,) = update.effective_message.texts
    assert text.index("Ana") < text.index("Luis")
    assert "🥀 Ana" in text  # configured to wilt after 2 silent days
    assert "👑 Mejor jardinero de la semana pasada: Luis (+12 puntos)" in text
