"""The 21:00 daily edition: which sections it is made of.

This is the one place a feature registers an evening block. Add an
:class:`~statisbot.services.editions.EditionSection` to
:func:`edition_sections`; scheduling, catch-up, the one-post-per-chat-per-day
claim and the Telegram budget are already handled by the task and composer.
"""

from __future__ import annotations

from statisbot.context import AppContext
from statisbot.handlers.quests import build_quest_service
from statisbot.services.editions import EditionComposer, EditionSection, EditionTask
from statisbot.services.moments import MomentSection
from statisbot.services.onthisday import OnThisDaySection
from statisbot.services.questions import QuestionSection
from statisbot.services.quests import QuestSection
from statisbot.services.streaks import StreakSection, StreakService


def edition_sections(app: AppContext) -> list[EditionSection]:
    """Every section of the daily edition; the composer orders them by ``order``."""
    return [
        StreakSection(StreakService(app.activity, app.users, app.prefs)),
        MomentSection(app.messages, app.users),
        OnThisDaySection(app.messages, app.users, app.settings.app.retention_days),
        QuestSection(build_quest_service(app)),
        QuestionSection(app.messages, app.users),
    ]


def edition_task(app: AppContext) -> EditionTask:
    return EditionTask(EditionComposer(edition_sections(app)), app.clock)
