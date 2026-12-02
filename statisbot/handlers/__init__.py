"""Handler wiring.

Handlers are plain classes with an explicit :class:`AppContext` dependency, so
a test can build one with fake services and no Telegram runtime.
"""

from __future__ import annotations

from dataclasses import dataclass

from statisbot.context import AppContext
from statisbot.handlers.admin import AdminHandlers
from statisbot.handlers.charts import ChartHandlers
from statisbot.handlers.duels import DuelHandlers
from statisbot.handlers.ingest import IngestHandlers
from statisbot.handlers.jobs import JobRunner
from statisbot.handlers.misc import MiscHandlers
from statisbot.handlers.moments import MomentHandlers
from statisbot.handlers.plants import PlantHandlers
from statisbot.handlers.privacy import PrivacyHandlers
from statisbot.handlers.quests import QuestHandlers
from statisbot.handlers.stats import StatsHandlers
from statisbot.handlers.streaks import StreakHandlers
from statisbot.handlers.summary import SummaryHandlers
from statisbot.handlers.titles import TitleHandlers
from statisbot.handlers.wrapped import WrappedHandlers


@dataclass(frozen=True, slots=True)
class Handlers:
    stats: StatsHandlers
    summary: SummaryHandlers
    charts: ChartHandlers
    duels: DuelHandlers
    privacy: PrivacyHandlers
    misc: MiscHandlers
    admin: AdminHandlers
    ingest: IngestHandlers
    jobs: JobRunner
    streaks: StreakHandlers
    moments: MomentHandlers
    titles: TitleHandlers
    plants: PlantHandlers
    wrapped: WrappedHandlers
    quests: QuestHandlers


def build_handlers(app: AppContext) -> Handlers:
    return Handlers(
        stats=StatsHandlers(app),
        summary=SummaryHandlers(app),
        charts=ChartHandlers(app),
        duels=DuelHandlers(app),
        privacy=PrivacyHandlers(app),
        misc=MiscHandlers(app),
        admin=AdminHandlers(app),
        ingest=IngestHandlers(app),
        jobs=JobRunner(app),
        streaks=StreakHandlers(app),
        moments=MomentHandlers(app),
        titles=TitleHandlers(app),
        plants=PlantHandlers(app),
        wrapped=WrappedHandlers(app),
        quests=QuestHandlers(app),
    )
