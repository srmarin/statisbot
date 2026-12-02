"""Privacy operations that span the live database, backups and VACUUM.

Handlers ask for a report; they do not orchestrate the deletion themselves.
That is what keeps /forget and retention from drifting apart as tables are
added.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import timedelta

from statisbot.config import Settings
from statisbot.db.activity import ActivityRepository
from statisbot.db.connection import Database
from statisbot.db.privacy import PrivacyRepository
from statisbot.db.repositories import PrefsRepository
from statisbot.domain.ownership import TABLES, Retention
from statisbot.domain.privacy import ForgetReport, ProgressionReport, RetentionReport
from statisbot.domain.time import ChatClock
from statisbot.services.backups import (
    prune_expired_backups,
    prune_pre_migration_backups,
    scrub_user_from_backups,
)

logger = logging.getLogger(__name__)

# Operational ledgers are not message content. The spend ledger must keep at
# least the current billing month, and job claims must outlive the catch-up
# window, so they get their own floor even when retention_days is 0.
LEDGER_RETENTION_DAYS = 90


class PrivacyService:
    def __init__(
        self,
        db: Database,
        clock: ChatClock,
        settings: Settings,
        activity: ActivityRepository,
        prefs: PrefsRepository,
    ) -> None:
        self._db = db
        self._clock = clock
        self._settings = settings
        self._repo = PrivacyRepository(db)
        self._activity = activity
        self._prefs = prefs

    async def forget_user(
        self,
        chat_ids: Sequence[int],
        user_id: int,
    ) -> ForgetReport:
        """Delete everything owned by ``user_id``, then physically rewrite."""
        deleted = await self._repo.forget_user(chat_ids, user_id, now=self._clock.now())

        # Nulling reply_to_user_id in other users' events changes their
        # replies_received and response buckets. Replaying the ledger is the
        # only way to keep the rollup truthful.
        await self._activity.rebuild(self._clock)

        # Deleted rows still exist in freed pages until the file is rebuilt.
        vacuumed = await self._db.vacuum()
        if not vacuumed:
            logger.warning("forget: VACUUM failed; freed pages still hold deleted rows")

        backup_dir = self._settings.app.db_path.parent / "backups"
        scrub = await scrub_user_from_backups(backup_dir, chat_ids, user_id)

        # Ids and counts: never the content.
        logger.info(
            "forget: user=%s chats=%s deleted=%s backups_scrubbed=%s backups_failed=%s",
            user_id,
            chat_ids,
            deleted,
            scrub.scrubbed,
            scrub.failed,
        )
        return ForgetReport(
            deleted=deleted,
            vacuumed=vacuumed,
            backups_scrubbed=scrub.scrubbed,
            backups_failed=scrub.failed_paths,
        )

    async def progression_enabled(self, chat_id: int, user_id: int) -> bool:
        return await self._prefs.get(chat_id, user_id, "progression") != "off"

    async def enable_progression(self, chat_id: int, user_id: int) -> None:
        """Re-enable tracking. Existing history is deliberately not backfilled."""
        await self._prefs.set(chat_id, user_id, "progression", "on", self._clock.now())

    async def opt_out_progression(
        self,
        chat_id: int,
        user_id: int,
    ) -> ProgressionReport:
        """Delete progression in one chat, keeping messages and other chats."""
        deleted = await self._repo.opt_out_progression(chat_id, user_id, now=self._clock.now())
        # Nulling reply references changes other members' received counts.
        await self._activity.rebuild(self._clock, chat_id=chat_id)

        vacuumed = await self._db.vacuum()
        if not vacuumed:
            logger.warning(
                "progression opt-out: VACUUM failed; freed pages still hold deleted rows"
            )

        backup_dir = self._settings.app.db_path.parent / "backups"
        progression_tables = tuple(
            policy for policy in TABLES if policy.retention is Retention.STATS
        )
        scrub = await scrub_user_from_backups(
            backup_dir,
            [chat_id],
            user_id,
            tables=progression_tables,
        )
        logger.info(
            "progression opt-out: user=%s chat=%s deleted=%s backups_scrubbed=%s backups_failed=%s",
            user_id,
            chat_id,
            deleted,
            scrub.scrubbed,
            scrub.failed,
        )
        return ProgressionReport(
            deleted=deleted,
            vacuumed=vacuumed,
            backups_scrubbed=scrub.scrubbed,
            backups_failed=scrub.failed_paths,
        )

    async def retention(self) -> RetentionReport:
        today = self._clock.today()
        days = self._settings.app.retention_days
        message_cutoff = today - timedelta(days=days)
        ledger_cutoff = today - timedelta(days=max(days, LEDGER_RETENTION_DAYS))

        stats_days = self._settings.app.stats_retention_days
        stats_cutoff = None if stats_days is None else today - timedelta(days=stats_days)
        if stats_days is not None and stats_days < days:
            logger.warning(
                "stats_retention_days=%s is shorter than retention_days=%s; "
                "progression will reset before the messages it describes",
                stats_days,
                days,
            )

        deleted = await self._repo.retention(
            message_cutoff=message_cutoff,
            ledger_cutoff=ledger_cutoff,
            stats_cutoff=stats_cutoff,
        )

        vacuumed = await self._db.vacuum()
        if not vacuumed:
            logger.warning(
                "retention: VACUUM failed; deleted rows may remain in free pages until the next run"
            )

        backup_dir = self._settings.app.db_path.parent / "backups"
        expired = prune_expired_backups(backup_dir, message_cutoff)
        pre_migration = prune_pre_migration_backups(backup_dir)

        if any(deleted.values()) or expired or pre_migration:
            logger.info(
                "retention: deleted=%s expired_backups=%s expired_pre_migration=%s "
                "(messages before %s, ledgers before %s, stats before %s)",
                deleted,
                expired,
                pre_migration,
                message_cutoff,
                ledger_cutoff,
                stats_cutoff,
            )

        return RetentionReport(
            deleted=deleted,
            expired_backups=expired,
            expired_pre_migration=pre_migration,
            vacuumed=vacuumed,
        )
