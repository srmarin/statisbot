"""Results of a privacy operation, kept free of database and Telegram types."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ForgetReport:
    """Per-table deletion counts plus what happened to the backups."""

    deleted: dict[str, int] = field(default_factory=dict)
    vacuumed: bool = True
    backups_scrubbed: int = 0
    backups_failed: tuple[Path, ...] = ()

    @property
    def messages(self) -> int:
        return self.deleted.get("messages", 0)

    @property
    def failed_backups(self) -> int:
        return len(self.backups_failed)


@dataclass(frozen=True, slots=True)
class RetentionReport:
    """Per-table purge counts plus expired backup files."""

    deleted: dict[str, int] = field(default_factory=dict)
    expired_backups: int = 0
    expired_pre_migration: int = 0
    vacuumed: bool = True

    def count(self, table: str) -> int:
        return self.deleted.get(table, 0)

    @property
    def total(self) -> int:
        return sum(self.deleted.values())


@dataclass(frozen=True, slots=True)
class ProgressionReport:
    """Outcome of a scoped progression opt-out."""

    deleted: dict[str, int] = field(default_factory=dict)
    vacuumed: bool = True
    backups_scrubbed: int = 0
    backups_failed: tuple[Path, ...] = ()

    @property
    def total(self) -> int:
        return sum(self.deleted.values())

    @property
    def failed_backups(self) -> int:
        return len(self.backups_failed)
