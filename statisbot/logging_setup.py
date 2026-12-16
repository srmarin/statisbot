"""Logging setup. Message contents are never logged at any level."""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
RECENT_CAPACITY = 300
MAX_LINE = 400


@dataclass(frozen=True, slots=True)
class LogLine:
    at: datetime
    level: int
    name: str
    text: str


class RecentLogs(logging.Handler):
    """The last lines, in memory, for /logs. A restart empties it.

    Secrets are redacted on the way in: an exception can carry a URL with the
    bot token, and these lines end up in a chat. Tracebacks are reduced to the
    exception itself; the full one is in the container's log.
    """

    def __init__(self, capacity: int = RECENT_CAPACITY) -> None:
        super().__init__(logging.INFO)
        self._lines: deque[LogLine] = deque(maxlen=capacity)
        self._secrets: tuple[str, ...] = ()

    def redact(self, secrets: Iterable[str]) -> None:
        self._secrets = tuple(secret for secret in secrets if secret)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                error = record.exc_info[1]
                text += f" | {type(error).__name__}: {error}"
            for secret in self._secrets:
                text = text.replace(secret, "***")
            text = " ".join(text.split())
            if len(text) > MAX_LINE:
                text = text[: MAX_LINE - 1] + "…"
            at = datetime.fromtimestamp(record.created, UTC)
            self._lines.append(LogLine(at, record.levelno, record.name, text))
        except Exception:
            self.handleError(record)

    def recent(self, limit: int, *, level: int = logging.WARNING) -> list[LogLine]:
        """The newest ``limit`` lines at ``level`` or above, oldest first."""
        return [line for line in list(self._lines) if line.level >= level][-limit:]


# One per process, like the root logger it listens to.
recent_logs = RecentLogs()


def configure_logging(level: str, *, secrets: Iterable[str] = ()) -> None:
    logging.basicConfig(level=level.upper(), format=FORMAT)
    recent_logs.redact(secrets)
    root = logging.getLogger()
    if recent_logs not in root.handlers:
        root.addHandler(recent_logs)
    # These log every HTTP call at DEBUG and are useless outside debugging.
    for noisy in ("httpx", "httpcore", "openai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
