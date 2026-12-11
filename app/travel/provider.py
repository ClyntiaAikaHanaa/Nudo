"""Travel provider abstractions: HereProvider and MockProvider.

HERE Routing v8  : https://router.hereapi.com/v8/routes
HERE Transit v8  : https://transit.router.hereapi.com/v8/routes
HERE Geocode v1  : https://geocode.search.hereapi.com/v1/geocode

Security note: the apiKey is appended to query params at request time only.
It is NEVER stored in error messages, logs, or exceptions.
"""

from __future__ import annotations

import logging
import math
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

# Suppress httpx logs that could expose query-string API keys.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

JAKARTA = ZoneInfo("Asia/Jakarta")
EARTH_RADIUS_M = 6_371_000

ROUTER_URL = "https://router.hereapi.com/v8/routes"
TRANSIT_URL = "https://transit.router.hereapi.com/v8/routes"
GEOCODE_URL = "https://geocode.search.hereapi.com/v1/geocode"

# Application transport mode → HERE transportMode parameter.
# "transit" is handled via the dedicated transit endpoint.
MODE_MAP: dict[str, str] = {
    "motor": "scooter",
    "mobil": "car",
    "jalan kaki": "pedestrian",
    "transportasi umum": "transit",
}

# Human-readable labels for UI display (must match keys in MODE_MAP).
MODE_LABELS: dict[str, str] = {
    "motor": "Motor",
    "mobil": "Mobil",
    "jalan kaki": "Kaki",
    "transportasi umum": "Transit",
}


class ProviderError(Exception):
    """Generic provider failure. Message must NOT contain API keys or full URLs."""


class AuthError(ProviderError):
    """API key rejected, revoked, or missing required permission."""


class QuotaExceeded(ProviderError):
    """Local monthly request budget exhausted before reaching HERE."""


# ------------------------------------------------------------------ #
# Quota guard                                                          #
# ------------------------------------------------------------------ #


class QuotaGuard:
    """Monthly transaction counter with SQLite persistence.

    Stores the count in the local SQLite database so it persists
    across application sessions.
    """

    def __init__(self, monthly_limit: int = 4_000, database_path: str | None = None) -> None:
        self.limit = monthly_limit
        self._database_path = database_path
        self._month: str = ""
        self._count: int = 0
        self._load_count()

    def _load_count(self) -> None:
        """Load the quota count from database for the current month."""
        if not self._database_path:
            return
        try:
            from app.repositories.location_repository import LocationRepository

            repo = LocationRepository(self._database_path)
            key = datetime.now(JAKARTA).strftime("%Y-%m")
            self._count = repo.get_quota_count(key)
            self._month = key
        except Exception:
            self._count = 0
            self._month = ""

    def _save_count(self) -> None:
        """Save the current quota count to database."""
        if not self._database_path:
            return
        try:
            from app.repositories.location_repository import LocationRepository

            repo = LocationRepository(self._database_path)
            repo.set_quota_count(self._month, self._count)
        except Exception:
            pass  # Silently fail if database is not writable

    def _roll(self) -> None:
        key = datetime.now(JAKARTA).strftime("%Y-%m")
        if key != self._month:
            self._month = key
            self._count = 0
            self._load_count()

    def check(self, cost: int = 1) -> None:
        self._roll()
        if self._count + cost > self.limit:
            raise QuotaExceeded(
                "Batas pemakaian HERE bulanan tercapai. Data dari cache atau mode demo."
            )

    def record(self, cost: int = 1) -> None:
        self._roll()
        self._count += cost
        self._save_count()

    @property
    def used(self) -> int:
        self._roll()
        return self._count

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)


# ------------------------------------------------------------------ #
# Result dataclasses                                                   #
# ------------------------------------------------------------------ #


@dataclass(frozen=True, slots=True)
class TravelEstimate:
    """Normalised travel time result from any provider."""

    duration_sec: int
    distance_m: int | None
    provider: str

    @property
    def duration_minutes(self) -> int:
        return max(1, math.ceil(self.duration_sec / 60))


@dataclass(frozen=True, slots=True)
class GeocodeResult:
    """Geocoding result with optional display title."""

    lat: float
    lng: float
    label: str = ""  # human-readable address returned by HERE


# ------------------------------------------------------------------ #
# Abstract interface                                                   #
# ------------------------------------------------------------------ #


