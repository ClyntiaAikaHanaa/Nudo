"""Task domain model."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
import re


def normalize_source_status(value: str, description: str = "") -> str:
    """Normalize Moodle status variants to a small UI-safe vocabulary."""
    combined = f"{value} {description}".strip().lower()
    compact = re.sub(r"[\s_-]+", "", combined)
    if any(token in compact for token in ("submitted", "submission", "completed", "sudahdikumpulkan", "done", "graded")):
        return "completed"
    if any(token in compact for token in ("cancelled", "canceled", "dibatalkan")):
        return "cancelled"
    return value.strip().lower()


class TaskStatus(StrEnum):
    TODO = "todo"
    DONE = "done"


@dataclass(slots=True)
class Task:
    """A single user task."""

    title: str
    description: str = ""
    priority: int = 2
    due_at: datetime | None = None
    status: TaskStatus = TaskStatus.TODO
    created_at: datetime | None = None
    id: int | None = None
    source: str | None = None
    external_id: str | None = None
    course: str = ""
    synced_at: datetime | None = None
    missing_from_source: bool = False
    event_type: str = ""
    external_url: str = ""
    source_status: str = ""
    priority_source: str = "manual"

    @property
    def is_completed(self) -> bool:
        return self.status is TaskStatus.DONE
