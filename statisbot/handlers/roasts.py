"""Weekly roast wiring. There is no command: /bromas is the switch."""

from __future__ import annotations

from statisbot.context import AppContext
from statisbot.db.roasts import RoastRepository
from statisbot.services.roasts import Roaster, RoastService


def build_roast_service(app: AppContext) -> RoastService:
    # Only the real gateway can roast. With no API key the summarizer is a
    # NullSummarizer, and the roast falls back to canned lines.
    roaster = app.summarizer if isinstance(app.summarizer, Roaster) else None
    return RoastService(
        RoastRepository(app.db),
        app.activity,
        app.prefs,
        app.users,
        app.clock,
        roaster,
    )
