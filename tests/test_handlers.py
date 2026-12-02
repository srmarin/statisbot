"""Handler-level tests.

These exercise a command end to end with a fake Telegram message, which is the
layer that previously had no coverage at all.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.handlers.admin import AdminHandlers
from statisbot.handlers.charts import ChartHandlers
from statisbot.handlers.ingest import IngestHandlers
from statisbot.handlers.misc import MiscHandlers
from statisbot.handlers.stats import StatsHandlers
from statisbot.handlers.summary import SummaryHandlers

CHAT_ID = -100


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.edits: list[str] = []
        self.photos: list[tuple[bytes, str | None]] = []
        self.reply_markup = None

    async def reply_text(self, text: str, reply_markup=None, **kwargs) -> None:
        self.texts.append(text)
        self.reply_markup = reply_markup

    async def edit_text(self, text: str, **kwargs) -> None:
        self.edits.append(text)

    async def reply_photo(self, photo: bytes, caption: str | None = None, **kwargs) -> None:
        self.photos.append((photo, caption))


class FakeCallbackQuery:
    def __init__(self, data: str = "sum:today") -> None:
        self.data = data
        self.answers: list[tuple[str | None, bool]] = []
        self.edits: list[str] = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text: str, **kwargs) -> None:
        self.edits.append(text)


class FakeApplication:
    """Records the coroutine instead of scheduling it, so tests control when it runs."""

    def __init__(self) -> None:
        self.tasks: list[SimpleNamespace] = []

    def create_task(self, coroutine, update=None, *, name=None):
        task = SimpleNamespace(coroutine=coroutine, update=update, name=name)
        self.tasks.append(task)
        return task


def fake_update(chat_id: int = CHAT_ID) -> SimpleNamespace:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=SimpleNamespace(id=1),
        effective_message=FakeMessage(),
        callback_query=None,
    )


def fake_context() -> SimpleNamespace:
    return SimpleNamespace(application=FakeApplication())


def settings(admin_user_ids: set[int] | None = None) -> Settings:
    return Settings(
        telegram={
            "bot_token": "123:abc",
            "allowed_chat_ids": {CHAT_ID},
            "admin_user_ids": admin_user_ids or set(),
        },
        app={"db_path": "unused.db"},
    )


def telegram_message(
    *,
    message_id: int = 1,
    user_id: int = 1,
    text: str | None = "hola",
    is_bot: bool = False,
) -> SimpleNamespace:
    user = SimpleNamespace(
        id=user_id,
        is_bot=is_bot,
        full_name="Pablo",
        first_name="Pablo",
        last_name=None,
        username="pablo",
    )
    return SimpleNamespace(
        message_id=message_id,
        date=datetime(2026, 6, 1, 10, tzinfo=UTC),
        from_user=user,
        text=text,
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
        edit_date=None,
    )


def ingest_update(
    message: SimpleNamespace,
    *,
    chat_id: int = CHAT_ID,
    edited: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=message.from_user,
        effective_message=None if edited else message,
        edited_message=message if edited else None,
        callback_query=None,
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


async def test_summary_returns_early_and_finishes_in_the_background(db, make_message) -> None:
    app = AppContext.build(settings(), db=db)
    app.summary_cooldown = 0.0
    await app.messages.insert_many([make_message(message_id=1, ts_utc=app.clock.now())])

    update = fake_update()
    query = FakeCallbackQuery("sum:today")
    update.callback_query = query
    context = fake_context()

    await SummaryHandlers(app).callback(update, context)

    # The callback answered, left a placeholder and returned; the report is
    # still pending.
    assert query.edits == ["⏳ Generando resumen…"]
    assert update.effective_message.edits == []
    assert len(context.application.tasks) == 1

    task = context.application.tasks[0]
    assert task.name == f"summary:{CHAT_ID}"
    assert task.update is update

    await task.coroutine

    report = update.effective_message.edits[0]
    assert "Resumen de hoy" in report
    assert "Mensajes:" in report
    # The single-flight slot was released when the task finished.
    assert app.try_begin_summary(CHAT_ID) is True
    app.end_summary(CHAT_ID)


async def test_summary_rejects_an_unknown_window_without_starting_work(db) -> None:
    app = AppContext.build(settings(), db=db)
    update = fake_update()
    query = FakeCallbackQuery("sum:forever")
    update.callback_query = query
    context = fake_context()

    await SummaryHandlers(app).callback(update, context)

    assert query.edits == ["Ese tramo no existe."]
    assert context.application.tasks == []
    assert app.try_begin_summary(CHAT_ID) is True
    app.end_summary(CHAT_ID)


async def test_summary_refuses_while_another_is_running(db) -> None:
    app = AppContext.build(settings(), db=db)
    app.summary_cooldown = 0.0
    assert app.try_begin_summary(CHAT_ID) is True

    update = fake_update()
    query = FakeCallbackQuery()
    update.callback_query = query
    context = fake_context()

    try:
        await SummaryHandlers(app).callback(update, context)

        assert context.application.tasks == []
        assert query.edits == []
        text, show_alert = query.answers[-1]
        assert show_alert is True
        assert text is not None and "Espera" in text
    finally:
        app.end_summary(CHAT_ID)


async def test_llm_status_without_a_key(db) -> None:
    app = AppContext.build(settings(), db=db)
    status = await app.llm_status()
    assert status.enabled is False
    assert status.remaining_usd == app.settings.llm.monthly_budget_usd


async def test_ingest_stores_a_storable_message_and_touches_the_user(db) -> None:
    app = AppContext.build(settings(), db=db)
    message = telegram_message()

    await IngestHandlers(app).message(ingest_update(message), SimpleNamespace())

    assert await app.messages.count(CHAT_ID) == 1
    assert await app.activity.count_events(CHAT_ID) == 1
    row = await db.fetchone(
        "SELECT username FROM users WHERE chat_id = ? AND user_id = 1", (CHAT_ID,)
    )
    assert row is not None
    assert row["username"] == "Pablo"


async def test_ingest_ignores_bots_service_rows_and_other_chats(db) -> None:
    app = AppContext.build(settings(), db=db)
    handler = IngestHandlers(app)

    await handler.message(
        ingest_update(telegram_message(message_id=1, is_bot=True)), SimpleNamespace()
    )
    await handler.message(
        ingest_update(telegram_message(message_id=2, text=None)), SimpleNamespace()
    )
    await handler.message(
        ingest_update(telegram_message(message_id=3), chat_id=-999), SimpleNamespace()
    )

    assert await app.messages.count(CHAT_ID) == 0
    assert await app.messages.count(-999) == 0


async def test_ingest_respects_the_opt_out(db) -> None:
    app = AppContext.build(settings(), db=db)
    await app.users.set_opted_out(CHAT_ID, 1, "Pablo", "pablo", True)

    await IngestHandlers(app).message(ingest_update(telegram_message()), SimpleNamespace())

    assert await app.messages.count(CHAT_ID) == 0
    assert await app.activity.count_events(CHAT_ID) == 0


async def test_edited_message_updates_the_row(db, make_message) -> None:
    app = AppContext.build(settings(), db=db)
    await app.messages.insert_many([make_message(message_id=1, text="hola")])
    edited = telegram_message(message_id=1, text="adios")
    edited.edit_date = datetime(2026, 6, 1, 11, tzinfo=UTC)

    await IngestHandlers(app).edited(ingest_update(edited, edited=True), SimpleNamespace())

    row = await db.fetchone("SELECT text, revision FROM messages WHERE message_id = 1")
    assert row is not None
    assert (row["text"], row["revision"]) == ("adios", 1)


async def test_start_help_and_everyone(db) -> None:
    app = AppContext.build(settings(), db=db)
    handlers = MiscHandlers(app)

    start = fake_update()
    await handlers.start(start, SimpleNamespace())
    assert "notario" in start.effective_message.texts[0]

    help_update = fake_update()
    await handlers.help(help_update, SimpleNamespace())
    assert "/stats" in help_update.effective_message.texts[0]

    empty = fake_update()
    await handlers.everyone(empty, SimpleNamespace())
    assert "no conozco a nadie" in empty.effective_message.texts[0]

    await app.users.touch(CHAT_ID, 1, "Pablo", "pablo", datetime.now(UTC))
    known = fake_update()
    await handlers.everyone(known, SimpleNamespace())
    assert "@pablo" in known.effective_message.texts[0]


async def test_admin_status_is_admin_only_and_reports_the_config(db) -> None:
    app = AppContext.build(settings(admin_user_ids={1}), db=db)
    handler = AdminHandlers(app)

    allowed = fake_update()
    await handler.status(allowed, SimpleNamespace())
    text = allowed.effective_message.texts[0]
    assert "Estado" in text
    assert "Retención" in text
    assert "LLM:</b> desactivado" in text

    denied = fake_update()
    denied.effective_user = SimpleNamespace(id=2)
    await handler.status(denied, SimpleNamespace())
    assert "solo para administradores" in denied.effective_message.texts[0]


async def test_chart_paths(db, make_message, monkeypatch) -> None:
    app = AppContext.build(settings(), db=db)
    handler = ChartHandlers(app)

    empty = fake_update()
    await handler.chart(empty, SimpleNamespace(args=[]))
    assert "Hoy no hay mensajes" in empty.effective_message.texts[0]

    unknown = fake_update()
    await handler.chart(unknown, SimpleNamespace(args=["@nadie"]))
    assert "No sé quién es ese" in unknown.effective_message.texts[0]

    await app.messages.insert_many([make_message(message_id=1, user_id=1, ts_utc=app.clock.now())])

    async def fake_render(*args, **kwargs) -> bytes:
        return b"png"

    monkeypatch.setattr("statisbot.handlers.charts.render_hours_async", fake_render)
    drawn = fake_update()
    await handler.chart(drawn, SimpleNamespace(args=[]))
    assert drawn.effective_message.photos == [(b"png", "Mensajes de todo el grupo — hoy")]


async def test_weekly_and_top_variants(db, make_message) -> None:
    app = AppContext.build(settings(), db=db)
    await app.messages.insert_many([make_message(message_id=1, user_id=1, ts_utc=app.clock.now())])
    handler = StatsHandlers(app)

    weekly = fake_update()
    await handler.weekly(weekly, SimpleNamespace(args=[]))
    assert "Resumen del chat semanal" in weekly.effective_message.texts[0]

    past = fake_update()
    await handler.weekly(past, SimpleNamespace(args=["pasada"]))
    assert "Resumen del chat semanal" in past.effective_message.texts[0]

    for scope, title in (
        ("hoy", "Top de hoy"),
        ("todo", "Top histórico"),
        (None, "Top de la semana"),
    ):
        update = fake_update()
        args = [scope] if scope else []
        await handler.top(update, SimpleNamespace(args=args))
        assert title in update.effective_message.texts[0]


async def test_summary_menu_sends_the_picker(db) -> None:
    app = AppContext.build(settings(), db=db)
    update = fake_update()

    await SummaryHandlers(app).menu(update, SimpleNamespace())

    assert "¿De qué tramo quieres el resumen?" in update.effective_message.texts[0]
    assert update.effective_message.reply_markup is not None


class FailingSummarizer:
    async def summarize(self, messages, *, chat_id: int) -> str:
        raise RuntimeError("provider down")


async def test_summary_failure_is_reported_and_releases_the_slot(db, make_message) -> None:
    app = AppContext.build(settings(), db=db, summarizer=FailingSummarizer())
    app.summary_cooldown = 0.0
    await app.messages.insert_many([make_message(message_id=1, ts_utc=app.clock.now())])

    update = fake_update()
    query = FakeCallbackQuery("sum:today")
    update.callback_query = query
    context = fake_context()

    await SummaryHandlers(app).callback(update, context)
    await context.application.tasks[0].coroutine

    assert "No he podido generar el resumen" in update.effective_message.edits[-1]
    assert app.try_begin_summary(CHAT_ID) is True
    app.end_summary(CHAT_ID)