class TravelProvider(ABC):
    """Abstract travel and geocoding provider."""

    name: str = "abstract"

    @property
    def configured(self) -> bool:
        return True

    @abstractmethod
    def geocode(self, address: str) -> GeocodeResult:
        """Convert a free-text address to coordinates."""

    @abstractmethod
    def estimate(
        self,
        origin: tuple[float, float],
        dest: tuple[float, float],
        mode: str,
        depart: datetime,
    ) -> TravelEstimate:
        """Estimate travel time between two coordinate pairs."""


# ------------------------------------------------------------------ #
# Departure time bucketing for cache efficiency                        #
# ------------------------------------------------------------------ #


def depart_bucket(dt: datetime, minutes: int = 15) -> datetime:
    """Round departure time down to the nearest bucket for cache keying."""
    dt = dt.astimezone(JAKARTA) if dt.tzinfo else dt.replace(tzinfo=JAKARTA)
    return dt.replace(minute=dt.minute - dt.minute % minutes, second=0, microsecond=0)


def travel_cache_key(
    origin: tuple[float, float],
    dest: tuple[float, float],
    mode: str,
    depart: datetime,
) -> str:
    """Stable cache key string for a travel estimate request."""
    bucket = depart_bucket(depart)
    return (
        f"route:{origin[0]:.5f},{origin[1]:.5f}"
        f":{dest[0]:.5f},{dest[1]:.5f}"
        f":{mode}"
        f":{bucket.strftime('%Y%m%dT%H%M')}"
    )


def coordinate_fallback_estimate(
    origin: tuple[float, float],
    dest: tuple[float, float],
    mode: str,
) -> TravelEstimate:
    """Estimate travel time from coordinates when the routing provider is unavailable.

    This is deliberately distance-based rather than a fixed per-mode value, so a
    changed home or campus cannot silently reuse an unrelated default estimate.
    """
    try:
        lat1, lon1 = map(math.radians, origin)
        lat2, lon2 = map(math.radians, dest)
    except (TypeError, ValueError):
        raise ProviderError("Koordinat rute tidak valid.") from None

    delta_lat = lat2 - lat1
    delta_lon = lon2 - lon1
    haversine = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2
    )
    straight_distance_m = 2 * EARTH_RADIUS_M * math.asin(math.sqrt(haversine))
    if straight_distance_m <= 0:
        return TravelEstimate(60, 0, "local-fallback")

    speed_kmh = {
        "motor": 30,
        "mobil": 25,
        "jalan kaki": 5,
        "transportasi umum": 22,
    }.get(mode)
    if speed_kmh is None:
        raise ProviderError(f"Moda tidak dikenal: {mode!r}")

    # Road and pedestrian paths are longer than a straight line. Transit also
    # includes a small boarding/waiting allowance.
    route_factor = 1.25 if mode != "jalan kaki" else 1.15
    route_distance_m = straight_distance_m * route_factor
    duration_sec = route_distance_m / (speed_kmh * 1000 / 3600)
    if mode == "transportasi umum":
        duration_sec += 10 * 60

    return TravelEstimate(
        duration_sec=max(60, math.ceil(duration_sec)),
        distance_m=math.ceil(route_distance_m),
        provider="local-fallback",
    )


# ------------------------------------------------------------------ #
# HERE provider                                                        #
# ------------------------------------------------------------------ #


