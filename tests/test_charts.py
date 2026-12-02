"""Charts must render headless, must not touch global matplotlib state, and
must chart the same rows the reports count.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.domain.models import MessageKind
from statisbot.handlers.charts import ChartHandlers
from statisbot.services.charts import render_hours

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

CHAT_ID = -100


def test_renders_a_png() -> None:
    png = render_hours([0] * 24, title="nada")
    assert png.startswith(PNG_SIGNATURE)
    assert len(png) > 1000


def test_renders_with_activity() -> None:
    histogram = [0] * 24
    histogram[9] = 40
    histogram[20] = 12
    png = render_hours(histogram, title="con datos")
    assert png.startswith(PNG_SIGNATURE)


class FakeMessage:
    def __init__(self) -> None:
        self.photos: list[bytes] = []
        self.captions: list[str] = []

    async def reply_photo(self, photo: bytes, caption: str = "", **kwargs) -> None:
        self.photos.append(photo)
        self.captions.append(caption)


def chart_update() -> SimpleNamespace:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=CHAT_ID),
        effective_user=SimpleNamespace(id=1),
        effective_message=FakeMessage(),
    )


def settings() -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app={"db_path": "unused.db"},
    )


async def test_chart_ignores_legacy_service_rows(db, make_message, monkeypatch) -> None:
    app = AppContext.build(settings(), db=db)
    now = datetime.now(UTC)
    await app.messages.insert_many(
        [
            make_message(message_id=1, kind=MessageKind.TEXT, text="hola", ts_utc=now),
            make_message(message_id=2, kind=MessageKind.OTHER, text="servicio", ts_utc=now),
        ]
    )

    captured: dict[str, tuple[int, ...]] = {}

    async def fake_render(histogram, *, title: str) -> bytes:
        captured["histogram"] = tuple(histogram)
        return PNG_SIGNATURE

    monkeypatch.setattr("statisbot.handlers.charts.render_hours_async", fake_render)

    update = chart_update()
    await ChartHandlers(app).chart(update, SimpleNamespace(args=[]))

    assert update.effective_message.photos == [PNG_SIGNATURE]
    assert sum(captured["histogram"]) == 1
