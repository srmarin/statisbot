"""Entry point: ``python -m statisbot``."""

from __future__ import annotations

import logging
import sys

from pydantic import ValidationError
from telegram.error import TelegramError

from statisbot.bot import run
from statisbot.config import load_settings
from statisbot.logging_setup import configure_logging

logger = logging.getLogger(__name__)

EXIT_CONFIG = 2


def main() -> int:
    try:
        settings = load_settings()
    except ValidationError as exc:
        print(f"Invalid configuration:\n{exc}", file=sys.stderr)
        return EXIT_CONFIG

    configure_logging(settings.app.log_level)
    logger.info("starting statisbot")

    try:
        run(settings)
    except (RuntimeError, TelegramError) as exc:
        # A bad token or a missing setting must read as one line, not a traceback.
        logger.error("%s", exc)
        return EXIT_CONFIG
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
