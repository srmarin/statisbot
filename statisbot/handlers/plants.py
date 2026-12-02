"""/planta and /jardin: the member's plant and the group's garden."""

from __future__ import annotations

from datetime import timedelta

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.domain.plants import GARDEN_CAP, PlantRules
from statisbot.handlers.base import BaseHandler
from statisbot.rendering.plants import garden_text, plant_text
from statisbot.services.plants import PlantService
from statisbot.services.streaks import StreakService


def build_plant_service(app: AppContext) -> PlantService:
    return PlantService(
        StreakService(app.activity, app.users, app.prefs),
        PlantRules(wilt_after_days=app.settings.app.plant_wilt_days),
    )


class PlantHandlers(BaseHandler):
    def __init__(self, app: AppContext) -> None:
        super().__init__(app)
        self._plants = build_plant_service(app)

    async def plant(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        user = update.effective_user
        if chat_id is None or user is None:
            return

        found = await self._plants.for_member(chat_id, user.id, self.app.clock.today())
        if found is None:
            await self.reply(update, plant_text(None, ""))
            return
        plant, gained = found
        names = await self._plants.names(chat_id, [user.id])
        await self.reply(update, plant_text(plant, names.get(user.id, ""), gained_this_week=gained))

    async def garden(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return

        today = self.app.clock.today()
        plants = await self._plants.for_chat(chat_id, today)
        last_week = await self._plants.gardeners(
            chat_id, self.app.clock.week_start(today) - timedelta(days=7)
        )
        shown = plants[:GARDEN_CAP]
        ids = sorted({plant.user_id for plant in shown} | {item.user_id for item in last_week})
        names = await self._plants.names(chat_id, ids)
        await self.reply(update, garden_text(plants, names, last_week=last_week))
