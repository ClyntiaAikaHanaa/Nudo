"""Synchronization orchestration for external tasks."""

from datetime import datetime, timedelta
from threading import Lock
from zoneinfo import ZoneInfo

from app.models.task import Task, normalize_source_status
from app.repositories.task_repository import TaskRepository
from app.services.task_priority import automatic_priority

from .models import SyncResult
from .sources import TaskSource

JAKARTA = ZoneInfo("Asia/Jakarta")


class SyncService:
    """Perform idempotent, one-way task synchronization."""

    def __init__(self, repository: TaskRepository, source: TaskSource, sync_window_days: int = 60):
        self.repository = repository
        self.source = source
        self.sync_window_days = max(1, sync_window_days)
        self._lock = Lock()

    def sync(self) -> SyncResult:
        if not self._lock.acquire(blocking=False):
            now = datetime.now(JAKARTA)
            return SyncResult(self.source.name, now, now, errors=1, error_messages=["Sinkronisasi sedang berjalan."])
        started = datetime.now(JAKARTA)
        result = SyncResult(self.source.name, started)
        log_id = self.repository.start_sync_log(self.source.name, started)
        try:
            try:
                external_tasks = self.source.fetch()
            except Exception as error:
                result.errors = 1
                result.error_messages.append(str(error)[:300])
                return result
            if getattr(self.source, "not_modified", False):
                result.completed_at = datetime.now(JAKARTA)
                return result
            synced_at = datetime.now(JAKARTA)
            seen: set[str] = set()
            for external in external_tasks:
                if external.external_id in seen:
                    continue
                seen.add(external.external_id)
                task = Task(
                    title=external.title,
                    description=external.description,
                    priority=automatic_priority(
                        external.due_at,
                        external.source_status,
                        synced_at,
                    ),
                    due_at=external.due_at,
                    source=self.source.name,
                    external_id=external.external_id,
                    course=external.course,
                    event_type=external.event_type,
                    external_url=external.url,
                    source_status=external.source_status,
                    priority_source="auto",
                )
                existing = self.repository.find_external(self.source.name, external.external_id)
                if existing and normalize_source_status(external.source_status) == "completed":
                    task.priority = existing.priority
                previous_signature = (
                    existing.title,
                    existing.due_at,
                    existing.course,
                ) if existing else None
                saved, added_or_changed = self.repository.upsert_external(task, synced_at)
                if existing is None:
                    result.added += 1
                elif not added_or_changed and previous_signature == (saved.title, saved.due_at, saved.course):
                    result.unchanged += 1
                else:
                    result.updated += 1
            result.missing = self.repository.mark_missing_external(
                self.source.name,
                synced_at,
                synced_at + timedelta(days=self.sync_window_days),
                synced_at,
                seen,
            )
            return result
        finally:
            result.completed_at = datetime.now(JAKARTA)
            self.repository.finish_sync_log(log_id, result.completed_at, result)
            self._lock.release()
