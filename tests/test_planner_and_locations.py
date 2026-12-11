"""Unit tests for LocationRepository and PlannerService."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.models.location import Location, LocationType, MAX_CUSTOM_LOCATIONS
from app.repositories.location_repository import LocationRepository
from app.travel.planner import (
    DayPlan,
    PlannerConfig,
    PlannerService,
    WEEKDAY_NAMES,
    _next_weekday,
)
from app.travel.provider import (
    MockProvider,
    TravelEstimate,
    TravelProvider,
    depart_bucket,
    travel_cache_key,
)
from app.ui.main_window import (
    ScheduleEntry,
    canonical_travel_key,
    planner_mode_key,
)

JAKARTA = ZoneInfo("Asia/Jakarta")


# ------------------------------------------------------------------ #
# LocationRepository tests                                            #
# ------------------------------------------------------------------ #


def test_location_repo_initializes_fixed_slots(tmp_path: Path):
    db_path = tmp_path / "locations.sqlite3"
    repo = LocationRepository(db_path)

    locations = repo.list_locations()
    types = [loc.type for loc in locations]
    assert LocationType.HOME in types
    assert LocationType.CAMPUS in types

    home = repo.get_by_type(LocationType.HOME)
    assert home is not None
    assert home.name == "Rumah"
    assert home.is_fixed is True


def test_location_repo_save_and_update(tmp_path: Path):
    db_path = tmp_path / "locations.sqlite3"
    repo = LocationRepository(db_path)

    home = repo.get_by_type(LocationType.HOME)
    assert home is not None
    home.address = "Jl. Rasuna Said No. 10"
    home.lat = -6.215
    home.lng = 106.83
    repo.save_location(home)

    updated_home = repo.get_by_type(LocationType.HOME)
    assert updated_home is not None
    assert updated_home.address == "Jl. Rasuna Said No. 10"
    assert updated_home.has_coords is True
    assert updated_home.coords == (-6.215, 106.83)


def test_location_repo_custom_locations_limit_and_deletion(tmp_path: Path):
    db_path = tmp_path / "locations.sqlite3"
    repo = LocationRepository(db_path)

    assert repo.count_custom() == 0

    custom1 = Location(name="Kantor", address="Sudirman", type=LocationType.CUSTOM, lat=-6.2, lng=106.8)
    saved = repo.save_location(custom1)
    assert saved.id is not None
    assert repo.count_custom() == 1

    # Fixed locations cannot be deleted via delete_location
    home = repo.get_by_type(LocationType.HOME)
    assert home is not None and home.id is not None
    repo.delete_location(home.id)
    assert repo.get_by_type(LocationType.HOME) is not None

    # Custom location CAN be deleted
    repo.delete_location(saved.id)
    assert repo.count_custom() == 0


def test_location_repo_caching(tmp_path: Path):
    db_path = tmp_path / "locations.sqlite3"
    repo = LocationRepository(db_path)

    # Geocode cache
    repo.set_cached_geocode("Jl. Thamrin", -6.19, 106.82)
    cached_geo = repo.get_cached_geocode("Jl. Thamrin")
    assert cached_geo == (-6.19, 106.82)

    # Travel estimate cache
    repo.set_cached_estimate("route_key_1", {"duration_minutes": 35, "provider": "here"})
    cached_est = repo.get_cached_estimate("route_key_1")
    assert cached_est is not None
    assert cached_est["duration_minutes"] == 35


def test_location_repo_restores_latest_estimate_for_exact_route(tmp_path: Path):
    repo = LocationRepository(tmp_path / "route-cache.sqlite3")
    repo.set_cached_estimate(
        "route:-6.20000,106.80000:-6.10000,106.90000:motor:20260101T0600",
        {"duration_minutes": 21, "provider": "here"},
    )

    cached = repo.get_latest_route_estimate(
        (-6.2, 106.8), (-6.1, 106.9), "motor"
    )
    assert cached == {"duration_minutes": 21, "provider": "here"}
    assert repo.get_latest_route_estimate(
        (-6.3, 106.8), (-6.1, 106.9), "motor"
    ) is None


# ------------------------------------------------------------------ #
# PlannerService tests                                                #
# ------------------------------------------------------------------ #


class DummyTravelProvider(TravelProvider):
    name = "dummy"

    def geocode(self, address: str):
        from app.travel.provider import GeocodeResult
        return GeocodeResult(lat=-6.2, lng=106.8, label=address)

    def estimate(self, origin, dest, mode, depart):
        return TravelEstimate(duration_sec=30 * 60, distance_m=10000, provider=self.name)


class FailingTravelProvider(DummyTravelProvider):
    name = "failing"

    def estimate(self, origin, dest, mode, depart):
        raise RuntimeError("routing unavailable")


class CountingTravelProvider(DummyTravelProvider):
    """Answers like the dummy one, but keeps a tally of the live calls."""

    name = "counting"

    def __init__(self) -> None:
        self.calls = 0

    def estimate(self, origin, dest, mode, depart):
        self.calls += 1
        return super().estimate(origin, dest, mode, depart)


class RecordingTravelProvider(CountingTravelProvider):
    """Also remembers which departure time each call was asked about."""

    name = "recording"

    def __init__(self) -> None:
        super().__init__()
        self.departures: list[datetime] = []

    def estimate(self, origin, dest, mode, depart):
        self.departures.append(depart)
        return super().estimate(origin, dest, mode, depart)


def test_planner_service_back_planning_formula(tmp_path: Path):
    """Verify:
    arrival = event_start - arrival_buffer (480 - 10 = 470)
    leave   = arrival - travel - travel_buffer (470 - 45 - 15 = 410 / 06:50)
    wake    = leave - prep (410 - 60 = 350 / 05:50)
    """
    db_path = tmp_path / "planner.sqlite3"
    repo = LocationRepository(db_path)
    service = PlannerService(MockProvider(), repo)

    schedule = (
        ScheduleEntry("Senin", "Basis Data", 480, 580, "Lab 1"),
    )
    config = PlannerConfig(
        prep_minutes=60,
        travel_buffer=15,
        arrival_buffer=10,
        transport_mode="motor",
    )

    plans = service.compute_weekly(schedule, config)
    assert len(plans) == 1
    plan = plans[0]
    assert plan.day == "Senin"
    assert plan.travel_minutes == 45  # MockProvider default for motor
    assert plan.leave_minutes == 410  # 06:50
    assert plan.wake_minutes == 350   # 05:50
    assert plan.feasible is True


def test_planner_service_with_real_coords(tmp_path: Path):
    db_path = tmp_path / "planner.sqlite3"
    repo = LocationRepository(db_path)

    # Set coords for home and campus
    home = repo.get_by_type(LocationType.HOME)
    assert home is not None
    home.lat, home.lng = -6.2, 106.8
    repo.save_location(home)

    campus = repo.get_by_type(LocationType.CAMPUS)
    assert campus is not None
    campus.lat, campus.lng = -6.1, 106.9
    repo.save_location(campus)

    service = PlannerService(DummyTravelProvider(), repo)
    schedule = (
        ScheduleEntry("Senin", "Basis Data", 480, 580, "Lab 1"),
    )
    config = PlannerConfig(
        prep_minutes=60,
        travel_buffer=15,
        arrival_buffer=10,
        transport_mode="motor",
    )

    plans = service.compute_weekly(schedule, config)
    assert len(plans) == 1
    plan = plans[0]
    assert plan.travel_minutes == 30  # from DummyTravelProvider
    assert plan.provider == "dummy"
    # leave = 480 - 10 - 30 - 15 = 425 (07:05)
    # wake = 425 - 60 = 365 (06:05)
    assert plan.leave_minutes == 425
    assert plan.wake_minutes == 365


def test_manual_refresh_ignores_a_still_fresh_cache(tmp_path: Path):
    """A second click has to ask the provider, not re-serve the number on screen."""
    db_path = tmp_path / "force_refresh.sqlite3"
    repo = LocationRepository(db_path)
    home = repo.get_by_type(LocationType.HOME)
    home.lat, home.lng = -6.2, 106.8
    repo.save_location(home)
    campus = repo.get_by_type(LocationType.CAMPUS)
    campus.lat, campus.lng = -6.1, 106.9
    repo.save_location(campus)

    provider = CountingTravelProvider()
    service = PlannerService(provider, repo)
    schedule = (ScheduleEntry("Senin", "Basis Data", 480, 580, "Lab 1"),)
    config = PlannerConfig(
        prep_minutes=60,
        travel_buffer=15,
        arrival_buffer=10,
        transport_mode="motor",
    )

    service.compute_weekly(schedule, config)
    assert provider.calls == 1
    service.compute_weekly(schedule, config)
    assert provider.calls == 1, "the scheduled refresh should keep using the cache"
    service.compute_weekly(schedule, config, force_refresh=True)
    assert provider.calls == 2


def test_live_refresh_asks_for_traffic_now_on_today_only(tmp_path: Path):
    """"Perbarui estimasi" should read the road now, not re-read one frozen slot."""
    db_path = tmp_path / "live_today.sqlite3"
    repo = LocationRepository(db_path)
    home = repo.get_by_type(LocationType.HOME)
    home.lat, home.lng = -6.2, 106.8
    repo.save_location(home)
    campus = repo.get_by_type(LocationType.CAMPUS)
    campus.lat, campus.lng = -6.1, 106.9
    repo.save_location(campus)

    now = datetime.now(JAKARTA)
    today = WEEKDAY_NAMES[now.weekday()]
    tomorrow = WEEKDAY_NAMES[(now.weekday() + 1) % 7]
    provider = RecordingTravelProvider()
    service = PlannerService(provider, repo)
    schedule = (
        ScheduleEntry(today, "Basis Data", 480, 580, "Lab 1"),
        ScheduleEntry(tomorrow, "Algoritma", 600, 700, "Lab 2"),
    )
    config = PlannerConfig(
        prep_minutes=60,
        travel_buffer=15,
        arrival_buffer=10,
        transport_mode="motor",
    )

    service.compute_weekly(schedule, config, force_refresh=True, live_today=True)
    live = provider.departures
    assert len(live) == 2
    assert any(depart_bucket(call) == depart_bucket(now) for call in live)
    # The day that has not started yet keeps its event-derived 10:00 - 2h slot.
    assert any(call.strftime("%H:%M") == "08:00" for call in live)

    provider.departures.clear()
    service.compute_weekly(schedule, config, force_refresh=True)
    assert {call.strftime("%H:%M") for call in provider.departures} == {"06:00", "08:00"}


def test_live_refresh_uses_current_time_for_transit_today(tmp_path: Path):
    repo = LocationRepository(tmp_path / "live-transit.sqlite3")
    home = repo.get_by_type(LocationType.HOME)
    home.lat, home.lng = -6.2, 106.8
    repo.save_location(home)
    campus = repo.get_by_type(LocationType.CAMPUS)
    campus.lat, campus.lng = -6.1, 106.9
    repo.save_location(campus)

    now = datetime.now(JAKARTA)
    today = WEEKDAY_NAMES[now.weekday()]
    tomorrow = WEEKDAY_NAMES[(now.weekday() + 1) % 7]
    provider = RecordingTravelProvider()
    service = PlannerService(provider, repo)
    schedule = (
        ScheduleEntry(today, "Basis Data", 480, 580, "Lab 1"),
        ScheduleEntry(tomorrow, "Algoritma", 600, 700, "Lab 2"),
    )

    service.compute_weekly(
        schedule,
        PlannerConfig(transport_mode="transportasi umum"),
        force_refresh=True,
        live_today=True,
    )

    assert depart_bucket(provider.departures[0]) == depart_bucket(now)
    next_day = _next_weekday(tomorrow)
    hours, minutes = divmod(schedule[1].start, 60)
    assert provider.departures[1] == next_day.replace(
        hour=max(0, hours - 2), minute=minutes
    )


def test_planner_uses_coordinate_fallback_when_provider_fails(tmp_path: Path, caplog):
    db_path = tmp_path / "fallback.sqlite3"
    repo = LocationRepository(db_path)

    home = repo.get_by_type(LocationType.HOME)
    assert home is not None
    home.lat, home.lng = -6.2, 106.8
    repo.save_location(home)
    campus = repo.get_by_type(LocationType.CAMPUS)
    assert campus is not None
    campus.lat, campus.lng = -6.1, 106.9
    repo.save_location(campus)

    service = PlannerService(FailingTravelProvider(), repo)
    schedule = (ScheduleEntry("Senin", "Basis Data", 480, 580, "Lab 1"),)
    with caplog.at_level("DEBUG", logger="app.travel.planner"):
        plan = service.compute_weekly(
            schedule,
            PlannerConfig(transport_mode="jalan kaki"),
        )[0]

    assert plan.travel_minutes > 1
    assert plan.provider == "local-fallback"
    assert any("coordinate fallback succeeded" in record.message for record in caplog.records)
    assert not any(record.levelname in {"WARNING", "ERROR"} for record in caplog.records)

    restored = service.get_cached_travel_minutes("jalan kaki", "Senin", 480)
    assert restored is not None
    assert restored[0] == plan.travel_minutes
    assert restored[1] == "local-fallback"


def test_cached_estimates_group_by_mode_from_route_keys(tmp_path: Path):
    db_path = tmp_path / "cache.sqlite3"
    repo = LocationRepository(db_path)
    repo.set_cached_estimate(
        "route:-6.20000,106.80000:-6.10000,106.90000:motor:20261028T0600",
        {"duration_minutes": 37, "provider": "here"},
    )
    repo.set_cached_estimate(
        "route:-6.20000,106.80000:-6.10000,106.90000:jalan kaki:20261028T0600",
        {"duration_minutes": 95, "provider": "here"},
    )
    cached = repo.get_all_cached_estimates()
    assert cached["motor"]["duration_minutes"] == 37
    assert cached["jalan kaki"]["duration_minutes"] == 95


def test_canonical_travel_key_aliases():
    assert canonical_travel_key("Kaki") == "Jalan kaki"
    assert canonical_travel_key("Transit") == "Transportasi umum"
    assert canonical_travel_key("motor") == "Motor"
    assert planner_mode_key("Kaki") == "jalan kaki"
    assert planner_mode_key("Motor") == "motor"


def test_weekly_plan_uses_earliest_event_even_when_import_is_unsorted(tmp_path: Path):
    service = PlannerService(MockProvider(), LocationRepository(tmp_path / "order.sqlite3"))
    schedule = (
        ScheduleEntry("Senin", "Acara siang", 780, 840, "Ruang B"),
        ScheduleEntry("Senin", "Acara pagi", 480, 540, "Ruang A"),
    )
    config = PlannerConfig(transport_mode="motor")

    live_plan = service.compute_weekly(schedule, config)[0]
    cached_plan = service.compute_cached_weekly(schedule, config)[0]

    assert live_plan.first_event_title == "Acara pagi"
    assert live_plan.event_start_minutes == 480
    assert cached_plan.first_event_title == "Acara pagi"
    assert cached_plan.event_start_minutes == 480


def test_cached_weekly_restores_each_days_own_departure_estimate(tmp_path: Path):
    repo = LocationRepository(tmp_path / "daily-cache.sqlite3")
    home = repo.get_by_type(LocationType.HOME)
    home.lat, home.lng = -6.2, 106.8
    repo.save_location(home)
    campus = repo.get_by_type(LocationType.CAMPUS)
    campus.lat, campus.lng = -6.1, 106.9
    repo.save_location(campus)
    service = PlannerService(MockProvider(), repo)
    schedule = (
        ScheduleEntry("Senin", "Basis Data", 480, 540, "Ruang A"),
        ScheduleEntry("Selasa", "Algoritma", 600, 660, "Ruang B"),
    )
    expected = {"Senin": 31, "Selasa": 47}
    for entry in schedule:
        next_day = _next_weekday(entry.day)
        hours, minutes = divmod(entry.start, 60)
        depart = next_day.replace(hour=max(0, hours - 2), minute=minutes)
        repo.set_cached_estimate(
            travel_cache_key(home.coords, campus.coords, "motor", depart),
            {"duration_minutes": expected[entry.day], "provider": "here"},
        )

    plans = service.compute_cached_weekly(schedule, PlannerConfig(transport_mode="motor"))

    assert {plan.day: plan.travel_minutes for plan in plans} == expected
    assert all(plan.provider == "here" for plan in plans)
