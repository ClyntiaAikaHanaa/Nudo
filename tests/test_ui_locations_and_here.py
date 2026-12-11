"""UI integration tests for HERE API settings and Location management."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from zoneinfo import ZoneInfo

from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QLineEdit, QDialog

from app.config import HERE_KEY
from app.models.location import Location, LocationType, MAX_CUSTOM_LOCATIONS
from app.repositories.location_repository import LocationRepository
from app.travel.planner import DayPlan, WEEKDAY_NAMES
from app.travel.provider import TravelEstimate, depart_bucket, travel_cache_key
from app.ui.main_window import (
    TRAVEL_MINUTES,
    LocationDialog,
    ScheduleEntry,
    build_application,
)


def test_settings_page_renders_here_and_locations(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "test_ui.sqlite3"
    application, window = build_application(db_path)
    window.show()
    window._select_page(5)  # Pengaturan page
    app.processEvents()

    assert hasattr(window, "here_key_input")
    assert hasattr(window, "location_list_layout")
    assert hasattr(window, "add_custom_loc_button")

    # Initial locations: Rumah and Kampus
    locations = window.location_repo.list_locations()
    assert len(locations) == 2
    types = [loc.type for loc in locations]
    assert LocationType.HOME in types
    assert LocationType.CAMPUS in types

    # Slots remaining check
    assert "Slot kustom: 0/5" in window.custom_loc_remaining.text()


def test_clear_travel_estimate_cache_button(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "test_clear_travel_cache.sqlite3"
    repository = LocationRepository(db_path)
    depart = datetime.now(ZoneInfo("Asia/Jakarta"))
    repository.set_cached_estimate(
        travel_cache_key((-6.2, 106.8), (-6.1, 106.9), "motor", depart),
        {"duration_minutes": 19, "provider": "here"},
    )
    repository.set_cached_geocode("Jl. Cengkeh II", -6.3668, 106.8329)
    application, window = build_application(db_path)
    window._select_page(5)  # Pengaturan page
    app.processEvents()

    window.clear_travel_cache_button.click()
    app.processEvents()

    assert repository.get_all_cached_estimates() == {}
    assert repository.get_cached_geocode("Jl. Cengkeh II") == (-6.3668, 106.8329)
    assert len(repository.list_locations()) == 2
    assert window.settings_note.text() == "Cache estimasi perjalanan dihapus (1 entri)."


def test_save_here_key_updates_status(tmp_path: Path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    # Saving a key also writes it into os.environ; this keeps the mock value inside the test.
    monkeypatch.setenv(HERE_KEY, "")
    db_path = tmp_path / "test_ui.sqlite3"
    application, window = build_application(db_path)
    window.show()
    window._select_page(5)  # Pengaturan page
    app.processEvents()

    window.here_key_input.setText("mock-valid-key-here-12345")
    window._save_here_key()
    app.processEvents()

    assert window.here_key_masked.text() == "••••••••2345"
    assert "HERE API key tersimpan" in window.here_status.text()
    assert window._here_provider is not None


def test_location_dialog_validation(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    dialog = LocationDialog()

    # Empty submit should show error
    dialog._validate_and_accept()
    assert "Nama lokasi wajib diisi" in dialog.error_label.text()

    dialog.name_input.setText("Kantor Baru")
    dialog._validate_and_accept()
    assert "Alamat wajib diisi" in dialog.error_label.text()

    dialog.address_input.setText("Jl. Thamrin No. 5")
    dialog._set_coord_status(-6.19, 106.82, "Jakarta Pusat")
    dialog._validate_and_accept()
    assert dialog.result() == QDialog.DialogCode.Accepted

    loc = dialog.values()
    assert loc.name == "Kantor Baru"
    assert loc.address == "Jl. Thamrin No. 5"
    assert loc.lat == -6.19
    assert loc.lng == 106.82
    assert loc.type == LocationType.CUSTOM


def test_custom_location_limit_and_persistence(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "test_ui.sqlite3"
    application, window = build_application(db_path)
    window.show()
    window._select_page(5)  # Pengaturan page
    app.processEvents()

    # Add 5 custom locations
    for i in range(MAX_CUSTOM_LOCATIONS):
        window.location_repo.save_location(
            Location(
                name=f"Spot {i+1}",
                address=f"Alamat {i+1}",
                lat=-6.2 + i * 0.01,
                lng=106.8 + i * 0.01,
                type=LocationType.CUSTOM,
            )
        )
    window._refresh_location_list()
    app.processEvents()

    assert window.location_repo.count_custom() == 5
    assert "Slot kustom: 5/5 (tersisa 0)" in window.custom_loc_remaining.text()
    assert not window.add_custom_loc_button.isEnabled()


def test_mode_switch_loads_the_last_cached_duration(tmp_path: Path, monkeypatch):
    """A restart plus a mode change must show the stored durations without a live call."""
    app = QApplication.instance() or QApplication([])
    home, campus = (-6.9000000, 107.7000000), (-6.2000000, 106.8000000)
    db_path = tmp_path / "test_mode_cache.sqlite3"
    repository = LocationRepository(db_path)
    for loc_type, coords in ((LocationType.HOME, home), (LocationType.CAMPUS, campus)):
        location = repository.get_by_type(loc_type)
        location.lat, location.lng = coords
        repository.save_location(location)
    depart = datetime.now(ZoneInfo("Asia/Jakarta")) + timedelta(days=1)
    for mode, minutes in (("motor", 32), ("mobil", 28)):
        repository.set_cached_estimate(
            travel_cache_key(home, campus, mode, depart),
            {"duration_minutes": minutes, "provider": "here"},
        )

    monkeypatch.setenv(
        "SMARTPLANER_LAST_TRAVEL_REFRESH",
        datetime.now(ZoneInfo("Asia/Jakarta")).isoformat(),
    )
    # The settings widgets write these straight into os.environ; seeding them here
    # lets monkeypatch put them back so later tests never inherit this window's mode.
    monkeypatch.setenv("SMARTPLANER_TRAVEL_MODE", "Motor")
    monkeypatch.setenv("SMARTPLANER_PREP_MINUTES", "60")
    monkeypatch.setenv("SMARTPLANER_TRAVEL_BUFFER", "15")
    monkeypatch.setenv("SMARTPLANER_ARRIVAL_BUFFER", "10")
    application, window = build_application(db_path)
    window.show()
    app.processEvents()

    def no_live_call(*args, **kwargs):
        raise AssertionError("switching mode must not ask the travel provider")

    monkeypatch.setattr(window.planner_service._provider, "estimate", no_live_call)

    assert window._estimated_travel_by_mode == {"Motor": 32, "Mobil": 28}

    window._set_transport_mode("Mobil")
    app.processEvents()
    assert window._resolve_travel_minutes_for("Mobil")[0] == 28
    cards = {
        label.text()
        for label in window.findChildren(QLabel)
        if label.objectName() == "travelModeExample"
    }
    assert "perkiraan 28 mnt" in cards

    window._set_transport_mode("Jalan kaki")
    app.processEvents()
    assert window._resolve_travel_minutes_for("Jalan kaki")[0] == TRAVEL_MINUTES["Jalan kaki"]
    window.close()


def test_a_late_refresh_result_stays_with_the_mode_it_was_fetched_for(
    tmp_path: Path, monkeypatch
):
    """The worker answers for the mode it was asked about, not the one now selected."""
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("SMARTPLANER_TRAVEL_MODE", "Mobil")
    application, window = build_application(tmp_path / "test_late_plan.sqlite3")
    window.show()
    app.processEvents()

    window._estimated_travel_by_mode = {"Mobil": 28}
    window._plan_worker_mode = "Motor"
    window._plan_finished(
        [
            DayPlan(
                day="Senin",
                first_event_title="Basis Data",
                event_start_minutes=480,
                leave_minutes=340,
                wake_minutes=280,
                travel_minutes=45,
                mode="motor",
                provider="mock",
            )
        ]
    )
    app.processEvents()

    assert window._estimated_travel_by_mode["Motor"] == 45
    assert window._estimated_travel_by_mode["Mobil"] == 28
    assert window._resolve_travel_minutes_for("Mobil")[0] == 28
    window.close()


def test_refresh_button_asks_the_provider_on_every_click(tmp_path: Path, monkeypatch):
    """The button is the one place where the cache must not answer."""
    app = QApplication.instance() or QApplication([])
    home, campus = (-6.9000000, 107.7000000), (-6.2000000, 106.8000000)
    db_path = tmp_path / "test_refresh_button.sqlite3"
    repository = LocationRepository(db_path)
    for loc_type, coords in ((LocationType.HOME, home), (LocationType.CAMPUS, campus)):
        location = repository.get_by_type(loc_type)
        location.lat, location.lng = coords
        repository.save_location(location)
    monkeypatch.setenv(
        "SMARTPLANER_LAST_TRAVEL_REFRESH",
        datetime.now(ZoneInfo("Asia/Jakarta")).isoformat(),
    )

    application, window = build_application(db_path)
    window.show()
    app.processEvents()

    calls: list[str] = []

    class Spy:
        def estimate(self, origin, dest, mode, depart):
            calls.append(mode)
            return TravelEstimate(duration_sec=20 * 60, distance_m=None, provider="here")

    window.planner_service._provider = Spy()

    def click() -> int:
        before = len(calls)
        window._manual_refresh()
        deadline = datetime.now() + timedelta(seconds=20)
        while window.plan_worker is not None and window.plan_worker.isRunning():
            app.processEvents()
            if datetime.now() > deadline:
                raise AssertionError("the refresh worker never came back")
        app.processEvents()
        return len(calls) - before

    assert click() > 0
    assert click() > 0, "a second click must re-ask the provider, not the cache"
    status = window.refresh_text_label.text()
    assert status.startswith("✓") and "→" in status and status.endswith("mnt")
    assert window.refresh_travel_button.isEnabled()
    window.close()


def test_schedule_change_during_fetch_discards_old_result_and_refetches(
    tmp_path: Path, monkeypatch
):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "schedule-race.sqlite3"
    repository = LocationRepository(db_path)
    for loc_type, coords in (
        (LocationType.HOME, (-6.9, 107.7)),
        (LocationType.CAMPUS, (-6.2, 106.8)),
    ):
        location = repository.get_by_type(loc_type)
        location.lat, location.lng = coords
        repository.save_location(location)
    monkeypatch.setenv(
        "SMARTPLANER_LAST_TRAVEL_REFRESH",
        datetime.now(ZoneInfo("Asia/Jakarta")).isoformat(),
    )
    _, window = build_application(db_path)
    today = WEEKDAY_NAMES[datetime.now(ZoneInfo("Asia/Jakarta")).weekday()]
    window.schedule = [ScheduleEntry(today, "Jadwal lama", 480, 540, "Ruang A")]

    class BlockingProvider:
        def __init__(self):
            self.started = Event()
            self.release = Event()
            self.departures = []

        def estimate(self, origin, dest, mode, depart):
            self.departures.append(depart)
            if len(self.departures) == 1:
                self.started.set()
                if not self.release.wait(5):
                    raise RuntimeError("test provider was not released")
                minutes = 20
            else:
                minutes = 40
            return TravelEstimate(
                duration_sec=minutes * 60, distance_m=None, provider="here"
            )

    provider = BlockingProvider()
    window.planner_service._provider = provider
    try:
        window._refresh_plan()
        deadline = datetime.now() + timedelta(seconds=5)
        while not provider.started.is_set() and datetime.now() < deadline:
            app.processEvents()
            provider.started.wait(0.01)
        assert provider.started.is_set()

        window.schedule = [ScheduleEntry(today, "Jadwal baru", 570, 630, "Ruang B")]
        window._on_schedule_changed()
        assert window._pending_plan_refresh is not None
        provider.release.set()

        deadline = datetime.now() + timedelta(seconds=10)
        while datetime.now() < deadline:
            app.processEvents()
            if (
                len(provider.departures) >= 2
                and window._pending_plan_refresh is None
                and window.plan_worker is not None
                and not window.plan_worker.isRunning()
                and window._current_plans
                and window._current_plans[0].travel_minutes == 40
            ):
                break
        assert len(provider.departures) == 2
        assert window._current_plans[0].first_event_title == "Jadwal baru"
        assert window._current_plans[0].travel_minutes == 40
        assert window._display_entry().title == "Jadwal baru"
    finally:
        provider.release.set()
        window.close()


def test_live_refresh_survives_mode_switches_and_relaunch(tmp_path: Path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    now = datetime.now(ZoneInfo("Asia/Jakarta"))
    today = WEEKDAY_NAMES[now.weekday()]
    event_start = 570
    event_depart = now.replace(hour=7, minute=30, second=0, microsecond=0)
    if depart_bucket(event_depart) == depart_bucket(now):
        event_start = 600
        event_depart = now.replace(hour=8, minute=0, second=0, microsecond=0)

    home, campus = (-6.9, 107.7), (-6.2, 106.8)
    db_path = tmp_path / "latest-live-cache.sqlite3"
    repository = LocationRepository(db_path)
    for loc_type, coords in ((LocationType.HOME, home), (LocationType.CAMPUS, campus)):
        location = repository.get_by_type(loc_type)
        location.lat, location.lng = coords
        repository.save_location(location)
    for mode in ("motor", "mobil"):
        repository.set_cached_estimate(
            travel_cache_key(home, campus, mode, event_depart),
            {"duration_minutes": 23, "provider": "here"},
        )

    monkeypatch.setenv("SMARTPLANER_TRAVEL_MODE", "Motor")
    monkeypatch.setenv("SMARTPLANER_PREP_MINUTES", "60")
    monkeypatch.setenv("SMARTPLANER_TRAVEL_BUFFER", "15")
    monkeypatch.setenv("SMARTPLANER_ARRIVAL_BUFFER", "10")
    monkeypatch.setenv("SMARTPLANER_LAST_TRAVEL_REFRESH", now.isoformat())
    monkeypatch.setenv("SMARTPLANER_MOODLE_ICAL_URL", "")
    _, window = build_application(db_path)
    window.schedule = [ScheduleEntry(today, "Metode Numerik", event_start, 720, "FTTI2")]
    window._save_schedule()
    window._load_cached_plan()
    assert window._resolve_travel_minutes_for("Motor")[0] == 23

    class Provider:
        def estimate(self, origin, dest, mode, depart):
            minutes = 21 if mode == "motor" else 23
            return TravelEstimate(
                duration_sec=minutes * 60, distance_m=None, provider="here"
            )

    window.planner_service._provider = Provider()
    try:
        window._manual_refresh()
        deadline = datetime.now() + timedelta(seconds=20)
        while window.plan_worker is not None and window.plan_worker.isRunning():
            app.processEvents()
            if datetime.now() > deadline:
                raise AssertionError("the refresh worker never came back")
        app.processEvents()
        assert window._resolve_travel_minutes_for("Motor")[0] == 21

        window._set_transport_mode("Mobil")
        assert window._resolve_travel_minutes_for("Mobil")[0] == 23
        window._set_transport_mode("Motor")
        assert window._resolve_travel_minutes_for("Motor")[0] == 21
        assert window._current_plans[0].travel_minutes == 21
    finally:
        window.close()

    _, relaunched_window = build_application(db_path)
    try:
        assert relaunched_window.transport_mode == "Motor"
        assert relaunched_window._resolve_travel_minutes_for("Motor")[0] == 21
        assert relaunched_window._current_plans[0].travel_minutes == 21
    finally:
        relaunched_window.close()
