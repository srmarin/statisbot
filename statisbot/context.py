"""Application context.

Explicit dependencies on purpose: no module-level connection, no globals. The
context is built once during ``post_init`` and stored in ``bot_data``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from statisbot.config import Settings
from statisbot.db.connection import Database
from statisbot.db.repositories import JobRunRepository, MessageRepository, UserRepository
from statisbot.domain.time import ChatClock
from statisbot.services.summarizer import NullSummarizer, Summarizer


@dataclass(slots=True)
class AppContext:
    settings: Settings
    clock: ChatClock
    db: Database
    messages: MessageRepository
    users: UserRepository
    jobs: JobRunRepository
    summarizer: Summarizer = field(default_factory=NullSummarizer)

    @classmethod
    def build(
        cls,
        settings: Settings,
        db: Database,
        summarizer: Summarizer | None = None,
    ) -> AppContext:
        return cls(
            settings=settings,
            clock=ChatClock(settings.app.tz),
            db=db,
            messages=MessageRepository(db),
            users=UserRepository(db),
            jobs=JobRunRepository(db),
            summarizer=summarizer or NullSummarizer(),
        )

    def allows_chat(self, chat_id: int) -> bool:
        return chat_id in self.settings.telegram.allowed_chat_ids

    def is_admin(self, user_id: int | None) -> bool:
        return user_id is not None and user_id in self.settings.telegram.admin_user_ids
