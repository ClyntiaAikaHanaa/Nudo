"""SQLite persistence for the Catatan Kilat scratchpad."""

import sqlite3
from datetime import datetime
from pathlib import Path

from app.models.scratch_note import ScratchNote


class ScratchpadRepository:
    """Store scratch notes in the same local database as the tasks."""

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
                CREATE TABLE IF NOT EXISTS catatan_kilat (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    judul TEXT NOT NULL DEFAULT '',
                    konten TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def add(self, judul: str, konten: str, created_at: datetime | None = None) -> ScratchNote:
        stamp = created_at or datetime.now()
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO catatan_kilat (judul, konten, created_at) VALUES (?, ?, ?)",
                (judul.strip(), konten, stamp.isoformat()),
            )
            note_id = int(cursor.lastrowid)
        return ScratchNote(id=note_id, judul=judul.strip(), konten=konten, created_at=stamp)

    def list_recent(self) -> list[ScratchNote]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id, judul, konten, created_at FROM catatan_kilat "
                "ORDER BY created_at DESC, id DESC"
            ).fetchall()
        return [self._note_from_row(row) for row in rows]

    def update(self, note_id: int, judul: str, konten: str) -> bool:
        """Rewrite an existing note; its stamp stays where it was, so the drawer
        does not reshuffle just because somebody edited an old thought."""
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE catatan_kilat SET judul = ?, konten = ? WHERE id = ?",
                (judul.strip(), konten, note_id),
            )
        return cursor.rowcount > 0

    def delete(self, note_id: int) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM catatan_kilat WHERE id = ?", (note_id,)
            )
        return cursor.rowcount > 0

    @staticmethod
    def _note_from_row(row: sqlite3.Row) -> ScratchNote:
        return ScratchNote(
            id=int(row["id"]),
            judul=row["judul"] or "",
            konten=row["konten"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )
