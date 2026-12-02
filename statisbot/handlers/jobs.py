"""Scheduled reports and maintenance.

A report is claimed before it is sent and released if sending fails, so a
restart or a transient Telegram error cannot silently swallow the day's report.
"""

from __future__ import annotations

import logging
from pathlib import Path

from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.handlers.base import BaseHandler, BotSender
from statisbot.handlers.bits import bits_weekly_sections
from statisbot.handlers.edition import edition_task
from statisbot.handlers.plants import build_plant_service
from statisbot.handlers.quests import build_quest_service
from statisbot.handlers.roasts import build_roast_service
from statisbot.handlers.titles import build_title_service
from statisbot.services.backups import daily_backups
from statisbot.services.duels import DuelTask
from statisbot.services.plants import GardenerSection
from statisbot.services.quests import QuestTask
from statisbot.services.reports import DailyReportTask, WeeklyReportTask, WeeklySection
from statisbot.services.scheduler import Scheduler, Sender

logger = logging.getLogger(__name__)

BACKUP_KEEP = 14


class JobRunner(BaseHandler):
    def __init__(self, app: AppContext) -> None:
        super().__init__(app)
        self._scheduler = Scheduler(
            app.jobs,
            sorted(app.settings.telegram.allowed_chat_ids),
            app.clock,
        )
        self._titles = build_title_service(app)
        # Extra blocks of the Monday report, after the titles.
        self._weekly_sections: list[WeeklySection] = [
            GardenerSection(build_plant_service(app)),
            *bits_weekly_sections(app),
        ]
        self._quests = build_quest_service(app)
        self._roasts = build_roast_service(app)

    def _sender(self, context: BotSender) -> Sender:
        async def send(chat_id: int, text: str) -> None:
            await self.say(context, chat_id, text)

        return send

    async def daily(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._scheduler.run(
            DailyReportTask(self.app.messages),
            self._sender(context),
        )

    async def weekly(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._scheduler.run(
            WeeklyReportTask(
                self.app.messages, self._titles, self._roasts, sections=self._weekly_sections
            ),
            self._sender(context),
        )

    async def edition(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """The 21:00 daily edition; its sections live in handlers/edition.py."""
        await self._scheduler.run(edition_task(self.app), self._sender(context))

    async def duels(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._scheduler.run(
            DuelTask(self.app.duels, self.app.clock),
            self._sender(context),
        )

    async def quests(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._scheduler.run(
            QuestTask(self._quests, self.app.clock),
            self._sender(context),
        )

    async def catch_up(self, context: BotSender) -> None:
        """Deliver reports missed while the bot was down.

        Each task owns its catch-up policy. Daily retries only yesterday;
        weekly allows Monday and Tuesday, and computes the week that actually
        ended rather than the current week's Monday. The edition only catches
        up on the same evening. Duels never catch up: a missed Monday must not
        crown anyone late. Quests catch up the current week, silently.
        """
        tasks = (
            DailyReportTask(self.app.messages),
            WeeklyReportTask(
                self.app.messages, self._titles, self._roasts, sections=self._weekly_sections
            ),
            edition_task(self.app),
            DuelTask(self.app.duels, self.app.clock),
            QuestTask(self._quests, self.app.clock),
        )
        for task in tasks:
            try:
                await self._scheduler.catch_up(task, self._sender(context))
            except Exception:
                logger.exception("%s catch-up failed", task.name)

    # -- maintenance -------------------------------------------------------

    async def refresh_catalog(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Daily catalog refresh, independent of the 24h TTL used at startup."""
        if self.app.catalog is None:
            return
        try:
            count = await self.app.catalog.refresh()
        except Exception:
            # refresh() refuses to overwrite the snapshot with an empty or
            # malformed payload, so the previous catalog stays usable.
            logger.exception("catalog refresh failed; keeping the previous snapshot")
            return
        logger.info("catalog refreshed: %s models", count)

    async def retention(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        # The privacy service owns the cutoffs, the registry-driven deletes,
        # VACUUM and backup expiry. Keeping the orchestration there is what
        # makes /forget and retention cover the same tables.
        await self.app.privacy.retention()

    async def backup(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        directory = self.app.settings.app.db_path.parent / "backups"
        target = directory / f"statisbot-{self.app.clock.today().isoformat()}.db"
        try:
            await self.app.db.backup_to(target)
        except Exception:
            logger.exception("database backup failed")
            return
        removed = rotate_backups(directory, BACKUP_KEEP)
        logger.info("backup written to %s (%s old backups removed)", target, removed)


def rotate_backups(directory: Path, keep: int) -> int:
    """Keep the newest ``keep`` backups, delete the rest. Returns the count."""
    if keep < 1:
        raise ValueError("keep must be at least 1")
    # Only daily snapshots rotate. A pre-migration safety copy is named after
    # the schema version, not a date, and must never be deleted here.
    files = daily_backups(directory)
    stale = files[:-keep]
    for path in stale:
        path.unlink(missing_ok=True)
    return len(stale)
