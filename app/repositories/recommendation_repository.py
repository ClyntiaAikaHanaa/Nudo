"""SQLite persistence for generated activity recommendations."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from app.ai.recommendations import ActivityRecommendation


class RecommendationRepository:
    """Store the latest generated recommendations for each context."""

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
                CREATE TABLE IF NOT EXISTS activity_recommendations (
                    context_key TEXT PRIMARY KEY,
                    provider_name TEXT NOT NULL,
                    model_name TEXT NOT NULL DEFAULT '',
                    items_json TEXT NOT NULL,
                    generated_at TEXT NOT NULL
                )
                """
            )

    def save(
        self,
        context_key: str,
        recommendations: list[ActivityRecommendation],
        provider_name: str,
        model_name: str = "",
    ) -> None:
        items = [
            {
                "duration_minutes": item.duration_minutes,
                "title": item.title,
                "reason": item.reason,
            }
            for item in recommendations
        ]
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO activity_recommendations (
                    context_key, provider_name, model_name, items_json, generated_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(context_key) DO UPDATE SET
                    provider_name = excluded.provider_name,
                    model_name = excluded.model_name,
                    items_json = excluded.items_json,
                    generated_at = excluded.generated_at
                """,
                (
                    context_key,
                    provider_name,
                    model_name,
                    json.dumps(items, ensure_ascii=False, separators=(",", ":")),
                    datetime.now().astimezone().isoformat(),
                ),
            )

    def get(
        self,
        context_key: str,
    ) -> tuple[list[ActivityRecommendation], str, str] | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT items_json, provider_name, model_name
                FROM activity_recommendations
                WHERE context_key = ?
                """,
                (context_key,),
            ).fetchone()
        if row is None:
            return None
        try:
            payload: Any = json.loads(row["items_json"])
            items = [
                ActivityRecommendation(
                    int(item["duration_minutes"]),
                    str(item["title"]),
                    str(item["reason"]),
                )
                for item in payload
            ]
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None
        if len(items) != 3:
            return None
        return items, str(row["provider_name"]), str(row["model_name"])

    def get_latest(self) -> tuple[list[ActivityRecommendation], str, str] | None:
        """Return the newest valid recommendation, regardless of provider/model."""
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT items_json, provider_name, model_name
                FROM activity_recommendations
                ORDER BY generated_at DESC
                LIMIT 1
                """
            ).fetchone()
        if row is None:
            return None
        try:
            payload: Any = json.loads(row["items_json"])
            items = [
                ActivityRecommendation(
                    int(item["duration_minutes"]),
                    str(item["title"]),
                    str(item["reason"]),
                )
                for item in payload
            ]
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None
        if len(items) != 3:
            return None
        return items, str(row["provider_name"]), str(row["model_name"])
