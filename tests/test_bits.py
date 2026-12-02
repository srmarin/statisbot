"""Small recurring bits: mapa de calor, palabra de la semana and modo silencio."""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from statisbot.bot import build_application
from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.privacy import PrivacyRepository
from statisbot.domain.heatmap import (
    HeatmapScope,
    grid_total,
    heat_grid,
    parse_scope,
    peak_cell,
)
from statisbot.domain.silence import is_waking, period_key, silence_due, waking_seconds
from statisbot.domain.time import ChatClock
from statisbot.domain.words import LAUGH, words_of
from statisbot.handlers.bits import BitsHandlers, bits_weekly_sections, build_silence_service
from statisbot.handlers.jobs import JobRunner
from statisbot.rendering.bits import DEAD_CHAT_LINES, word_of_week_section, word_of_week_text
from statisbot.rendering.format import split_message
from statisbot.services.bits import WordOfWeekSection, WordOfWeekService
from statisbot.services.charts import render_heatmap
from statisbot.services.reports import WeeklyReportTask

CHAT_ID = -100
OTHER_CHAT = -200
MADRID = ZoneInfo("Europe/Madrid")
CLOCK = ChatClock("Europe/Madrid")
WEEK = date(2026, 11, 23)  # a Monday
WEDNESDAY = WEEK + timedelta(days=2)
PNG = b"\x89PNG\r\n\x1a\n"


def at(day: date, hour: int = 12, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=MADRID).astimezone(UTC)


@dataclass(frozen=True)
class FrozenClock(ChatClock):
    at: datetime = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self.at


def settings(tmp_path: Path, **bits: object) -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID, OTHER_CHAT}},
        app={"db_path": tmp_path / "live.db"},
        bits=bits,
    )


def build_app(db, tmp_path: Path, now: datetime, **bits: object) -> AppContext:
    app = AppContext.build(settings(tmp_path, **bits), db=db)
    app.clock = FrozenClock("Europe/Madrid", now)
    return app


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.photos: list[tuple[bytes, str | None]] = []

    async def reply_text(self, text: str, **kwargs) -> None:
        self.texts.append(text)

    async def reply_photo(self, photo: bytes, caption: str | None = None, **kwargs) -> None:
        self.photos.append((photo, caption))


def fake_update(chat_id: int = CHAT_ID) -> SimpleNamespace:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=SimpleNamespace(id=1),
        effective_message=FakeMessage(),
    )


class Outbox:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[tuple[int, str]] = []
        self.fail = fail

    async def __call__(self, chat_id: int, text: str) -> None:
        if self.fail:
            raise RuntimeError("telegram is down")
        self.sent.append((chat_id, text))


# -- mapa de calor -------------------------------------------------------------


def test_scope_defaults_to_the_last_seven_days() -> None:
    window = parse_scope([], WEDNESDAY)
    assert window is not None
    assert window.scope is HeatmapScope.WEEK
    assert (window.start, window.end) == (WEDNESDAY - timedelta(days=6), WEDNESDAY)

    month = parse_scope(["MES"], WEDNESDAY)
    assert month is not None
    assert month.start == WEDNESDAY - timedelta(days=29)

    assert parse_scope(["año"], WEDNESDAY) is None
    assert parse_scope(["semana", "mes"], WEDNESDAY) is None


def test_grid_puts_each_message_in_its_local_weekday_and_hour() -> None:
    # 23:30 in Madrid is already the next UTC hour but still Wednesday locally.
    grid = heat_grid([at(WEDNESDAY, 23, 30), at(WEDNESDAY, 23, 45), at(WEDNESDAY, 9)], CLOCK)

    assert grid[2][23] == 2
    assert grid[2][9] == 1
    assert grid_total(grid) == 3
    assert peak_cell(grid) == (2, 23, 2)


def test_empty_grid_has_no_peak() -> None:
    grid = heat_grid([], CLOCK)
    assert grid_total(grid) == 0
    assert peak_cell(grid) is None


def test_heatmap_renders_a_week_with_a_single_active_day() -> None:
    grid = heat_grid([at(WEDNESDAY, 21)], CLOCK)
    png = render_heatmap(grid, title="Mapa", row_labels=["l", "m", "x", "j", "v", "s", "d"])
    assert png.startswith(PNG)

    blank = render_heatmap(heat_grid([], CLOCK), title="Nada", row_labels=["l"] * 7)
    assert blank.startswith(PNG)


async def test_mapa_draws_a_single_active_day_from_the_ledger(db, tmp_path, make_message) -> None:
    app = build_app(db, tmp_path, at(WEDNESDAY, 22))
    await app.messages.insert_many(
        [
            make_message(chat_id=CHAT_ID, message_id=1, ts_utc=at(WEDNESDAY, 21)),
            make_message(chat_id=CHAT_ID, message_id=2, user_id=2, ts_utc=at(WEDNESDAY, 21, 5)),
            make_message(chat_id=OTHER_CHAT, message_id=3, ts_utc=at(WEDNESDAY - timedelta(1), 8)),
        ]
    )
    update = fake_update()

    await BitsHandlers(app).heatmap(update, SimpleNamespace(args=[]))

    [(png, caption)] = update.effective_message.photos
    assert png.startswith(PNG)
    assert caption is not None
    assert "2 mensajes" in caption
    assert "los miércoles a las 21:00 (2)" in caption


async def test_mapa_empty_unknown_and_disabled(db, tmp_path) -> None:
    app = build_app(db, tmp_path, at(WEDNESDAY, 22))
    empty = fake_update()
    await BitsHandlers(app).heatmap(empty, SimpleNamespace(args=["mes"]))
    assert "últimos 30 días" in empty.effective_message.texts[0]

    unknown = fake_update()
    await BitsHandlers(app).heatmap(unknown, SimpleNamespace(args=["siglo"]))
    assert "/mapa semana" in unknown.effective_message.texts[0]

    off = build_app(db, tmp_path, at(WEDNESDAY, 22), heatmap=False)
    disabled = fake_update()
    await BitsHandlers(off).heatmap(disabled, SimpleNamespace(args=[]))
    assert "apagado" in disabled.effective_message.texts[0]
    assert disabled.effective_message.photos == []


# -- palabra de la semana ------------------------------------------------------


def test_extraction_shared_with_wrapped_skips_stopwords_and_noise() -> None:
    found = words_of("Que PIZZA la de @ana en https://x.com/sushi /stats y para todos jajaja")
    assert found == {"pizza", LAUGH}


async def seed_words(app: AppContext, make_message, texts: list[tuple[int, str]], day: date):
    await app.messages.insert_many(
        [
            make_message(
                chat_id=CHAT_ID,
                message_id=index,
                user_id=user_id,
                username=f"user{user_id}",
                ts_utc=at(day, 10, index % 60),
                text=text,
            )
            for index, (user_id, text) in enumerate(texts, start=1)
        ]
    )


async def test_word_of_the_week_ignores_stopwords_laughs_floods_and_opt_outs(
    db, tmp_path, make_message
) -> None:
    app = build_app(db, tmp_path, at(WEEK + timedelta(days=7), 0, 1))
    await seed_words(
        app,
        make_message,
        [
            (1, "que de la que de la"),
            (2, "que de la jajaja"),
            (3, "jajaja jajajaja"),
            (1, "jajajajaja"),
            (1, "paella paella paella"),  # counts once: one message
            (2, "paella"),
            (3, "croquetas"),
            (1, "croquetas"),
            (2, "croquetas otra vez"),
            (4, "secreto secreto"),
            (4, "secreto"),
            (4, "secreto"),
        ],
        WEEK + timedelta(days=1),
    )
    await app.users.set_opted_out(CHAT_ID, 4, "user4", None, True)

    words = await WordOfWeekService(app.messages, app.users).words(
        CHAT_ID, WEEK, WEEK + timedelta(days=6)
    )

    assert words == (("croquetas", 3), ("paella", 2))


async def test_word_section_escapes_and_only_reads_its_week(db, tmp_path, make_message) -> None:
    app = build_app(db, tmp_path, at(WEEK + timedelta(days=8), 0, 1))
    await seed_words(app, make_message, [(1, "croquetas"), (2, "croquetas")], WEEK)
    # Next Monday's chatter must not change last week's word.
    await app.messages.insert_many(
        [
            make_message(chat_id=CHAT_ID, message_id=100 + i, ts_utc=at(WEEK + timedelta(7)))
            for i in range(5)
        ]
    )

    block = await WordOfWeekSection(WordOfWeekService(app.messages, app.users)).build(CHAT_ID, WEEK)
    assert block == "🗣️ <b>Palabra de la semana</b>\n«<b>croquetas</b>», en 2 mensajes"

    # The tokenizer never yields markup, but the renderer escapes regardless.
    rendered = word_of_week_section([("<b>&", 3), ("<i>", 2)])
    assert rendered is not None
    assert "«<b>&lt;b&gt;&amp;</b>»" in rendered
    assert "&lt;i&gt; (2)" in rendered
    assert word_of_week_section([]) is None
    assert "&lt;script&gt;" in word_of_week_text([("<script>", 2)], WEEK, WEDNESDAY)


async def test_weekly_report_carries_the_word_section(db, tmp_path, make_message) -> None:
    app = build_app(db, tmp_path, at(WEEK + timedelta(days=7), 0, 1))
    await seed_words(app, make_message, [(1, "croquetas"), (2, "croquetas ricas")], WEEK)

    task = WeeklyReportTask(app.messages, sections=bits_weekly_sections(app))
    await task.compute(CHAT_ID, WEEK, random.Random(0))
    report = await task.render(CHAT_ID, WEEK)

    assert "Palabra de la semana" in report
    assert "«<b>croquetas</b>»" in report
    assert len(split_message(report)) == 1


async def test_palabra_command_and_disabled(db, tmp_path, make_message) -> None:
    app = build_app(db, tmp_path, at(WEDNESDAY, 20))
    await seed_words(app, make_message, [(1, "croquetas"), (2, "croquetas")], WEEK)

    update = fake_update()
    await BitsHandlers(app).word(update, SimpleNamespace(args=[]))
    assert "De momento gana «<b>croquetas</b>»" in update.effective_message.texts[0]

    nothing = build_app(db, tmp_path, at(WEEK + timedelta(days=7), 20))
    empty = fake_update()
    await BitsHandlers(nothing).word(empty, SimpleNamespace(args=[]))
    assert "nadie repite nada" in empty.effective_message.texts[0]

    off = build_app(db, tmp_path, at(WEDNESDAY, 20), word_of_week=False)
    disabled = fake_update()
    await BitsHandlers(off).word(disabled, SimpleNamespace(args=[]))
    assert "apagado" in disabled.effective_message.texts[0]


# -- modo silencio: the pure part ----------------------------------------------


def test_only_waking_hours_count_as_silence() -> None:
    # 22:00 to 11:00 the next day: one hour before bed, one after waking.
    assert waking_seconds(at(WEEK, 22), at(WEEK + timedelta(1), 11), MADRID, 10, 23) == 7200
    assert waking_seconds(at(WEEK, 12), at(WEEK, 11), MADRID, 10, 23) == 0
    # A whole night of silence counts for nothing.
    assert waking_seconds(at(WEEK, 23), at(WEEK + timedelta(1), 10), MADRID, 10, 23) == 0
    # sleep_hour 24 means midnight.
    assert waking_seconds(at(WEEK, 22), at(WEEK + timedelta(1), 0), MADRID, 10, 24) == 7200


def test_waking_seconds_are_real_seconds_across_dst() -> None:
    spring = date(2026, 3, 29)  # clocks go forward at 02:00, outside the window
    assert waking_seconds(at(spring, 0), at(spring, 23, 59), MADRID, 1, 23) == 21 * 3600


def test_silence_is_due_only_while_awake() -> None:
    last = at(WEEK, 9)
    kwargs = {"hours": 8, "wake_hour": 10, "sleep_hour": 23}
    assert not silence_due(last, at(WEEK, 17, 59), MADRID, **kwargs)
    assert silence_due(last, at(WEEK, 18), MADRID, **kwargs)
    # Plenty of silence, but it is midnight.
    assert not silence_due(last, at(WEEK + timedelta(1), 0, 30), MADRID, **kwargs)
    assert is_waking(at(WEEK, 10), MADRID, 10, 23)
    assert not is_waking(at(WEEK, 23), MADRID, 10, 23)


def test_waking_window_is_validated() -> None:
    with pytest.raises(ValidationError):
        Settings(bits={"silence_wake_hour": 23, "silence_sleep_hour": 10})
    with pytest.raises(ValidationError):
        Settings(bits={"silence_hours": 0})


