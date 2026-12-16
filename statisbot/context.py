"""Application composition root.

Everything the bot needs is built here, once, and handed to handlers through
their constructors. There is no module-level connection and no ``bot_data``
lookup: both are the same service-locator pattern that made the old bot hard to
test.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field

from statisbot.config import Settings
from statisbot.db.activity import ACTIVITY_ROLLUP_META, ActivityRepository
from statisbot.db.connection import Database
from statisbot.db.duels import DuelRepository
from statisbot.db.repositories import (
    JobRunRepository,
    MessageRepository,
    PrefsRepository,
    UserRepository,
)
from statisbot.domain.ports import (
    ActivityStore,
    JobRunStore,
    MessageStore,
    PrefsStore,
    PrivacyStore,
    UserStore,
)
from statisbot.domain.time import ChatClock, parse_iso_utc
from statisbot.services.catalog import ModelCatalog
from statisbot.services.duels import DuelService
from statisbot.services.llm import LLMGateway, OpenRouterClient
from statisbot.services.privacy import PrivacyService
from statisbot.services.summarizer import NullSummarizer, Summarizer

logger = logging.getLogger(__name__)

TZ_META_KEY = "tz"


def _local_parts(clock: ChatClock, ts_utc: str) -> tuple[str, int]:
    local_date, local_hour = clock.local_parts(parse_iso_utc(ts_utc))
    return local_date.isoformat(), local_hour


@dataclass(frozen=True, slots=True)
class LLMStatus:
    enabled: bool
    model: str
    policy: str
    budget_usd: float
    spent_usd: float
    remaining_usd: float
    catalog_models: int
    strict_models: int
    # The weekly roast's own sub-cap and what it has used this month.
    roast_budget_usd: float = 0.0
    roast_spent_usd: float = 0.0
    # Same for /juicio and /porra.
    games_budget_usd: float = 0.0
    games_spent_usd: float = 0.0


@dataclass(slots=True)
class AppContext:
    settings: Settings
    clock: ChatClock
    db: Database
    messages: MessageStore
    users: UserStore
    jobs: JobRunStore
    prefs: PrefsStore
    privacy: PrivacyStore
    activity: ActivityStore
    duels: DuelService
    summarizer: Summarizer
    catalog: ModelCatalog | None = None
    summary_cooldown: float = 3.0
    _started: bool = field(default=False, repr=False)
    _summary_inflight: set[int] = field(default_factory=set, repr=False)
    _summary_last: dict[int, float] = field(default_factory=dict, repr=False)
    _catalog_task: asyncio.Task[None] | None = field(default=None, repr=False)

    @classmethod
    def build(
        cls,
        settings: Settings,
        *,
        db: Database | None = None,
        summarizer: Summarizer | None = None,
        catalog: ModelCatalog | None = None,
    ) -> AppContext:
        database = db or Database(settings.app.db_path)
        clock = ChatClock(settings.app.tz)
        activity = ActivityRepository(database)
        prefs = PrefsRepository(database)

        if summarizer is None and settings.llm.enabled:
            catalog = catalog or ModelCatalog(database, base_url=settings.llm.base_url)
            summarizer = LLMGateway(
                settings=settings,
                db=database,
                catalog=catalog,
                client=OpenRouterClient(
                    api_key=settings.llm.api_key.get_secret_value(),
                    base_url=settings.llm.base_url,
                    app_url=settings.llm.app_url,
                    app_title=settings.llm.app_title,
                    timeout=settings.llm.timeout_seconds,
                ),
            )

        return cls(
            settings=settings,
            clock=clock,
            db=database,
            messages=MessageRepository(database, activity),
            users=UserRepository(database),
            jobs=JobRunRepository(database),
            prefs=prefs,
            privacy=PrivacyService(database, clock, settings, activity, prefs),
            activity=activity,
            duels=DuelService(DuelRepository(database), activity),
            summarizer=summarizer or NullSummarizer(),
            catalog=catalog,
        )

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        if self._started:
            return
        await self.db.connect()
        # Derived local columns were computed with whatever timezone was
        # configured at ingest. Record it, and rewrite them when it changed.
        await self._ensure_timezone()
        # The event ledger is backfilled from messages once; the rollup is then
        # derived from the ledger. A timezone change has already invalidated
        # the rollup, so this is also where it is recomputed.
        await self.activity.ensure_ready(self.clock)
        # Single-instance bot: a claim left behind belongs to a process that
        # died before it could deliver, so it is stale by definition.
        reset = await self.jobs.reset_claims()
        if reset:
            logger.info("released %s stale job claims", reset)
        if self.catalog is not None:
            # Not awaited: OpenRouter being slow must not delay polling. The
            # daily job also refreshes, so a failure here is recoverable.
            self._catalog_task = asyncio.create_task(
                self.catalog.ensure_fresh(), name="catalog-refresh"
            )
        self._started = True

    async def _ensure_timezone(self) -> None:
        """Keep ``messages.local_date`` / ``local_hour`` consistent with ``app.tz``.

        ``app_meta['tz']`` remembers the zone the derived columns were written
        with. On the first start it is simply recorded. When the configured zone
        changed, every message is recomputed from ``ts_utc`` in one transaction
        and the edit audit dates follow their message, so no report filters on a
        stale local day. Historical ``job_runs`` dates are delivery history and
        are deliberately left untouched.
        """
        desired = self.settings.app.tz
        async with self.db.transaction() as connection:
            cursor = await connection.execute(
                "SELECT value FROM app_meta WHERE key = ?",
                (TZ_META_KEY,),
            )
            row = await cursor.fetchone()
            if row is None:
                await connection.execute(
                    "INSERT INTO app_meta (key, value) VALUES (?, ?)",
                    (TZ_META_KEY, desired),
                )
                return
            stored = str(row["value"])
            if stored == desired:
                return

            cursor = await connection.execute("SELECT id, ts_utc FROM messages")
            updates = [
                (*_local_parts(self.clock, str(message["ts_utc"])), int(message["id"]))
                for message in await cursor.fetchall()
            ]
            await connection.executemany(
                "UPDATE messages SET local_date = ?, local_hour = ? WHERE id = ?",
                updates,
            )
            await connection.execute(
                """
                UPDATE message_edits
                SET local_date = (
                    SELECT m.local_date FROM messages m
                    WHERE m.chat_id = message_edits.chat_id
                      AND m.message_id = message_edits.message_id
                )
                WHERE EXISTS (
                    SELECT 1 FROM messages m
                    WHERE m.chat_id = message_edits.chat_id
                      AND m.message_id = message_edits.message_id
                )
                """
            )
            await connection.execute(
                "UPDATE app_meta SET value = ? WHERE key = ?",
                (desired, TZ_META_KEY),
            )
            # The rollup is keyed by local date. Invalidate it in the same
            # transaction that rewrites local_date, so a crash cannot leave a
            # rollup built with the old timezone marked as current.
            await connection.execute(
                "DELETE FROM app_meta WHERE key = ?",
                (ACTIVITY_ROLLUP_META,),
            )
        logger.info(
            "timezone changed from %s to %s; recomputed %s messages",
            stored,
            desired,
            len(updates),
        )

    async def stop(self) -> None:
        if not self._started:
            return

        if self._catalog_task is not None:
            self._catalog_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._catalog_task
            self._catalog_task = None

        close = getattr(self.summarizer, "aclose", None)
        if close is not None:
            await close()

        await self.db.close()
        self._started = False

    # -- accessors ---------------------------------------------------------

    def allows_chat(self, chat_id: int) -> bool:
        return chat_id in self.settings.telegram.allowed_chat_ids

    def is_admin(self, user_id: int | None) -> bool:
        return user_id is not None and user_id in self.settings.telegram.admin_user_ids

    # -- summary single flight --------------------------------------------

    def try_begin_summary(self, chat_id: int) -> bool:
        """One summary at a time per chat, with a short cooldown.

        Without this, tapping the inline keyboard repeatedly starts concurrent
        LLM runs and can drain the monthly budget in a minute.
        """
        if chat_id in self._summary_inflight:
            return False

        now = time.monotonic()
        if now - self._summary_last.get(chat_id, 0.0) < self.summary_cooldown:
            return False

        self._summary_inflight.add(chat_id)
        return True

    def end_summary(self, chat_id: int) -> None:
        self._summary_inflight.discard(chat_id)
        self._summary_last[chat_id] = time.monotonic()

    # -- status ------------------------------------------------------------

    async def llm_status(self) -> LLMStatus:
        """Single place that knows how to interpret the summarizer.

        Handlers format this; they do not introspect implementations.
        """
        config = self.settings.llm
        if isinstance(self.summarizer, LLMGateway):
            usage = await self.summarizer.usage_summary()
            return LLMStatus(
                enabled=True,
                model=config.model,
                policy=config.policy,
                budget_usd=config.monthly_budget_usd,
                spent_usd=usage["spent"],
                remaining_usd=usage["remaining"],
                catalog_models=int(usage["models"]),
                strict_models=int(usage["strict_models"]),
                roast_budget_usd=config.roast_budget_usd,
                roast_spent_usd=usage["roast_spent"],
                games_budget_usd=config.games_budget_usd,
                games_spent_usd=usage["games_spent"],
            )
        return LLMStatus(
            enabled=False,
            model=config.model,
            policy=config.policy,
            budget_usd=config.monthly_budget_usd,
            spent_usd=0.0,
            remaining_usd=config.monthly_budget_usd,
            catalog_models=0,
            strict_models=0,
            roast_budget_usd=config.roast_budget_usd,
            games_budget_usd=config.games_budget_usd,
        )
