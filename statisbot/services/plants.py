"""Plants from the daily activity rollup, and the weekly gardener's crown.

There is no plant table. A plant is derived from the same active days as a
streak (:meth:`StreakService.active_days`), so it follows timezone changes,
retention, /progreso off and /forget with nothing extra to delete. The weekly
crown is derived the same way when the weekly report is rendered.
"""

from __future__ import annotations

from datetime import date, timedelta

from statisbot.domain.plants import (
    Gardener,
    Plant,
    PlantRules,
    best_gardeners,
    compute_plant,
    rank_plants,
    week_growth,
)
from statisbot.rendering.plants import gardener_section
from statisbot.services.streaks import StreakService


class PlantService:
    def __init__(self, streaks: StreakService, rules: PlantRules | None = None) -> None:
        self._streaks = streaks
        self._rules = rules or PlantRules()

    @property
    def rules(self) -> PlantRules:
        return self._rules

    async def for_chat(self, chat_id: int, today: date) -> tuple[Plant, ...]:
        """Ranked plants of every member who still takes part in progression."""
        days = await self._streaks.active_days(chat_id, today)
        return rank_plants(
            compute_plant(user_id, active, today, self._rules) for user_id, active in days.items()
        )

    async def for_member(self, chat_id: int, user_id: int, today: date) -> tuple[Plant, int] | None:
        """The member's plant and what it grew this week so far.

        ``None`` if the member does not take part in progression.
        """
        if not await self._streaks.participates(chat_id, user_id):
            return None
        days = (await self._streaks.active_days(chat_id, today)).get(user_id, [])
        week_start = today - timedelta(days=today.weekday())
        plant = compute_plant(user_id, days, today, self._rules)
        return plant, week_growth(days, week_start)

    async def gardeners(self, chat_id: int, week_start: date) -> tuple[Gardener, ...]:
        """Best gardener(s) of the week starting ``week_start``, by weekly gain.

        Activity after the week's Sunday is never read, so rendering late (a
        Tuesday catch-up) gives the same crown as rendering on Monday.
        """
        week_end = week_start + timedelta(days=6)
        days = await self._streaks.active_days(chat_id, week_end)
        return best_gardeners(
            {user_id: week_growth(active, week_start) for user_id, active in days.items()}
        )

    async def names(self, chat_id: int, user_ids: list[int]) -> dict[int, str]:
        return await self._streaks.names(chat_id, user_ids)


class GardenerSection:
    """The weekly report's "mejor jardinero" block."""

    name = "jardinero"

    def __init__(self, service: PlantService) -> None:
        self._service = service

    async def build(self, chat_id: int, week_start: date) -> str | None:
        crowned = await self._service.gardeners(chat_id, week_start)
        names = await self._service.names(chat_id, [item.user_id for item in crowned])
        return gardener_section(crowned, names)