# -- modo silencio: the job ----------------------------------------------------


async def write(app: AppContext, make_message, message_id: int, ts: datetime, **fields) -> None:
    await app.messages.insert_many(
        [make_message(chat_id=CHAT_ID, message_id=message_id, ts_utc=ts, **fields)]
    )


async def test_silence_fires_once_per_quiet_period(db, tmp_path, make_message) -> None:
    app = build_app(db, tmp_path, at(WEEK, 9), silence_chat_ids=[CHAT_ID])
    await write(app, make_message, 1, at(WEEK, 9))
    service = build_silence_service(app)
    outbox = Outbox()

    assert await service.check(outbox, at(WEEK, 16)) == 0  # 6 waking hours
    assert await service.check(outbox, at(WEEK, 18)) == 1
    for later in (at(WEEK, 18, 15), at(WEEK, 22), at(WEEK + timedelta(1), 12)):
        assert await service.check(outbox, later) == 0
    # A restart builds a new service; the claim in job_runs still holds.
    assert await build_silence_service(app).check(outbox, at(WEEK, 19)) == 0
    assert len(outbox.sent) == 1
    chat_id, text = outbox.sent[0]
    assert chat_id == CHAT_ID
    assert "Modo silencio" in text
    assert "9 horas sin decir ni mu" in text
    assert any(line in text for line in DEAD_CHAT_LINES)

    # Someone writes: a new quiet period starts, and it can fire once more.
    await write(app, make_message, 2, at(WEEK + timedelta(1), 13))
    assert await service.check(outbox, at(WEEK + timedelta(1), 20)) == 0
    assert await service.check(outbox, at(WEEK + timedelta(1), 21)) == 1
    assert await service.check(outbox, at(WEEK + timedelta(1), 22)) == 0
    assert len(outbox.sent) == 2


async def test_failed_send_releases_the_period_for_a_retry(db, tmp_path, make_message) -> None:
    app = build_app(db, tmp_path, at(WEEK, 9), silence_chat_ids=[CHAT_ID])
    await write(app, make_message, 1, at(WEEK, 9))
    service = build_silence_service(app)

    assert await service.check(Outbox(fail=True), at(WEEK, 18)) == 0
    outbox = Outbox()
    assert await service.check(outbox, at(WEEK, 18, 15)) == 1
    assert await service.check(outbox, at(WEEK, 18, 30)) == 0
    assert len(outbox.sent) == 1
    assert await app.jobs.last_run(period_key(CHAT_ID, at(WEEK, 9))) == WEEK


async def test_silence_is_opt_in_per_chat(db, tmp_path, make_message) -> None:
    app = build_app(db, tmp_path, at(WEEK, 9), silence_chat_ids=[OTHER_CHAT, -999])
    await write(app, make_message, 1, at(WEEK, 9))
    outbox = Outbox()

    # CHAT_ID went quiet but did not opt in; -999 opted in but is not allowed.
    assert await build_silence_service(app).check(outbox, at(WEEK, 20)) == 0
    assert outbox.sent == []

    default = build_app(db, tmp_path, at(WEEK, 9))
    assert await build_silence_service(default).check(outbox, at(WEEK, 20)) == 0


async def test_a_never_active_chat_is_left_alone(db, tmp_path) -> None:
    app = build_app(db, tmp_path, at(WEEK, 9), silence_chat_ids=[CHAT_ID])
    outbox = Outbox()
    assert await build_silence_service(app).check(outbox, at(WEEK, 20)) == 0


async def test_silence_quotes_an_old_quotable_message(db, tmp_path, make_message) -> None:
    app = build_app(db, tmp_path, at(WEEK, 9), silence_chat_ids=[CHAT_ID])
    old = WEEK - timedelta(days=30)
    await write(app, make_message, 10, at(old), text="La paella <de> mi madre & la tuya", user_id=7)
    await write(app, make_message, 1, at(WEEK, 9))
    outbox = Outbox()

    assert await build_silence_service(app).check(outbox, at(WEEK, 18)) == 1
    [(_, text)] = outbox.sent
    assert "<blockquote>La paella &lt;de&gt; mi madre &amp; la tuya</blockquote>" in text
    assert "un clásico del 24/10/2026" in text


