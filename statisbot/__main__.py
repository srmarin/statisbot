"""Entry point: ``python -m statisbot``."""

from __future__ import annotations

import logging
import os
import sys

from pydantic import ValidationError
from telegram.error import TelegramError

from statisbot.bot import run
from statisbot.config import load_settings
from statisbot.logging_setup import configure_logging

logger = logging.getLogger(__name__)

EXIT_CONFIG = 2


def main() -> int:
    # The database holds plaintext message history. Create every file and
    # directory owner-only from the very first write, before load_settings can
    # create anything. Database.connect() also enforces the mode explicitly.
    os.umask(0o077)
    try:
        settings = load_settings()
    except ValidationError as exc:
        print(f"Invalid configuration:\n{exc}", file=sys.stderr)
        return EXIT_CONFIG

    configure_logging(
        settings.app.log_level,
        secrets=(
            settings.telegram.bot_token.get_secret_value(),
            settings.llm.api_key.get_secret_value(),
        ),
    )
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
