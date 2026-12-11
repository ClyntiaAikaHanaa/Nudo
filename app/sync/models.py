"""Contracts for external task synchronization."""

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True, slots=True)
class ExternalTask:
    """Normalized task received from a read-only external source."""

    external_id: str
    title: str
    description: str = ""
    course: str = ""
    due_at: datetime | None = None
    url: str = ""
    event_type: str = "event"
    is_all_day: bool = False
    source_status: str = ""


@dataclass(slots=True)
class SyncResult:
    """Counters and safe diagnostics produced by one sync run."""

    source: str
    started_at: datetime
    completed_at: datetime | None = None
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    missing: int = 0
    errors: int = 0
    error_messages: list[str] = field(default_factory=list)

    @property
    def total_changes(self) -> int:
        return self.added + self.updated
