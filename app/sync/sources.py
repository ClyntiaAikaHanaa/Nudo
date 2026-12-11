"""Task source adapters, including Moodle iCalendar."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from icalendar import Calendar

from .models import ExternalTask
from app.models.task import normalize_source_status

JAKARTA = ZoneInfo("Asia/Jakarta")
URL_PATTERN = re.compile(r"https?://[^\s)]+", re.IGNORECASE)


def redact_url(value: str) -> str:
    """Hide a URL while retaining a useful diagnostic host/path hint."""
    if not value:
        return ""
    return URL_PATTERN.sub("<redacted-url>", value)


def _extract_event_url(description: str) -> str:
    """Extract an event URL, never the configured feed URL."""
    match = URL_PATTERN.search(description)
    return match.group(0).rstrip("].,") if match else ""


def to_jakarta(value: Any) -> datetime | None:
    """Normalize iCalendar date/datetime values to Asia/Jakarta."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=JAKARTA)
        return value.astimezone(JAKARTA)
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=JAKARTA)
    return None


def _text(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "to_ical"):
        encoded = value.to_ical()
        text = encoded.decode("utf-8") if isinstance(encoded, bytes) else str(encoded)
        return re.sub(r"\\+r", "\r", re.sub(r"\\+n", "\n", text, flags=re.IGNORECASE), flags=re.IGNORECASE).strip()
    if isinstance(value, (list, tuple)):
        return ", ".join(str(item).strip() for item in value if str(item).strip())
    text = str(value)
    text = re.sub(r"\\+n", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"\\+r", "\r", text, flags=re.IGNORECASE)
    return text.strip()


def _property_text(component: Any, *names: str) -> str:
    for name in names:
        value = component.get(name)
        text = _text(value)
        if text:
            return text
    return ""


def _extract_course(component: Any, summary: str, description: str) -> str:
    categories = _property_text(component, "X-MOODLE-COURSE-NAME", "X-MOODLE-COURSE", "CATEGORIES")
    if categories:
        return categories
    class_name = _property_text(component, "X-MOODLE-COURSE-CODE", "X-MOODLE-COURSE-ID", "CLASS")
    if class_name:
        return class_name
    for source in (summary, description):
        match = re.search(r"(?:course|mata kuliah|matakuliah)\s*[:=-]\s*([^|\n]+)", source, re.I)
        if match:
            return match.group(1).strip()
    match = re.match(r"([^:|]+?)\s*[:|-]\s*(?:tugas|quiz|kuis|assignment)\b", summary, re.I)
    return match.group(1).strip() if match else ""


def _extract_source_status(component: Any, description: str) -> str:
    status = _property_text(component, "STATUS", "X-MOODLE-EVENT-STATUS")
    completed = _property_text(component, "COMPLETED", "X-MOODLE-COMPLETED")
    combined = " ".join((status, completed, description)).lower()
    if any(
        marker in combined
        for marker in ("completed", "submitted", "submission", "sudah dikumpulkan", "dikumpulkan")
    ):
        return "completed"
    if any(marker in combined for marker in ("cancelled", "canceled")):
        return "cancelled"
    return normalize_source_status(status, description)


def _extract_type(summary: str, categories: str, description: str) -> str:
    text = " ".join((summary, categories, description)).lower()
    if any(word in text for word in ("quiz", "kuis")):
        return "quiz"
    if any(word in text for word in ("assignment", "tugas", "homework", "praktikum")):
        return "assignment"
    return "event"


def _extract_due(component: Any) -> tuple[datetime | None, bool]:
    for field in ("DTSTART", "DTEND"):
        property_value = component.get(field)
        if property_value is not None:
            raw = property_value.dt
            return to_jakarta(raw), isinstance(raw, date) and not isinstance(raw, datetime)
    trigger = component.get("TRIGGER")
    if trigger is not None:
        raw_trigger = trigger.dt if hasattr(trigger, "dt") else trigger
        if isinstance(raw_trigger, timedelta):
            start = component.get("DTSTART")
            if start is not None:
                return to_jakarta(start.dt) + raw_trigger, False
    return None, False


class TaskSource(ABC):
    """Abstract read-only source of external tasks."""

    name = "external"

    @abstractmethod
    def fetch(self) -> list[ExternalTask]:
        """Fetch and normalize tasks."""


class ICalSource(TaskSource):
    """Fetch a Moodle-compatible iCalendar feed without authentication."""

    name = "olu"

    def __init__(self, url: str, timeout: float = 15.0, retries: int = 2) -> None:
        self.url = url
        self.timeout = timeout
        self.retries = max(0, retries)
        self.etag: str | None = None
        self.last_modified: str | None = None
        self.not_modified = False

    def fetch(self) -> list[ExternalTask]:
        self.not_modified = False
        headers: dict[str, str] = {}
        if self.etag:
            headers["If-None-Match"] = self.etag
        if self.last_modified:
            headers["If-Modified-Since"] = self.last_modified
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                response = httpx.get(self.url, headers=headers, timeout=self.timeout)
                if response.status_code == 304:
                    self.not_modified = True
                    return []
                response.raise_for_status()
                self.etag = response.headers.get("etag", self.etag)
                self.last_modified = response.headers.get("last-modified", self.last_modified)
                return self.parse(response.content)
            except (httpx.HTTPError, ValueError) as error:
                last_error = error
                if attempt < self.retries:
                    continue
        raise RuntimeError(f"Gagal mengambil feed OLU: {type(last_error).__name__}")

    @staticmethod
    def parse(payload: bytes) -> list[ExternalTask]:
        calendar = Calendar.from_ical(payload)
        result: dict[str, ExternalTask] = {}
        for component in calendar.walk("VEVENT"):
            try:
                uid = str(component.get("UID", "")).strip()
                summary = str(component.get("SUMMARY", "")).strip()
                if not uid or not summary:
                    continue
                categories = _text(component.get("CATEGORIES"))
                description = _text(component.get("DESCRIPTION"))
                url = _text(component.get("URL"))
                if not url:
                    url = _extract_event_url(description)
                due_at, is_all_day = _extract_due(component)
                course = _extract_course(component, summary, description)
                task = ExternalTask(
                    external_id=uid,
                    title=summary,
                    description=description,
                    course=course,
                    due_at=due_at,
                    url=url,
                    event_type=_extract_type(summary, categories, description),
                    is_all_day=is_all_day,
                    source_status=_extract_source_status(component, description),
                )
                result[uid] = task
            except (TypeError, ValueError, KeyError):
                continue
        return list(result.values())


class MockTaskSource(TaskSource):
    """Deterministic source used by offline demos and tests."""

    name = "olu"

    def __init__(self, tasks: list[ExternalTask] | None = None) -> None:
        self.tasks = tasks or [
            ExternalTask(
                external_id="demo-olu-1",
                title="Kuis Basis Data",
                course="Basis Data",
                due_at=datetime.now(JAKARTA) + timedelta(days=3),
            )
        ]

    def fetch(self) -> list[ExternalTask]:
        return list(self.tasks)
