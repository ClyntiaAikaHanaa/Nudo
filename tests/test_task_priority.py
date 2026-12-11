from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.task_priority import automatic_priority

JAKARTA = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 10, 25, 12, 0, tzinfo=JAKARTA)


def test_automatic_priority_boundaries():
    assert automatic_priority(NOW - timedelta(minutes=1), now=NOW) == 1
    assert automatic_priority(NOW + timedelta(days=2), now=NOW) == 1
    assert automatic_priority(NOW + timedelta(days=2, minutes=1), now=NOW) == 2
    assert automatic_priority(NOW + timedelta(days=7), now=NOW) == 2
    assert automatic_priority(NOW + timedelta(days=7, minutes=1), now=NOW) == 3
    assert automatic_priority(None, now=NOW) == 3


def test_completed_olu_task_is_not_escalated():
    assert automatic_priority(
        NOW - timedelta(days=30), source_status=" SUBMITTED ", now=NOW
    ) == 2
