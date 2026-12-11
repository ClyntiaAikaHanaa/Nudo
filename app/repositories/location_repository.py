"""SQLite persistence for saved locations and travel estimate cache."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.models.location import Location, LocationType, MAX_CUSTOM_LOCATIONS

JAKARTA = ZoneInfo("Asia/Jakarta")
TRAVEL_CACHE_TTL_HOURS = 6


class LocationRepository:
    """CRUD for user-saved locations and travel estimate cache, stored in SQLite."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = str(database_path)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS locations (
                    id      INTEGER PRIMARY KEY AUTOINCREMENT,
                    name    TEXT NOT NULL,
                    address TEXT NOT NULL,
                    lat     REAL,
                    lng     REAL,
                    type    TEXT NOT NULL DEFAULT 'custom'
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS travel_cache (
                    cache_key   TEXT PRIMARY KEY,
                    value_json  TEXT NOT NULL,
                    cached_at   TEXT NOT NULL
                )
                """
            )
            # Quota usage tracking table - persists across sessions
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS quota_usage (
                    month   TEXT PRIMARY KEY,
                    count   INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            # Ensure the two fixed-type slots (home, campus) always exist as rows.
            for loc_type, default_name in (
                (LocationType.HOME, "Rumah"),
                (LocationType.CAMPUS, "Kampus"),
            ):
                existing = conn.execute(
                    "SELECT id FROM locations WHERE type = ?", (str(loc_type),)
                ).fetchone()
                if existing is None:
                    conn.execute(
                        "INSERT INTO locations (name, address, type) VALUES (?, ?, ?)",
                        (default_name, "", str(loc_type)),
                    )

    # ------------------------------------------------------------------ #
    # Locations                                                            #
    # ------------------------------------------------------------------ #

    def list_locations(self) -> list[Location]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM locations ORDER BY CASE type WHEN 'home' THEN 0 WHEN 'campus' THEN 1 ELSE 2 END, id"
            ).fetchall()
        return [self._location_from_row(row) for row in rows]

    def get_location(self, location_id: int) -> Location | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM locations WHERE id = ?", (location_id,)
            ).fetchone()
        return self._location_from_row(row) if row else None

    def get_by_type(self, loc_type: LocationType) -> Location | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM locations WHERE type = ?", (str(loc_type),)
            ).fetchone()
        return self._location_from_row(row) if row else None

    def count_custom(self) -> int:
        with self._connect() as conn:
            result = conn.execute(
                "SELECT COUNT(*) FROM locations WHERE type = 'custom'"
            ).fetchone()
        return result[0] if result else 0

    def save_location(self, location: Location) -> Location:
        """Insert or update a location row. Returns the saved location with id."""
        if location.id is None:
            with self._connect() as conn:
                cursor = conn.execute(
                    "INSERT INTO locations (name, address, lat, lng, type) VALUES (?, ?, ?, ?, ?)",
                    (location.name, location.address, location.lat, location.lng, str(location.type)),
                )
            location.id = int(cursor.lastrowid)
        else:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE locations SET name = ?, address = ?, lat = ?, lng = ?, type = ? WHERE id = ?",
                    (location.name, location.address, location.lat, location.lng, str(location.type), location.id),
                )
        return location

    def delete_location(self, location_id: int) -> None:
        """Delete a custom location. Fixed types (home/campus) cannot be deleted."""
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM locations WHERE id = ? AND type = 'custom'",
                (location_id,),
            )

    # ------------------------------------------------------------------ #
    # Travel estimate cache                                                #
    # ------------------------------------------------------------------ #

    def get_cached_estimate(self, cache_key: str) -> dict | None:
        """Return a cached travel estimate if still fresh (within TTL)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json, cached_at FROM travel_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        if row is None:
            return None
        cached_at = datetime.fromisoformat(row["cached_at"])
        if datetime.now(JAKARTA) - cached_at > timedelta(hours=TRAVEL_CACHE_TTL_HOURS):
            return None
        return json.loads(row["value_json"])

    def set_cached_estimate(self, cache_key: str, data: dict) -> None:
        """Insert or replace a travel estimate in the cache."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO travel_cache (cache_key, value_json, cached_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET value_json = excluded.value_json,
                                                      cached_at  = excluded.cached_at
                """,
                (cache_key, json.dumps(data), datetime.now(JAKARTA).isoformat()),
            )

    def get_latest_route_estimate(
        self,
        origin: tuple[float, float],
        dest: tuple[float, float],
        mode: str,
        departure_date: datetime | None = None,
    ) -> dict | None:
        """Return the newest estimate for this exact route and mode.

        This intentionally ignores freshness only for the exact coordinate pair
        and mode. It is suitable for restoring the last known value after a
        restart, but cannot leak an estimate from another location.
        """
        prefix = (
            f"route:{origin[0]:.5f},{origin[1]:.5f}"
            f":{dest[0]:.5f},{dest[1]:.5f}:{mode}:"
        )
        if departure_date is not None:
            prefix += departure_date.strftime("%Y%m%dT")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM travel_cache "
                "WHERE cache_key LIKE ? ORDER BY cached_at DESC LIMIT 1",
                (f"{prefix}%",),
            ).fetchone()
        return json.loads(row["value_json"]) if row else None

    def get_cached_geocode(self, address: str) -> tuple[float, float] | None:
        """Return permanently cached geocode result for a given address (no TTL)."""
        key = f"geo:{address.strip().lower()}"
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM travel_cache WHERE cache_key = ?", (key,)
            ).fetchone()
        if row is None:
            return None
        data = json.loads(row["value_json"])
        return data["lat"], data["lng"]

    def set_cached_geocode(self, address: str, lat: float, lng: float) -> None:
        """Permanently cache a geocoding result (addresses don't change often)."""
        key = f"geo:{address.strip().lower()}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO travel_cache (cache_key, value_json, cached_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET value_json = excluded.value_json,
                                                      cached_at  = excluded.cached_at
                """,
                (key, json.dumps({"lat": lat, "lng": lng}), datetime.now(JAKARTA).isoformat()),
            )

    def get_all_cached_estimates(self) -> dict[str, dict]:
        """Return all cached travel estimates grouped by transport mode.
        
        Includes stale entries so the UI can show the last known values
        even when cache TTL has expired. Returns a dict mapping mode name
        to the most recent cached estimate data for that mode.
        """
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT cache_key, value_json, cached_at FROM travel_cache "
                "WHERE cache_key NOT LIKE 'geo:%' ORDER BY cached_at DESC"
            ).fetchall()
        # Group by mode, keep the latest per mode.
        # Cache key format: route:{origin}:{dest}:{mode}:{bucket}
        best: dict[str, dict] = {}
        for row in rows:
            data = json.loads(row["value_json"])
            key = row["cache_key"]
            parts = key.split(":")
            if len(parts) >= 5 and parts[0] == "route":
                mode = parts[-2]
            elif len(parts) >= 4:
                mode = parts[3]
            else:
                continue
            if mode not in best:
                best[mode] = data
        return best

    def clear_travel_estimates(self) -> int:
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM travel_cache WHERE cache_key LIKE 'route:%'")
        return cursor.rowcount

    def clear_stale_cache(self) -> int:
        """Remove expired travel estimates. Geocode cache is permanent, so kept."""
        cutoff = (datetime.now(JAKARTA) - timedelta(hours=TRAVEL_CACHE_TTL_HOURS)).isoformat()
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM travel_cache WHERE cached_at < ? AND cache_key NOT LIKE 'geo:%'",
                (cutoff,),
            )
        return cursor.rowcount

    # ------------------------------------------------------------------ #
    # Quota usage tracking                                                 #
    # ------------------------------------------------------------------ #

    def get_quota_count(self, month: str) -> int:
        """Get the quota usage count for a specific month (format: YYYY-MM)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT count FROM quota_usage WHERE month = ?",
                (month,),
            ).fetchone()
        return row["count"] if row else 0

    def set_quota_count(self, month: str, count: int) -> None:
        """Set the quota usage count for a specific month."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO quota_usage (month, count) VALUES (?, ?)
                ON CONFLICT(month) DO UPDATE SET count = excluded.count
                """,
                (month, count),
            )

    # ------------------------------------------------------------------ #
    # Helpers                                                              #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _location_from_row(row: sqlite3.Row) -> Location:
        return Location(
            id=row["id"],
            name=row["name"],
            address=row["address"],
            lat=row["lat"],
            lng=row["lng"],
            type=LocationType(row["type"]),
        )
