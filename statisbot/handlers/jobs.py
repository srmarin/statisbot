"""Scheduled reports and maintenance.

A report is claimed before it is sent and released if sending fails, so a
restart or a transient Telegram error cannot silently swallow the day's report.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from pathlib import Path

from telegram.ext import ContextTypes

from statisbot.domain.stats import summarize_day, summarize_range
from statisbot.handlers.base import BaseHandler
from statisbot.rendering.reports import day_report, week_report
from statisbot.services.backups import prune_expired_backups

logger = logging.getLogger(__name__)

ReportBuilder = Callable[[int], Awaitable[str]]
BACKUP_KEEP = 14


class JobRunner(BaseHandler):
    async def daily(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        today = self.app.clock.today()

        async def build(chat_id: int) -> str:
            messages = await self.app.messages.for_day(chat_id, today)
            return day_report(summarize_day(today, messages))

        await self._deliver(context, prefix="daily", run_date=today, build=build)

    async def weekly(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        today = self.app.clock.today()
        start = self.app.clock.week_start(today)
        end = start + timedelta(days=6)

        async def build(chat_id: int) -> str:
            messages = await self.app.messages.for_range(chat_id, start, end)
            return week_report(summarize_range(start, end, messages))

        await self._deliver(context, prefix="weekly", run_date=start, build=build)

    async def _deliver(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        *,
        prefix: str,
        run_date: date,
        build: ReportBuilder,
    ) -> None:
        for chat_id in sorted(self.app.settings.telegram.allowed_chat_ids):
            key = f"{prefix}:{chat_id}"
            if await self.app.jobs.last_run(key) == run_date:
                continue
            if not await self.app.jobs.try_acquire(key, run_date, self.app.clock.now()):
                continue

            try:
                await self.say(context, chat_id, await build(chat_id))
            except Exception:
                await self.app.jobs.release(key, run_date)
                logger.exception("%s report failed for chat %s", prefix, chat_id)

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
        days = self.app.settings.app.retention_days
        cutoff = self.app.clock.today() - timedelta(days=days)
        messages, edits = await self.app.messages.purge_before(cutoff)
        # Rows are gone logically but still sit in free pages until the file is
        # rebuilt. Backups older than the retention window go too, even if the
        # 14-file rotation would have kept them.
        await self.app.db.vacuum()
        expired = prune_expired_backups(
            self.app.settings.app.db_path.parent / "backups",
            cutoff,
        )
        if messages or edits or expired:
            logger.info(
                "retention: removed %s messages, %s edits and %s expired backups older than %s",
                messages,
                edits,
                expired,
                cutoff,
            )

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
    files = sorted(directory.glob("statisbot-*.db"))
    stale = files[:-keep]
    for path in stale:
        path.unlink(missing_ok=True)
    return len(stale)
