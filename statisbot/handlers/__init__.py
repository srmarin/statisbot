"""Handler wiring.

Handlers are plain classes with an explicit :class:`AppContext` dependency, so
a test can build one with fake services and no Telegram runtime.
"""

from __future__ import annotations

from dataclasses import dataclass

from statisbot.context import AppContext
from statisbot.handlers.admin import AdminHandlers
from statisbot.handlers.charts import ChartHandlers
from statisbot.handlers.ingest import IngestHandlers
from statisbot.handlers.jobs import JobRunner
from statisbot.handlers.misc import MiscHandlers
from statisbot.handlers.privacy import PrivacyHandlers
from statisbot.handlers.stats import StatsHandlers
from statisbot.handlers.summary import SummaryHandlers


@dataclass(frozen=True, slots=True)
class Handlers:
    stats: StatsHandlers
    summary: SummaryHandlers
    charts: ChartHandlers
    privacy: PrivacyHandlers
    misc: MiscHandlers
    admin: AdminHandlers
    ingest: IngestHandlers
    jobs: JobRunner


def build_handlers(app: AppContext) -> Handlers:
    return Handlers(
        stats=StatsHandlers(app),
        summary=SummaryHandlers(app),
        charts=ChartHandlers(app),
        privacy=PrivacyHandlers(app),
        misc=MiscHandlers(app),
        admin=AdminHandlers(app),
        ingest=IngestHandlers(app),
        jobs=JobRunner(app),
    )