class HereProvider(TravelProvider):
    """Synchronous HERE REST adapter. Intended to run in a background thread."""

    name = "here"

    def __init__(
        self,
        api_key: str,
        quota: QuotaGuard | None = None,
        database_path: str | None = None,
        client: httpx.Client | None = None,
        timeout: float = 10.0,
        max_retries: int = 2,
    ) -> None:
        self._key = api_key.strip().strip("\"'").replace("\r", "").replace("\n", "")
        if not self._key:
            raise AuthError("API key HERE tidak boleh kosong.")
        self._quota = quota or QuotaGuard(database_path=database_path)
        self._client = client or httpx.Client(timeout=timeout)
        self._retries = max_retries

    @property
    def configured(self) -> bool:
        return bool(self._key)

    @property
    def quota(self) -> QuotaGuard:
        return self._quota

    def _get(self, url: str, params: dict) -> dict:
        """Low-level GET with retry and quota enforcement.

        The apiKey is injected at the last moment and never stored in
        exception messages.
        """
        self._quota.check()
        safe_params = {**params, "apiKey": self._key}
        last_error: Exception | None = None
        for attempt in range(self._retries + 1):
            try:
                resp = self._client.get(url, params=safe_params)
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < self._retries:
                    time.sleep(2**attempt)
                continue
            if resp.status_code in (401, 403):
                raise AuthError("API key HERE ditolak. Periksa key dan izin API.")
            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = ProviderError(f"HERE error HTTP {resp.status_code}")
                if attempt < self._retries:
                    time.sleep(2**attempt)
                continue
            if resp.status_code >= 400:
                raise ProviderError(f"Request ditolak HERE (HTTP {resp.status_code}).")
            self._quota.record()
            return resp.json()
        raise ProviderError("Gagal menghubungi HERE.") from last_error

    # --- geocoding --------------------------------------------------- #

    def geocode(self, address: str) -> GeocodeResult:
        """Geocode an address string, biased to Indonesia."""
        data = self._get(
            GEOCODE_URL,
            {"q": address, "limit": 1, "in": "countryCode:IDN", "lang": "id"},
        )
        items = data.get("items") or []
        if not items:
            raise ProviderError(f"Alamat tidak ditemukan: {address!r}")
        item = items[0]
        pos = item["position"]
        label = item.get("address", {}).get("label", address)
        return GeocodeResult(lat=pos["lat"], lng=pos["lng"], label=label)

    # --- routing ----------------------------------------------------- #

    def estimate(
        self,
        origin: tuple[float, float],
        dest: tuple[float, float],
        mode: str,
        depart: datetime,
    ) -> TravelEstimate:
        """Estimate travel time between two coordinate pairs.

        Args:
            origin: (lat, lng) of start point.
            dest:   (lat, lng) of end point.
            mode:   One of MODE_MAP keys (e.g. "motor", "mobil").
            depart: Planned departure datetime (timezone-aware preferred).
        """
        depart_wib = depart.astimezone(JAKARTA) if depart.tzinfo else depart.replace(tzinfo=JAKARTA)
        o_str = f"{origin[0]},{origin[1]}"
        d_str = f"{dest[0]},{dest[1]}"

        if mode == "transportasi umum":
            return self._estimate_transit(o_str, d_str, depart_wib)

        here_mode = MODE_MAP.get(mode)
        if here_mode is None:
            raise ProviderError(f"Moda tidak dikenal: {mode!r}")

        data = self._get(
            ROUTER_URL,
            {
                "transportMode": here_mode,
                "origin": o_str,
                "destination": d_str,
                "departureTime": depart_wib.isoformat(),
                "return": "summary",
                # WeGo walks at ~1.5 m/s; Routing v8's 1 m/s default adds an hour to this route.
                **({"pedestrian[speed]": "1.5"} if here_mode == "pedestrian" else {}),
            },
        )
        routes = data.get("routes") or []
        if not routes:
            raise ProviderError("Rute tidak ditemukan oleh HERE.")

        sections = routes[0]["sections"]
        duration = sum(s["summary"]["duration"] for s in sections)
        distance = sum(s["summary"].get("length", 0) for s in sections)
        return TravelEstimate(
            duration_sec=int(duration),
            distance_m=int(distance) if distance else None,
            provider=self.name,
        )

    def _estimate_transit(
        self, o_str: str, d_str: str, depart: datetime
    ) -> TravelEstimate:
        data = self._get(
            TRANSIT_URL,
            {"origin": o_str, "destination": d_str, "departureTime": depart.isoformat()},
        )
        routes = data.get("routes") or []
        if not routes:
            raise ProviderError("Rute transportasi umum tidak ditemukan.")
        durations = []
        for route in routes:
            sections = route["sections"]
            start = datetime.fromisoformat(sections[0]["departure"]["time"])
            end = datetime.fromisoformat(sections[-1]["arrival"]["time"])
            durations.append(int((end - start).total_seconds()))
        return TravelEstimate(
            duration_sec=min(durations),
            distance_m=None,
            provider=self.name,
        )


# ------------------------------------------------------------------ #
# Mock provider (demo / offline / tests)                              #
# ------------------------------------------------------------------ #

# Realistic Jakarta defaults (minutes) per mode.
_MOCK_DURATION_MINUTES: dict[str, int] = {
    "motor": 45,
    "mobil": 40,
    "jalan kaki": 150,
    "transportasi umum": 70,
}


class MockProvider(TravelProvider):
    """Deterministic offline provider.  Never calls any external API."""

    name = "mock"

    def geocode(self, address: str) -> GeocodeResult:
        # Pseudo-coordinates in central Jakarta area.
        return GeocodeResult(lat=-6.2088, lng=106.8456, label=address)

    def estimate(
        self,
        origin: tuple[float, float],
        dest: tuple[float, float],
        mode: str,
        depart: datetime,
    ) -> TravelEstimate:
        minutes = _MOCK_DURATION_MINUTES.get(mode, 45)
        return TravelEstimate(
            duration_sec=minutes * 60,
            distance_m=None,
            provider=self.name,
        )
