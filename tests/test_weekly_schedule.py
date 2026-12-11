"""Unit tests for the weekly schedule page and dialogs."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QDialog
import pytest

from app.travel.planner import DayPlan
from app.ui.main_window import (
    INDONESIAN_DAYS,
    JAKARTA,
    MainWindow,
    ScheduleEntry,
    build_application,
    canonical_travel_key,
)
from app.ui.schedule_dialog import (
    CHATGPT_SCHEDULE_PROMPT,
    ScheduleEventDialog,
    ImportScheduleDialog,
    location_display,
)


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


def test_weekly_schedule_loads_and_builds_ui(qapp, tmp_path: Path):
    db_path = tmp_path / "test_weekly.sqlite3"
    application, window = build_application(db_path)
    window.show()

    # Switch to weekly page (index 1)
    window._select_page(1)
    assert hasattr(window, "weekly_rows_layout")
    assert hasattr(window, "weekly_cal_layout")

    # Initial weekly rows should be populated
    assert window.weekly_rows_layout.count() > 0

    # Stat cards should be updated
    assert window.weekly_wake_value.text() != "--:--"
    assert "jam" in window.weekly_hours_value.text()
    assert window.weekly_busy_value.text() in {
        "Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"
    }
    assert window.weekly_busy_detail.text().endswith("sesi")
    window.close()


def test_weekly_row_expansion_and_collapse(qapp, tmp_path: Path):
    db_path = tmp_path / "test_toggle.sqlite3"
    application, window = build_application(db_path)
    window.show()
    window._select_page(1)

    # Initially collapsed
    assert window.weekly_open_day is None

    # Toggle Senin
    window._toggle_weekly_day("Senin")
    assert window.weekly_open_day == "Senin"

    # Toggle Senin again collapses it
    window._toggle_weekly_day("Senin")
    assert window.weekly_open_day is None
    window.close()


def test_weekly_calendar_view_switch(qapp, tmp_path: Path):
    db_path = tmp_path / "test_calendar.sqlite3"
    application, window = build_application(db_path)
    window.show()
    window._select_page(1)

    # Switch to Kalender (index 1)
    window._switch_weekly_view(1)
    assert window.weekly_views.currentIndex() == 1
    assert window.weekly_seg_calendar.isChecked() is True
    assert window.weekly_seg_summary.isChecked() is False

    # Calendar layout should have day columns
    assert window.weekly_cal_layout.count() >= 5

    # Switch back to Ringkasan (index 0)
    window._switch_weekly_view(0)
    assert window.weekly_views.currentIndex() == 0
    assert window.weekly_seg_summary.isChecked() is True
    window.close()


def _wheel(angle_y: int) -> QWheelEvent:
    """A one-notch wheel gesture, standing in for a scroll over the calendar."""
    return QWheelEvent(
        QPointF(60, 40),
        QPointF(60, 40),
        QPoint(0, 0),
        QPoint(0, angle_y),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


def test_wheel_over_weekly_calendar_travels_sideways(qapp, tmp_path: Path):
    """Seven day columns never fit the page, so the wheel must steer the side scroll."""
    _, window = build_application(tmp_path / "cal_wheel.sqlite3")
    window.show()
    window.resize(1100, 700)
    window._select_page(1)
    window._switch_weekly_view(1)
    qapp.processEvents()

    bar = window.weekly_cal_scroll.horizontalScrollBar()
    assert bar.maximum() > 0

    before = bar.value()
    QApplication.sendEvent(window.weekly_cal_viewport, _wheel(-120))
    assert bar.value() == before
    QTest.qWait(80)
    assert bar.value() > before
    QTest.qWait(1100)

    # Qt walks an ignored wheel gesture up the parent chain, so a wheel over a
    # day column reaches the calendar strip -- the same handler, a different door.
    day_column = window.weekly_cal_layout.itemAt(2).widget()
    probe = _wheel(-120)
    day_column.event(probe)
    assert not probe.isAccepted()

    after = bar.value()
    QApplication.sendEvent(window.weekly_cal_container, _wheel(-120))
    QTest.qWait(80)
    assert bar.value() > after
    QTest.qWait(1100)

    back = bar.value()
    QApplication.sendEvent(window.weekly_cal_viewport, _wheel(120))
    QTest.qWait(80)
    assert bar.value() < back
    window.close()


def test_schedule_add_and_conflict_checker(qapp, tmp_path: Path):
    db_path = tmp_path / "test_crud.sqlite3"
    application, window = build_application(db_path)
    window.show()
    window._select_page(1)

    # Initial count
    initial_count = len(window.schedule)

    # Conflict check: Basis Data on Senin is 08:00 (480) - 09:40 (580)
    conflicts = window._check_event_conflicts("Senin", 500, 600)
    assert len(conflicts) > 0
    assert conflicts[0].title == "Basis Data"

    # Non-conflicting event
    no_conflicts = window._check_event_conflicts("Senin", 1200, 1300)
    assert len(no_conflicts) == 0

    # Add a new event
    new_entry = ScheduleEntry(
        day="Sabtu",
        title="Kegiatan Organisasi",
        start=600,
        end=720,
        location="Ruang Rapat B",
        kind="Organisasi",
        id="sabtu_600_org",
    )
    window.schedule.append(new_entry)
    window._on_schedule_changed()

    assert len(window.schedule) == initial_count + 1
    assert any(e.title == "Kegiatan Organisasi" for e in window.schedule)

    # Delete the event
    window._delete_schedule_event(new_entry)
    assert len(window.schedule) == initial_count
    window.close()


def test_import_schedule_dialog_parsing(qapp):
    dialog = ImportScheduleDialog()
    text = (
        "Senin, Sistem Informasi, 08:00 - 10:00, Gedung D R.101\n"
        "Selasa, Kecerdasan Buatan, 13:00 - 15:30, Lab AI\n"
    )
    parsed = dialog._parse_text(text)
    assert len(parsed) == 2
    assert parsed[0]["day"] == "Senin"
    assert parsed[0]["title"] == "Sistem Informasi"
    assert parsed[0]["start"] == 480
    assert parsed[0]["end"] == 600
    assert parsed[0]["location"] == "Gedung D R.101"
    assert parsed[1]["day"] == "Selasa"
    assert parsed[1]["title"] == "Kecerdasan Buatan"
    assert parsed[1]["start"] == 780
    assert parsed[1]["end"] == 930
    dialog.close()


def test_import_schedule_dialog_shows_format_hint_and_live_preview(qapp):
    dialog = ImportScheduleDialog()

    assert any(
        "Format setiap baris" in label.text()
        for label in dialog.findChildren(QLabel)
    )
    assert not any(
        button.text() in {"Pratinjau Teks", "Pulihkan Jadwal Bawaan"}
        for button in dialog.findChildren(QPushButton)
    )

    dialog.text_input.setPlainText(
        "Senin, Basis Data, 08:00 - 09:40, Gedung B R.204"
    )

    assert not dialog.preview_table.isHidden()
    assert dialog.preview_table.rowCount() == 1
    assert dialog.preview_table.item(0, 2).text() == "Basis Data"
    dialog.close()


def test_import_schedule_dialog_has_copy_ready_chatgpt_prompt(qapp):
    dialog = ImportScheduleDialog()

    assert dialog.chatgpt_prompt_input.isReadOnly()
    assert dialog.chatgpt_prompt_input.toPlainText() == CHATGPT_SCHEDULE_PROMPT
    assert "urutkan secara kronologis" in dialog.chatgpt_prompt_input.toPlainText()
    assert "Senin, Basis Data, 08:00 - 09:40" in dialog.chatgpt_prompt_input.toPlainText()

    dialog._copy_chatgpt_prompt()
    assert qapp.clipboard().text() == CHATGPT_SCHEDULE_PROMPT
    assert dialog.copy_prompt_status.text() == "Prompt berhasil disalin."
    dialog.close()


def test_schedule_dialog_saved_location_and_pin_save(qapp, tmp_path: Path, monkeypatch):
    from app.repositories.location_repository import LocationRepository
    from app.models.location import Location, LocationType
    from app.ui import message_dialog
    from PyQt6.QtWidgets import QInputDialog

    db_path = tmp_path / "test_locations.sqlite3"
    repo = LocationRepository(db_path)

    # Add a custom location to repo
    loc1 = Location(
        name="Lab Komputer",
        address="Gedung C Lantai 3",
        type=LocationType.CUSTOM,
        lat=-6.20000,
        lng=106.81666,
    )
    repo.save_location(loc1)

    dialog = ScheduleEventDialog(location_repo=repo)
    assert dialog.saved_loc_combo.count() >= 3  # Rumah, Kampus, Lab Komputer

    # Select Lab Komputer from combo
    found_idx = -1
    for i in range(dialog.saved_loc_combo.count()):
        data = dialog.saved_loc_combo.itemData(i)
        if data and data.name == "Lab Komputer":
            found_idx = i
            break
    assert found_idx != -1

    dialog.saved_loc_combo.setCurrentIndex(found_idx)
    assert "Lab Komputer" in dialog.location_input.text()
    assert dialog._selected_lat == -6.20000
    assert not dialog.map_status_lbl.isHidden()

    # Test prompt to save new pinned location
    monkeypatch.setattr(message_dialog, "confirm", lambda *args, **kwargs: True)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Gedung Rektorat", True))
    monkeypatch.setattr(message_dialog, "inform", lambda *args, **kwargs: None)

    dialog._prompt_save_pinned_location(-6.20123, 106.81456, "Jl. Rektorat No. 1")

    # Verify saved in repo
    custom_locs = [l for l in repo.list_locations() if l.type == LocationType.CUSTOM]
    rektorat = next((l for l in custom_locs if l.name == "Gedung Rektorat"), None)
    assert rektorat is not None
    assert rektorat.lat == -6.20123
    assert dialog.location_input.text() == "Gedung Rektorat"
    assert dialog.saved_loc_combo.currentText().find("Gedung Rektorat") != -1

    dialog.close()


def test_import_schedule_dialog_can_override_all_locations(qapp, tmp_path: Path):
    from app.models.location import Location, LocationType
    from app.repositories.location_repository import LocationRepository

    repo = LocationRepository(tmp_path / "import_locations.sqlite3")
    repo.save_location(
        Location(
            name="Kampus Utama",
            address="Gedung A",
            type=LocationType.CUSTOM,
        )
    )
    dialog = ImportScheduleDialog(location_repo=repo)
    dialog.text_input.setPlainText(
        "Senin, Basis Data, 08:00 - 09:40, Lokasi dari file\n"
        "Selasa, Algoritma, 10:00 - 11:40, Lokasi lain"
    )

    assert not dialog.import_location_combo.isEnabled()
    dialog.replace_location_check.setChecked(True)
    assert dialog.import_location_combo.isEnabled()

    selected_index = next(
        index
        for index in range(dialog.import_location_combo.count())
        if dialog.import_location_combo.itemData(index) is not None
        and dialog.import_location_combo.itemData(index).name == "Kampus Utama"
    )
    dialog.import_location_combo.setCurrentIndex(selected_index)
    dialog._do_import()

    assert dialog.result() == dialog.DialogCode.Accepted
    assert dialog.selected_import_location == location_display("Kampus Utama", "Gedung A")
    dialog.close()


def test_main_window_applies_import_location_to_every_entry(
    qapp, tmp_path: Path, monkeypatch
):
    from app.ui import schedule_dialog

    class FakeImportDialog:
        selected_import_location = "Kampus Utama (Gedung A)"
        replace_all = True
        parsed_entries = [
            {
                "day": "Senin",
                "title": "Basis Data",
                "start": 480,
                "end": 580,
                "location": "Lokasi dari file",
                "kind": "Kuliah",
            },
            {
                "day": "Selasa",
                "title": "Algoritma",
                "start": 600,
                "end": 700,
                "location": "Lokasi lain",
                "kind": "Kuliah",
            },
        ]

        def __init__(self, parent=None, location_repo=None):
            self.location_repo = location_repo

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(schedule_dialog, "ImportScheduleDialog", FakeImportDialog)
    _, window = build_application(tmp_path / "main_import.sqlite3")
    window._open_import_schedule_dialog()

    assert [entry.location for entry in window.schedule] == [
        "Kampus Utama (Gedung A)",
        "Kampus Utama (Gedung A)",
    ]
    window.close()


def test_imported_schedule_survives_relaunch_from_another_working_directory(
    qapp, tmp_path: Path, monkeypatch
):
    database_path = tmp_path / "data" / "smartplaner.sqlite3"
    _, first_window = build_application(database_path)
    imported = ScheduleEntry("Kamis", "Metode Numerik", 570, 720, "FTTI2")
    first_window.schedule = [imported]
    first_window._on_schedule_changed()
    first_window.close()

    other_working_directory = tmp_path / "elsewhere"
    other_working_directory.mkdir()
    monkeypatch.chdir(other_working_directory)
    _, relaunched_window = build_application(database_path)

    assert relaunched_window._schedule_file == database_path.parent / "schedule.json"
    assert [(entry.day, entry.title, entry.start) for entry in relaunched_window.schedule] == [
        ("Kamis", "Metode Numerik", 570)
    ]
    relaunched_window.close()


def test_an_intentionally_empty_schedule_stays_empty_after_relaunch(qapp, tmp_path: Path):
    database_path = tmp_path / "smartplaner.sqlite3"
    _, first_window = build_application(database_path)
    first_window.schedule = []
    first_window._on_schedule_changed()
    first_window.close()

    _, relaunched_window = build_application(database_path)
    assert relaunched_window.schedule == []
    assert relaunched_window.plan_pill.text() == "Belum ada jadwal"
    relaunched_window.close()


def test_unsorted_import_uses_the_same_earliest_event_everywhere(qapp, tmp_path: Path):
    _, window = build_application(tmp_path / "unsorted.sqlite3")
    today = INDONESIAN_DAYS[datetime.now(JAKARTA).weekday()]
    window.schedule = [
        ScheduleEntry(today, "Acara siang", 780, 840, "Ruang B"),
        ScheduleEntry(today, "Acara pagi", 480, 540, "Ruang A"),
    ]
    window._on_schedule_changed()

    assert window._display_entry().title == "Acara pagi"
    assert window._current_plans[0].event_start_minutes == 480
    metric = window.start_value.findChild(QLabel, "todayBigValue")
    assert metric.text() == "08:00"
    window.close()


def test_stale_worker_result_cannot_replace_the_current_plan(
    qapp, tmp_path: Path, monkeypatch
):
    _, window = build_application(tmp_path / "stale-worker.sqlite3")
    today = INDONESIAN_DAYS[datetime.now(JAKARTA).weekday()]
    window.schedule = [ScheduleEntry(today, "Jadwal baru", 570, 630, "Ruang A")]
    window._load_cached_plan()
    current_plans = list(window._current_plans)
    current_travel = window._resolve_travel_minutes()
    window._plan_generation = 2
    window._plan_worker_generation = 1
    window._plan_worker_mode = canonical_travel_key(window.transport_mode)
    applied = []
    monkeypatch.setattr(window, "_refresh_weekly_from_plans", applied.append)
    monkeypatch.setattr(window, "_save_last_refresh_time", lambda: applied.append("saved"))

    window._plan_finished(
        [
            DayPlan(
                day=today,
                first_event_title="Jadwal lama",
                event_start_minutes=570,
                leave_minutes=400,
                wake_minutes=340,
                travel_minutes=999,
                mode="motor",
                provider="here",
            )
        ]
    )

    assert window._current_plans == current_plans
    assert window._resolve_travel_minutes() == current_travel
    assert applied == []
    window.close()
