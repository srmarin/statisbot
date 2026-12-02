"""Small recurring bits: /mapa, /palabra and the modo silencio job."""

from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.silence import LastMessageRepository
from statisbot.domain.heatmap import grid_total, parse_scope, peak_cell
from statisbot.handlers.base import BaseHandler
from statisbot.rendering.bits import (
    WEEKDAY_SHORT,
    bit_disabled_text,
    heatmap_caption,
    heatmap_title,
    no_heat_text,
    unknown_heatmap_scope_text,
    word_of_week_text,
)
from statisbot.services.bits import (
    HeatmapService,
    SilenceService,
    WordOfWeekSection,
    WordOfWeekService,
)
from statisbot.services.charts import render_heatmap_async
from statisbot.services.reports import WeeklySection


def build_word_service(app: AppContext) -> WordOfWeekService:
    return WordOfWeekService(app.messages, app.users)


def bits_weekly_sections(app: AppContext) -> list[WeeklySection]:
    """The weekly report blocks contributed by the enabled bits."""
    if not app.settings.bits.word_of_week:
        return []
    return [WordOfWeekSection(build_word_service(app))]


def silence_chat_ids(settings: Settings) -> list[int]:
    """Opted-in chats that are also allowlisted. Empty means modo silencio is off."""
    return sorted(settings.bits.silence_chat_ids & settings.telegram.allowed_chat_ids)


def build_silence_service(app: AppContext) -> SilenceService:
    return SilenceService(
        LastMessageRepository(app.db),
        app.messages,
        app.users,
        app.jobs,
        app.clock,
        app.settings.bits,
        chat_ids=silence_chat_ids(app.settings),
        retention_days=app.settings.app.retention_days,
    )


class BitsHandlers(BaseHandler):
    def __init__(self, app: AppContext) -> None:
        super().__init__(app)
        self._heatmap = HeatmapService(app.activity, app.clock)
        self._words = build_word_service(app)
        self._silence = build_silence_service(app)

    async def heatmap(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/mapa [semana|mes]"""
        chat_id = self.chat_id(update)
        if chat_id is None:
            return
        message = update.effective_message
        if message is None:
            return
        if not self.app.settings.bits.heatmap:
            await self.reply(update, bit_disabled_text())
            return

        window = parse_scope(context.args or [], self.app.clock.today())
        if window is None:
            await self.reply(update, unknown_heatmap_scope_text())
            return

        grid = await self._heatmap.grid(chat_id, window.start, window.end)
        total = grid_total(grid)
        if total == 0:
            await self.reply(update, no_heat_text(window))
            return

        png = await render_heatmap_async(
            grid, title=heatmap_title(window), row_labels=WEEKDAY_SHORT
        )
        await message.reply_photo(
            photo=png, caption=heatmap_caption(window, total, peak_cell(grid))
        )

    async def word(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/palabra: the most repeated word of the week so far."""
        chat_id = self.chat_id(update)
        if chat_id is None:
            return
        if not self.app.settings.bits.word_of_week:
            await self.reply(update, bit_disabled_text())
            return
        today = self.app.clock.today()
        start = self.app.clock.week_start(today)
        words = await self._words.words(chat_id, start, today)
        await self.reply(update, word_of_week_text(words, start, today))

    async def silence(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Repeating job: nudge opted-in chats that have gone quiet."""

        async def send(chat_id: int, text: str) -> None:
            await self.say(context, chat_id, text)

        await self._silence.check(send)
