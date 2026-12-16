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

    Warnings and errors are kept apart from normal activity, so a chatty hour
    can never push out the one line that explains a failure.

    Secrets are redacted on the way in: an exception can carry a URL with the
    bot token, and these lines end up in a chat. Tracebacks are reduced to the
    exception itself; the full one is in the container's log.
    """

    def __init__(self, capacity: int = RECENT_CAPACITY) -> None:
        super().__init__(logging.INFO)
        self._problems: deque[LogLine] = deque(maxlen=capacity)
        self._activity: deque[LogLine] = deque(maxlen=capacity)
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
            kept = self._problems if record.levelno >= logging.WARNING else self._activity
            kept.append(LogLine(at, record.levelno, record.name, text))
        except Exception:
            self.handleError(record)

    def recent(self, limit: int, *, level: int = logging.WARNING) -> list[LogLine]:
        """The newest ``limit`` lines at ``level`` or above, oldest first."""
        lines = [line for line in (*self._activity, *self._problems) if line.level >= level]
        return sorted(lines, key=lambda line: line.at)[-limit:]


# One per process, like the root logger it listens to.
recent_logs = RecentLogs()


def configure_logging(level: str, *, secrets: Iterable[str] = ()) -> None:
    logging.basicConfig(level=level.upper(), format=FORMAT)
    recent_logs.redact(secrets)
    root = logging.getLogger()
    if recent_logs not in root.handlers:
        root.addHandler(recent_logs)
    # One line per HTTP call, and two per scheduled job: with several jobs a
    # minute that is most of the log. Their warnings still get through.
    for noisy in ("httpx", "httpx2", "httpcore", "openai", "urllib3", "apscheduler"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
