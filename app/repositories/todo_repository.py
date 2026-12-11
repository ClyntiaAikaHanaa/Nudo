"""SQLite persistence for the Hari ini TO DO LIST card's manual items."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class ManualTodo:
    id: int
    text: str
    completed: bool
    created_date: str
    completed_date: str | None


class TodoRepository:
    """Manual to-dos plus the day-markers that sink checked sync tasks."""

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
                CREATE TABLE IF NOT EXISTS manual_todos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    completed INTEGER NOT NULL DEFAULT 0,
                    created_date TEXT NOT NULL,
                    completed_date TEXT
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS todo_sync_done (
                    task_id INTEGER PRIMARY KEY,
                    done_date TEXT NOT NULL
                )
                """
            )

    def list_todos(self) -> list[ManualTodo]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM manual_todos ORDER BY completed, id"
            ).fetchall()
        return [
            ManualTodo(
                row["id"],
                row["text"],
                bool(row["completed"]),
                row["created_date"],
                row["completed_date"],
            )
            for row in rows
        ]

    def add(self, text: str, created_date: str) -> ManualTodo:
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO manual_todos (text, created_date) VALUES (?, ?)",
                (text, created_date),
            )
            todo_id = int(cursor.lastrowid)
        return ManualTodo(todo_id, text, False, created_date, None)

    def set_completed(self, todo_id: int, completed: bool, date: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE manual_todos SET completed = ?, completed_date = ? WHERE id = ?",
                (int(completed), date if completed else None, todo_id),
            )

    def delete(self, todo_id: int) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM manual_todos WHERE id = ?", (todo_id,))

    def mark_sync_done(self, task_id: int, date: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO todo_sync_done (task_id, done_date) VALUES (?, ?)",
                (task_id, date),
            )

    def unmark_sync_done(self, task_id: int) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM todo_sync_done WHERE task_id = ?", (task_id,))

    def sync_done_on(self, date: str) -> set[int]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT task_id FROM todo_sync_done WHERE done_date = ?", (date,)
            ).fetchall()
        return {row["task_id"] for row in rows}

    def purge_before(self, date: str) -> None:
        """Drop yesterday's checked items; unfinished ones carry over."""
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM manual_todos "
                "WHERE completed = 1 AND completed_date IS NOT NULL AND completed_date < ?",
                (date,),
            )
            connection.execute("DELETE FROM todo_sync_done WHERE done_date < ?", (date,))