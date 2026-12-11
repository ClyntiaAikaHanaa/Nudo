"""Unit tests for MapPickerDialog and Pin on Map integration."""

from __future__ import annotations

import sys
from PyQt6.QtWidgets import QApplication

from app.ui.map_dialog import MapPickerDialog, MapSearchWorker
from app.ui.main_window import LocationDialog


def _ensure_app():
    if not QApplication.instance():
        return QApplication([sys.argv[0] if sys.argv else "SmartPlannerTest"])
    return QApplication.instance()


def test_map_picker_dialog_initialization():
    app = _ensure_app()
    picker = MapPickerDialog(initial_lat=-6.2088, initial_lng=106.8456)
    assert picker.selected_lat == -6.2088
    assert picker.selected_lng == 106.8456
    assert hasattr(picker, "search_input")
    assert hasattr(picker, "search_button")
    assert hasattr(picker, "web_view")
    assert hasattr(picker, "confirm_button")


def test_map_picker_search_worker(monkeypatch):
    class _FakeResp:
        def json(self):
            return [{"lat": "-6.1754", "lon": "106.8272", "display_name": "Monumen Nasional"}]

    import httpx
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: _FakeResp())

    worker = MapSearchWorker("Monas Jakarta")
    captured = []
    worker.finished.connect(lambda res: captured.append(res))
    worker.run()
    assert len(captured) == 1
    assert captured[0] == (-6.1754, 106.8272, "Monumen Nasional")


def test_location_dialog_has_pin_map_button():
    app = _ensure_app()
    dialog = LocationDialog()
    assert hasattr(dialog, "pin_map_button")
    assert "Pilih di Peta" in dialog.pin_map_button.text()
    assert hasattr(dialog, "geocode_button")


def test_location_dialog_accepts_when_coords_set_even_if_address_empty():
    app = _ensure_app()
    dialog = LocationDialog()
    dialog.name_input.setText("Titik Kustom")
    # Set coordinates directly (as would happen via pin on map)
    dialog._lat = -6.21
    dialog._lng = 106.84
    dialog._validate_and_accept()
    # It should automatically fill a default address from coords and accept
    assert dialog.address_input.text() != ""
    assert "-6.21000" in dialog.address_input.text()