async def test_silence_never_quotes_edited_deleted_forgotten_or_opted_out(
    db, tmp_path, make_message
) -> None:
    app = build_app(db, tmp_path, at(WEEK, 9), silence_chat_ids=[CHAT_ID])
    old = WEEK - timedelta(days=30)
    await write(app, make_message, 10, at(old), text="esto lo edité después", user_id=2)
    await app.messages.apply_edit(CHAT_ID, 10, "esto ya no es lo que era", at(old, 13))
    await write(app, make_message, 11, at(old), text="esto lo borré enseguida", user_id=3)
    await db.execute(
        "UPDATE messages SET deleted_at = ? WHERE chat_id = ? AND message_id = 11",
        ("2026-10-24T13:00:00.000Z", CHAT_ID),
    )
    await write(app, make_message, 12, at(old), text="me fui y lo olvidé todo", user_id=4)
    await PrivacyRepository(db).forget_user([CHAT_ID], 4, now=datetime.now(UTC))
    await write(app, make_message, 13, at(old), text="yo no quiero salir aquí", user_id=5)
    await app.users.set_opted_out(CHAT_ID, 5, "user5", None, True)
    await write(app, make_message, 14, at(WEEK - timedelta(days=2)), text="demasiado reciente")
    await write(app, make_message, 15, at(old), text="ok", user_id=6)
    await write(app, make_message, 1, at(WEEK, 9))

    service = build_silence_service(app)
    for seed in range(10):
        assert await service.old_quote(CHAT_ID, WEEK, random.Random(seed)) is None
    outbox = Outbox()
    assert await service.check(outbox, at(WEEK, 18)) == 1
    assert "<blockquote>" not in outbox.sent[0][1]


# -- each bit switches off on its own ------------------------------------------


def jobs_of(application) -> set[str]:
    return {job.name for job in application.job_queue.jobs()}


def test_silence_job_only_exists_when_a_chat_opted_in(tmp_path) -> None:
    default = build_application(settings(tmp_path))
    assert "silence_check" not in jobs_of(default)

    opted = build_application(settings(tmp_path, silence_chat_ids=[CHAT_ID]))
    assert "silence_check" in jobs_of(opted)
    # Turning silence on does not touch the rest of the schedule.
    assert jobs_of(opted) - {"silence_check"} == jobs_of(default)


async def test_each_bit_turns_off_without_affecting_the_others(db, tmp_path, make_message) -> None:
    now = at(WEEK + timedelta(days=7), 0, 1)
    await build_app(db, tmp_path, now).messages.insert_many(
        [
            make_message(chat_id=CHAT_ID, message_id=1, ts_utc=at(WEEK, 9), text="croquetas"),
            make_message(chat_id=CHAT_ID, message_id=2, ts_utc=at(WEEK, 10), text="croquetas"),
        ]
    )

    # Palabra off: no weekly section, but /mapa and silence still work.
    no_word = build_app(db, tmp_path, now, word_of_week=False, silence_chat_ids=[CHAT_ID])
    assert bits_weekly_sections(no_word) == []
    assert all(s.name != "palabra" for s in JobRunner(no_word)._weekly_sections)
    mapa = fake_update()
    await BitsHandlers(no_word).heatmap(mapa, SimpleNamespace(args=["mes"]))
    assert len(mapa.effective_message.photos) == 1
    assert await build_silence_service(no_word).check(Outbox(), at(WEEK, 18)) == 1

    # Mapa off: /palabra and the weekly section stay.
    no_map = build_app(db, tmp_path, now, heatmap=False)
    assert [s.name for s in bits_weekly_sections(no_map)] == ["palabra"]
    assert any(s.name == "palabra" for s in JobRunner(no_map)._weekly_sections)
    palabra = fake_update()
    await BitsHandlers(no_map).word(palabra, SimpleNamespace(args=[]))
    assert "apagado" not in palabra.effective_message.texts[0]

    # Silence off (the default): the other two are untouched.
    no_silence = build_app(db, tmp_path, now)
    assert await build_silence_service(no_silence).check(Outbox(), at(WEEK, 20)) == 0
    assert [s.name for s in bits_weekly_sections(no_silence)] == ["palabra"]
    mapa_on = fake_update()
    await BitsHandlers(no_silence).heatmap(mapa_on, SimpleNamespace(args=["mes"]))
    assert len(mapa_on.effective_message.photos) == 1
