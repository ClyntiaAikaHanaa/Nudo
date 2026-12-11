"""SQLite persistence for tasks."""

import sqlite3
from datetime import datetime
from pathlib import Path

from app.models.task import Task, TaskStatus, normalize_source_status


class TaskRepository:
    """Store tasks in a local SQLite database."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = str(database_path)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=5)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    priority INTEGER NOT NULL DEFAULT 2,
                    due_at TEXT,
                    status TEXT NOT NULL DEFAULT 'todo',
                    created_at TEXT NOT NULL,
                    source TEXT,
                    external_id TEXT,
                    course TEXT NOT NULL DEFAULT '',
                    synced_at TEXT,
                    missing_from_source INTEGER NOT NULL DEFAULT 0,
                    event_type TEXT NOT NULL DEFAULT 'event',
                    external_url TEXT NOT NULL DEFAULT '',
                    source_status TEXT NOT NULL DEFAULT '',
                    priority_source TEXT NOT NULL DEFAULT 'manual'
                )
                """
            )
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(tasks)").fetchall()
            }
            migrations = {
                "source": "ALTER TABLE tasks ADD COLUMN source TEXT",
                "external_id": "ALTER TABLE tasks ADD COLUMN external_id TEXT",
                "course": "ALTER TABLE tasks ADD COLUMN course TEXT NOT NULL DEFAULT ''",
                "synced_at": "ALTER TABLE tasks ADD COLUMN synced_at TEXT",
                "missing_from_source": "ALTER TABLE tasks ADD COLUMN missing_from_source INTEGER NOT NULL DEFAULT 0",
                "event_type": "ALTER TABLE tasks ADD COLUMN event_type TEXT NOT NULL DEFAULT 'event'",
                "external_url": "ALTER TABLE tasks ADD COLUMN external_url TEXT NOT NULL DEFAULT ''",
                "source_status": "ALTER TABLE tasks ADD COLUMN source_status TEXT NOT NULL DEFAULT ''",
                "priority_source": "ALTER TABLE tasks ADD COLUMN priority_source TEXT NOT NULL DEFAULT 'manual'",
            }
            for name, statement in migrations.items():
                if name not in columns:
                    connection.execute(statement)
            connection.execute(
                """
                UPDATE tasks SET priority_source = 'auto'
                WHERE source = 'olu' AND (priority_source IS NULL OR priority_source = '')
                """
            )
            connection.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_external_identity
                ON tasks(source, external_id)
                WHERE source IS NOT NULL AND external_id IS NOT NULL
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS sync_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    added INTEGER NOT NULL DEFAULT 0,
                    updated INTEGER NOT NULL DEFAULT 0,
                    unchanged INTEGER NOT NULL DEFAULT 0,
                    missing INTEGER NOT NULL DEFAULT 0,
                    errors INTEGER NOT NULL DEFAULT 0,
                    error_summary TEXT NOT NULL DEFAULT ''
                )
                """
            )
            # Chat history table - persists across sessions
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sender TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def list_tasks(self) -> list[Task]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM tasks
                ORDER BY status = 'done', missing_from_source,
                         CASE WHEN due_at IS NULL THEN 1 ELSE 0 END,
                         due_at, priority, created_at DESC
                """
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def add(self, task: Task) -> Task:
        created_at = task.created_at or datetime.now()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO tasks (
                    title, description, priority, due_at, status, created_at,
                    source, external_id, course, synced_at, missing_from_source,
                    event_type, external_url
                    , source_status, priority_source
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task.title,
                    task.description,
                    task.priority,
                    task.due_at.isoformat() if task.due_at else None,
                    task.status.value,
                    created_at.isoformat(),
                    task.source,
                    task.external_id,
                    task.course,
                    task.synced_at.isoformat() if task.synced_at else None,
                    int(task.missing_from_source),
                    task.event_type or "event",
                    task.external_url,
                    task.source_status,
                    task.priority_source,
                ),
            )
            task.id = int(cursor.lastrowid)
            task.created_at = created_at
        return task

    def set_status(self, task_id: int, status: TaskStatus) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE tasks SET status = ? WHERE id = ?", (status.value, task_id)
            )

    def set_priority(self, task_id: int, priority: int, source: str = "manual") -> None:
        if priority not in (1, 2, 3):
            raise ValueError("Priority must be between 1 and 3.")
        with self._connect() as connection:
            connection.execute(
                "UPDATE tasks SET priority = ?, priority_source = ? WHERE id = ?",
                (priority, source, task_id),
            )

    def delete(self, task_id: int) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM tasks WHERE id = ?", (task_id,))

    def clear_missing(self, task_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE tasks SET missing_from_source = 0 WHERE id = ?", (task_id,)
            )

    def find_external(self, source: str, external_id: str) -> Task | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM tasks WHERE source = ? AND external_id = ?",
                (source, external_id),
            ).fetchone()
        return self._from_row(row) if row else None

    def upsert_external(self, task: Task, synced_at: datetime) -> tuple[Task, bool]:
        existing = self.find_external(task.source or "", task.external_id or "")
        if existing is None:
            task.synced_at = synced_at
            task.missing_from_source = False
            return self.add(task), True
        changed = (
            existing.title != task.title
            or existing.due_at != task.due_at
            or existing.course != task.course
            or existing.description != task.description
            or existing.event_type != task.event_type
            or existing.external_url != task.external_url
            or existing.source_status != task.source_status
            or (existing.priority_source == "auto" and existing.priority != task.priority)
            or existing.missing_from_source
        )
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE tasks
                SET title = ?, description = ?, due_at = ?, course = ?,
                    event_type = ?, external_url = ?, source_status = ?,
                    priority = CASE WHEN priority_source = 'auto' THEN ? ELSE priority END,
                    priority_source = CASE WHEN priority_source = 'auto' THEN 'auto' ELSE priority_source END,
                    synced_at = ?,
                    missing_from_source = 0
                WHERE id = ?
                """,
                (
                    task.title,
                    task.description,
                    task.due_at.isoformat() if task.due_at else None,
                    task.course,
                    task.event_type or "event",
                    task.external_url,
                    task.source_status,
                    task.priority,
                    synced_at.isoformat(),
                    existing.id,
                ),
            )
        existing.title = task.title
        existing.description = task.description
        existing.due_at = task.due_at
        existing.course = task.course
        existing.event_type = task.event_type
        existing.external_url = task.external_url
        existing.source_status = task.source_status
        if existing.priority_source == "auto":
            existing.priority = task.priority
        existing.synced_at = synced_at
        existing.missing_from_source = False
        return existing, changed

    def mark_missing_external(
        self,
        source: str,
        active_from: datetime,
        active_until: datetime,
        synced_at: datetime,
        seen_external_ids: set[str],
    ) -> int:
        placeholders = ", ".join("?" for _ in seen_external_ids)
        exclusion = f"AND external_id NOT IN ({placeholders})" if placeholders else ""
        with self._connect() as connection:
            cursor = connection.execute(
                f"""
                UPDATE tasks
                SET missing_from_source = 1, synced_at = ?
                WHERE source = ? AND due_at >= ? AND due_at <= ?
                  AND missing_from_source = 0
                  {exclusion}
                """,
                (
                    synced_at.isoformat(),
                    source,
                    active_from.isoformat(),
                    active_until.isoformat(),
                    *seen_external_ids,
                ),
            )
        return cursor.rowcount

    def start_sync_log(self, source: str, started_at: datetime) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO sync_log (source, started_at) VALUES (?, ?)",
                (source, started_at.isoformat()),
            )
        return int(cursor.lastrowid)

    def finish_sync_log(self, log_id: int, completed_at: datetime, result: object) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE sync_log
                SET completed_at = ?, added = ?, updated = ?, unchanged = ?,
                    missing = ?, errors = ?, error_summary = ?
                WHERE id = ?
                """,
                (
                    completed_at.isoformat(),
                    result.added,
                    result.updated,
                    result.unchanged,
                    result.missing,
                    result.errors,
                    "; ".join(result.error_messages)[:1000],
                    log_id,
                ),
            )

    def latest_sync_log(self, source: str) -> sqlite3.Row | None:
        with self._connect() as connection:
            return connection.execute(
                "SELECT * FROM sync_log WHERE source = ? ORDER BY id DESC LIMIT 1",
                (source,),
            ).fetchone()

    def get_last_sync_time(self) -> datetime | None:
        """Return the completed_at timestamp of the most recent sync log entry."""
        log = self.latest_sync_log("ical")
        if log and log["completed_at"]:
            return datetime.fromisoformat(log["completed_at"])
        return None

    # ------------------------------------------------------------------ #
    # Chat history                                                         #
    # ------------------------------------------------------------------ #

    def save_chat_message(self, sender: str, message: str) -> None:
        """Save a chat message to the chat_history table."""
        created_at = datetime.now().isoformat()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO chat_history (sender, message, created_at) VALUES (?, ?, ?)",
                (sender, message, created_at),
            )
            connection.commit()

    def list_chat_history(self) -> list[tuple[str, str]]:
        """Return all chat messages ordered by creation time."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT sender, message FROM chat_history ORDER BY id ASC"
            ).fetchall()
        return [(row["sender"], row["message"]) for row in rows]

    def clear_chat_history(self) -> None:
        """Delete all chat messages from the chat_history table."""
        with self._connect() as connection:
            connection.execute("DELETE FROM chat_history")

    @staticmethod
    def _from_row(row: sqlite3.Row) -> Task:
        return Task(
            id=row["id"],
            title=row["title"],
            description=row["description"],
            priority=row["priority"],
            due_at=datetime.fromisoformat(row["due_at"]) if row["due_at"] else None,
            status=TaskStatus(row["status"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            source=row["source"],
            external_id=row["external_id"],
            course=row["course"] or "",
            synced_at=datetime.fromisoformat(row["synced_at"]) if row["synced_at"] else None,
            missing_from_source=bool(row["missing_from_source"]),
            event_type=row["event_type"] or "event",
            external_url=row["external_url"] or "",
            source_status=normalize_source_status(row["source_status"] or "", row["description"] or ""),
            priority_source=row["priority_source"] or "manual",
        )
