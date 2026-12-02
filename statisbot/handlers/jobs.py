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

from statisbot.handlers.base import BaseHandler, BotSender
from statisbot.services.backups import (
    daily_backups,
    prune_expired_backups,
    prune_pre_migration_backups,
)
from statisbot.services.reports import day_report_for, week_report_for

logger = logging.getLogger(__name__)

ReportBuilder = Callable[[int], Awaitable[str]]
BACKUP_KEEP = 14
# Operational ledgers are not message content. The spend ledger must keep at
# least the current billing month, and job claims must outlive the catch-up
# window, so they get their own floor even when retention_days is 0.
LEDGER_RETENTION_DAYS = 90


class JobRunner(BaseHandler):
    async def daily(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        # The scheduler fires at 00:00:05, so the day that just ended is
        # yesterday. Building "today" here lost the 23:59 minute.
        day = self.app.clock.today() - timedelta(days=1)
        await self._deliver(
            context,
            prefix="daily",
            run_date=day,
            build=self._day_builder(day),
        )

    async def weekly(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        # Most recent Monday-Sunday week that is fully over.
        start = self.app.clock.week_start(self.app.clock.today() - timedelta(days=1))
        await self._deliver(
            context,
            prefix="weekly",
            run_date=start,
            build=self._week_builder(start),
        )

    async def catch_up(self, context: BotSender) -> None:
        """Deliver a report that was missed while the bot was down.

        Only the most recent period is retried: after a long outage sending
        every missed day would flood the chat, and older reports are already
        covered by the stats commands.
        """
        today = self.app.clock.today()
        yesterday = today - timedelta(days=1)

        try:
            await self._deliver(
                context,
                prefix="daily",
                run_date=yesterday,
                build=self._day_builder(yesterday),
            )
        except Exception:
            logger.exception("daily catch-up failed")

        # The weekly window closes on Sunday night, so only Monday and Tuesday
        # can still be within a useful retry window.
        if today.weekday() > 1:
            return

        start = self.app.clock.week_start(yesterday)
        try:
            await self._deliver(
                context,
                prefix="weekly",
                run_date=start,
                build=self._week_builder(start),
            )
        except Exception:
            logger.exception("weekly catch-up failed")

    def _day_builder(self, day: date) -> ReportBuilder:
        async def build(chat_id: int) -> str:
            return await day_report_for(self.app.messages, chat_id, day)

        return build

    def _week_builder(self, start: date) -> ReportBuilder:
        async def build(chat_id: int) -> str:
            return await week_report_for(self.app.messages, chat_id, start)

        return build

    async def _deliver(
        self,
        context: BotSender,
        *,
        prefix: str,
        run_date: date,
        build: ReportBuilder,
    ) -> None:
        for chat_id in sorted(self.app.settings.telegram.allowed_chat_ids):
            key = f"{prefix}:{chat_id}"
            last = await self.app.jobs.last_run(key)
            if last is not None and last >= run_date:
                continue
            if not await self.app.jobs.try_acquire(key, run_date, self.app.clock.now()):
                continue

            try:
                text = await build(chat_id)
                await self.say(context, chat_id, text)
            except Exception:
                logger.exception("%s report failed for chat %s", prefix, chat_id)
                try:
                    await self.app.jobs.release(key, run_date)
                except Exception:
                    logger.exception("could not release %s claim for chat %s", prefix, chat_id)
                continue

            try:
                await self.app.jobs.mark_done(key, run_date, self.app.clock.now())
            except Exception:
                # The message is already out. Leaving the claim is deliberate:
                # a retry after a restart duplicates one report, while
                # releasing it would silently mark an undelivered run as done.
                logger.exception("%s report sent to chat %s but not marked done", prefix, chat_id)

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
        today = self.app.clock.today()
        days = self.app.settings.app.retention_days
        message_cutoff = today - timedelta(days=days)
        # Ledgers keep their own floor: pruning them with the message window
        # would reset the monthly budget (retention_days=0) or make catch-up
        # resend yesterday's report.
        ledger_cutoff = today - timedelta(days=max(days, LEDGER_RETENTION_DAYS))

        messages, edits = await self.app.messages.purge_before(message_cutoff)
        # Everything else that outlives its usefulness: known users, the LLM
        # spend ledger, and the scheduled-run ledger. Opted-out tombstones stay.
        users = await self.app.users.prune_stale(message_cutoff)
        usage = await self.app.messages.purge_usage_before(ledger_cutoff)
        runs = await self.app.messages.purge_job_runs_before(ledger_cutoff)
        # Rows are gone logically but still sit in free pages until the file is
        # rebuilt. Backups older than the retention window go too, even if the
        # 14-file rotation would have kept them.
        vacuumed = await self.app.db.vacuum()
        if not vacuumed:
            logger.warning(
                "retention: VACUUM failed; deleted rows may remain in free pages until the next run"
            )
        backup_dir = self.app.settings.app.db_path.parent / "backups"
        expired = prune_expired_backups(backup_dir, message_cutoff)
        # Pre-migration copies are not daily snapshots. Keep a couple per schema
        # version as an upgrade escape hatch, but do not let them accumulate
        # forever: each one is a full plaintext copy of the database.
        pre_migration = prune_pre_migration_backups(backup_dir)
        if messages or edits or users or usage or runs or expired or pre_migration:
            logger.info(
                "retention: removed %s messages, %s edits, %s users, %s usage rows, "
                "%s job runs, %s expired backups and %s old pre-migration backups "
                "older than %s (ledgers older than %s)",
                messages,
                edits,
                users,
                usage,
                runs,
                expired,
                pre_migration,
                message_cutoff,
                ledger_cutoff,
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
    # Only daily snapshots rotate. A pre-migration safety copy is named after
    # the schema version, not a date, and must never be deleted here.
    files = daily_backups(directory)
    stale = files[:-keep]
    for path in stale:
        path.unlink(missing_ok=True)
    return len(stale)
