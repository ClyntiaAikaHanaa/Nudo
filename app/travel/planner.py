"""PlannerService: deterministic back-planning from schedule to wake/leave time.

All time arithmetic is done here, not by an LLM.
Formula (from PRD section 8):

    arrival_target = event_start - arrival_buffer
    leave_time     = arrival_target - travel_duration - travel_buffer
    wake_time      = leave_time - prep_time

Units: minutes after midnight (integer) — same convention as ScheduleEntry.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.models.location import LocationType
from app.repositories.location_repository import LocationRepository
from app.travel.provider import (
    MockProvider,
    TravelEstimate,
    TravelProvider,
    coordinate_fallback_estimate,
    travel_cache_key,
)

JAKARTA = ZoneInfo("Asia/Jakarta")
logger = logging.getLogger(__name__)

WEEKDAY_NAMES = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")

# PRD default buffers (minutes).
DEFAULT_PREP_MINUTES = 60
DEFAULT_TRAVEL_BUFFER = 15
DEFAULT_ARRIVAL_BUFFER = 10


@dataclass(slots=True)
class DayPlan:
    """Back-planning result for a single weekday."""

    day: str
    first_event_title: str
    event_start_minutes: int       # minutes after midnight
    leave_minutes: int             # minutes after midnight
    wake_minutes: int              # minutes after midnight
    travel_minutes: int
    mode: str
    provider: str = "mock"
    feasible: bool = True
    warning: str = ""


@dataclass(slots=True)
class PlannerConfig:
    """User-configurable planning parameters."""

    prep_minutes: int = DEFAULT_PREP_MINUTES
    travel_buffer: int = DEFAULT_TRAVEL_BUFFER
    arrival_buffer: int = DEFAULT_ARRIVAL_BUFFER
    transport_mode: str = "motor"


def _next_weekday(day_name: str) -> datetime:
    """Return today if it matches, otherwise the next named weekday (WIB)."""
    day_map = {name: index for index, name in enumerate(WEEKDAY_NAMES)}
    now = datetime.now(JAKARTA)
    target = day_map.get(day_name, 0)
    delta = (target - now.weekday()) % 7
    return now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=delta)


def _first_daily_entries(schedule: tuple) -> list:
    """Choose the earliest event per day without relying on import order."""
    first_by_day = {}
    for entry in schedule:
        current = first_by_day.get(entry.day)
        if current is None or entry.start < current.start:
            first_by_day[entry.day] = entry
    return list(first_by_day.values())


class PlannerService:
    """Compute back-plans for each scheduled event.

    Network calls (travel estimation) happen only when the cache misses;
    callers should run this service in a background thread.
    """

    def __init__(
        self,
        provider: TravelProvider,
        location_repo: LocationRepository,
    ) -> None:
        self._provider = provider
        self._location_repo = location_repo

    # ------------------------------------------------------------------ #
    # Public API                                                           #
    # ------------------------------------------------------------------ #

    def compute_weekly(
        self,
        schedule: tuple,          # tuple[ScheduleEntry, ...]
        config: PlannerConfig,
        force_refresh: bool = False,
        live_today: bool = False,
    ) -> list[DayPlan]:
        """Return a DayPlan for the first event on each scheduled day.

        live_today asks for the traffic or transit right now instead of the
        prediction for the event's departure slot; only the current day uses it.
        """
        home = self._location_repo.get_by_type(LocationType.HOME)
        campus = self._location_repo.get_by_type(LocationType.CAMPUS)
        today = WEEKDAY_NAMES[datetime.now(JAKARTA).weekday()] if live_today else ""

        plans: list[DayPlan] = []
        for entry in _first_daily_entries(schedule):
            travel_min, provider_name = self._get_travel_minutes(
                home, campus, config.transport_mode, entry.day, entry.start,
                force_refresh=force_refresh,
                depart_override=datetime.now(JAKARTA) if entry.day == today else None,
            )
            plan = self._compute_plan(
                entry=entry,
                travel_min=travel_min,
                config=config,
                provider_name=provider_name,
            )
            plans.append(plan)
        return plans

    def compute_cached_weekly(
        self,
        schedule: tuple,
        config: PlannerConfig,
    ) -> list[DayPlan]:
        """Rebuild every daily plan from persisted estimates without network calls."""
        plans: list[DayPlan] = []
        for entry in _first_daily_entries(schedule):
            cached = self.get_cached_travel_minutes(
                config.transport_mode, entry.day, entry.start
            )
            if cached is None:
                mock_result = MockProvider().estimate(
                    (), (), config.transport_mode, datetime.now(JAKARTA)  # type: ignore[arg-type]
                )
                cached = mock_result.duration_minutes, "mock"
            travel_min, provider_name = cached
            plans.append(
                self._compute_plan(entry, travel_min, config, provider_name)
            )
        return plans

    def compute_today(
        self,
        schedule: tuple,
        config: PlannerConfig,
    ) -> DayPlan | None:
        """Return the DayPlan for today, or None if no events today."""
        today = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")[
            datetime.now(JAKARTA).weekday()
        ]
        today_entries = [e for e in schedule if e.day == today]
        if not today_entries:
            return None
        first_entry = min(today_entries, key=lambda e: e.start)

        home = self._location_repo.get_by_type(LocationType.HOME)
        campus = self._location_repo.get_by_type(LocationType.CAMPUS)

        travel_min, provider_name = self._get_travel_minutes(
            home, campus, config.transport_mode, first_entry.day, first_entry.start
        )
        return self._compute_plan(first_entry, travel_min, config, provider_name)

    # ------------------------------------------------------------------ #
    # Internal helpers                                                     #
    # ------------------------------------------------------------------ #

    def _get_travel_minutes(
        self,
        home,
        campus,
        mode: str,
        day: str,
        event_start_minutes: int,
        force_refresh: bool = False,
        depart_override: datetime | None = None,
    ) -> tuple[int, str]:
        """Return (travel_minutes, provider_name).

        Falls back to MockProvider when:
        - Home or campus lacks coordinates.
        - The provider call fails.

        force_refresh is what the "Perbarui estimasi" button uses: the same route
        inside the cache window would otherwise answer with the number the user
        already sees, which reads as a dead button.
        """
        if home and home.has_coords and campus and campus.has_coords:
            # Build a plausible departure datetime for this day's event.
            if depart_override is None:
                next_day = _next_weekday(day)
                hours, mins = divmod(event_start_minutes, 60)
                depart = next_day.replace(hour=max(0, hours - 2), minute=mins % 60)
            else:
                depart = depart_override

            cache_key = travel_cache_key(home.coords, campus.coords, mode, depart)
            cached = None if force_refresh else self._location_repo.get_cached_estimate(cache_key)
            if cached:
                return cached["duration_minutes"], cached.get("provider", "cache")

            try:
                result: TravelEstimate = self._provider.estimate(
                    home.coords, campus.coords, mode, depart
                )
                data = {"duration_minutes": result.duration_minutes, "provider": result.provider}
                self._location_repo.set_cached_estimate(cache_key, data)
                return result.duration_minutes, result.provider
            except Exception as exc:
                # Keep the plan useful without disguising a provider outage as
                # the fixed demo duration from MockProvider.
                logger.debug(
                    "Travel provider unavailable for mode %s; coordinate fallback succeeded: %s",
                    mode,
                    exc,
                )
                try:
                    result = coordinate_fallback_estimate(home.coords, campus.coords, mode)
                except Exception:
                    logger.exception(
                        "Travel provider and coordinate fallback failed for mode %s",
                        mode,
                    )
                    raise
                data = {"duration_minutes": result.duration_minutes, "provider": result.provider}
                self._location_repo.set_cached_estimate(cache_key, data)
                return result.duration_minutes, result.provider

        # Fallback: use MockProvider values.
        mock_result = MockProvider().estimate((), (), mode, datetime.now(JAKARTA))  # type: ignore[arg-type]
        return mock_result.duration_minutes, "mock"

    def get_cached_travel_minutes(
        self,
        mode: str,
        day: str,
        event_start_minutes: int,
    ) -> tuple[int, str] | None:
        """Restore the newest estimate for this route, mode, and requested day."""
        home = self._location_repo.get_by_type(LocationType.HOME)
        campus = self._location_repo.get_by_type(LocationType.CAMPUS)
        if not (home and home.has_coords and campus and campus.has_coords):
            return None

        next_day = _next_weekday(day)
        cached = self._location_repo.get_latest_route_estimate(
            home.coords, campus.coords, mode, departure_date=next_day
        )
        if cached is None:
            cached = self._location_repo.get_latest_route_estimate(
                home.coords, campus.coords, mode
            )
        if not cached or "duration_minutes" not in cached:
            return None
        return int(cached["duration_minutes"]), cached.get("provider", "cache")

    @staticmethod
    def _compute_plan(
        entry,
        travel_min: int,
        config: PlannerConfig,
        provider_name: str,
    ) -> DayPlan:
        """Apply back-planning formula and return a DayPlan."""
        leave = entry.start - config.arrival_buffer - travel_min - config.travel_buffer
        wake = leave - config.prep_minutes

        # Check feasibility: warn if the gap before next event is too tight.
        feasible = True
        warning = ""
        if wake < 0:
            # Wake time crosses midnight.
            feasible = True  # technically valid, just very early
            warning = "Waktu bangun melewati tengah malam."
        if leave < 0:
            feasible = False
            warning = "Waktu berangkat tidak layak (terlalu dini)."

        return DayPlan(
            day=entry.day,
            first_event_title=entry.title,
            event_start_minutes=entry.start,
            leave_minutes=leave % (24 * 60),
            wake_minutes=wake % (24 * 60),
            travel_minutes=travel_min,
            mode=config.transport_mode,
            provider=provider_name,
            feasible=feasible,
            warning=warning,
        )
