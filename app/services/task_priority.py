"""Transparent priority rules for externally synchronized tasks."""

from datetime import datetime
from zoneinfo import ZoneInfo

from app.models.task import normalize_source_status

JAKARTA = ZoneInfo("Asia/Jakarta")


def automatic_priority(
    due_at: datetime | None,
    source_status: str = "",
    now: datetime | None = None,
) -> int:
    """Return OLU priority: high <=2d/overdue, medium 3-7d, low otherwise."""
    if normalize_source_status(source_status) == "completed":
        return 2
    if due_at is None:
        return 3
    current = now or datetime.now(JAKARTA)
    local_due = due_at.astimezone(JAKARTA) if due_at.tzinfo else due_at.replace(tzinfo=JAKARTA)
    delta_days = (local_due - current).total_seconds() / 86400
    if delta_days <= 2:
        return 1
    if delta_days <= 7:
        return 2
    return 3
