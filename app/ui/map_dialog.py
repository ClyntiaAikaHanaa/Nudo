"""Interactive map picker dialog (Pin on Map) using Leaflet and PyQt6 WebEngine."""

from __future__ import annotations

import json
from typing import Any
import httpx

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from PyQt6.QtWebEngineWidgets import QWebEngineView

from app.ui import theme

# Default center: Monas / Central Jakarta
DEFAULT_LAT = -6.2088
DEFAULT_LNG = 106.8456

MAP_HTML_TEMPLATE = """<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
    <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
    <style>
        html, body, #map {{
            height: 100%;
            margin: 0;
            padding: 0;
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            background: #f8fafc;
        }}
        .info-pill {{
            position: absolute;
            bottom: 24px;
            left: 50%;
            transform: translateX(-50%);
            z-index: 1000;
            background: rgba(255, 255, 255, 0.95);
            backdrop-filter: blur(8px);
            padding: 9px 18px;
            border-radius: 20px;
            box-shadow: 0 4px 16px rgba(0,0,0,0.18);
            font-size: 13px;
            font-weight: 500;
            color: #1b2330;
            border: 1px solid #cbd5e1;
            pointer-events: none;
            white-space: nowrap;
        }}
    </style>
</head>
<body>
    <div id="map"></div>
    <div class="info-pill" id="info-pill">
        ◉ Geser pin atau klik pada peta untuk menentukan titik
    </div>
    <script>
        var initialLat = {INITIAL_LAT};
        var initialLng = {INITIAL_LNG};
        var initialZoom = {INITIAL_ZOOM};

        var map = L.map('map', {{
            zoomControl: true
        }}).setView([initialLat, initialLng], initialZoom);

        L.tileLayer('https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{
            maxZoom: 19,
            attribution: '© OpenStreetMap contributors'
        }}).addTo(map);

        // Custom red pin icon
        var pinIcon = L.icon({{
            iconUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon.png',
            shadowUrl: 'https://unpkg.com/leaflet@1.9.4/dist/images/marker-shadow.png',
            iconSize: [25, 41],
            iconAnchor: [12, 41],
            popupAnchor: [1, -34],
            shadowSize: [41, 41]
        }});

        var marker = L.marker([initialLat, initialLng], {{
            draggable: true,
            icon: pinIcon
        }}).addTo(map);

        var currentAddress = "";

        function updateMarkerPosition(lat, lng) {{
            document.getElementById('info-pill').innerText = '◉ ' + lat.toFixed(5) + ', ' + lng.toFixed(5);
            // Reverse geocode via Nominatim
            fetch('https://nominatim.openstreetmap.org/reverse?format=json&lat=' + lat + '&lon=' + lng)
                .then(function(res) {{ return res.json(); }})
                .then(function(data) {{
                    if (data && data.display_name) {{
                        currentAddress = data.display_name;
                        marker.bindPopup('<b>Lokasi Terpilih:</b><br>' + data.display_name).openPopup();
                    }}
                }})
                .catch(function(e) {{}});
        }}

        marker.on('dragend', function() {{
            var pos = marker.getLatLng();
            updateMarkerPosition(pos.lat, pos.lng);
        }});

        map.on('click', function(e) {{
            marker.setLatLng(e.latlng);
            updateMarkerPosition(e.latlng.lat, e.latlng.lng);
        }});

        function setLocation(lat, lng, zoom) {{
            map.setView([lat, lng], zoom || 16);
            marker.setLatLng([lat, lng]);
            updateMarkerPosition(lat, lng);
        }}

        function getMarkerData() {{
            var pos = marker.getLatLng();
            return JSON.stringify({{
                lat: pos.lat,
                lng: pos.lng,
                address: currentAddress
            }});
        }}
    </script>
</body>
</html>
"""


class MapSearchWorker(QThread):
    """Background search worker using Nominatim to avoid freezing the map UI."""

    finished = pyqtSignal(object)  # tuple[float, float, str] | None

    def __init__(self, query: str) -> None:
        super().__init__()
        self.query = query

    def run(self) -> None:
        try:
            url = "https://nominatim.openstreetmap.org/search"
            headers = {"User-Agent": "SmartPlanner-Desktop/1.0"}
            params = {"q": self.query, "format": "json", "limit": 1}
            response = httpx.get(url, params=params, headers=headers, timeout=8.0)
            data = response.json()
            if data and len(data) > 0:
                first = data[0]
                lat = float(first["lat"])
                lng = float(first["lon"])
                label = first.get("display_name", "")
                self.finished.emit((lat, lng, label))
                return
        except Exception:
            pass
        self.finished.emit(None)


class MapPickerDialog(QDialog):
    """Modal interactive map picker allowing users to precisely drag and drop a pin."""

    def __init__(
        self,
        parent: QWidget | None = None,
        initial_lat: float | None = None,
        initial_lng: float | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Pilih Lokasi di Peta (Pin on Map)")
        self.setModal(True)
        self.resize(860, 620)
        self.setMinimumSize(640, 480)

        self.selected_lat: float = initial_lat if initial_lat is not None else DEFAULT_LAT
        self.selected_lng: float = initial_lng if initial_lng is not None else DEFAULT_LNG
        self.selected_address: str = ""
        self._initial_zoom = 15 if (initial_lat is not None and initial_lng is not None) else 12

        self.search_worker: MapSearchWorker | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        self.setPalette(theme.build_palette())
        theme.paint(
            self,
            """
            QDialog { background: ${bg}; color: ${text}; }
            QLabel { color: ${text}; }
            QLineEdit { background: ${input}; color: ${text}; border: 1px solid ${border}; border-radius: ${r_md}; padding: 8px 12px; }
            QLineEdit:focus { border: 2px solid ${accent}; padding: 7px 11px; }
            #searchBar { background: ${surface}; border-bottom: 1px solid ${border}; }
            #bottomBar { background: ${surface}; border-top: 1px solid ${border}; }
            #primary { background: ${accent}; color: ${ink}; border: 0; border-radius: ${r_md}; padding: 8px 18px; font-weight: 600; }
            #primary:hover { background: ${accent_hover}; }
            #secondary { background: ${surface}; color: ${accent}; border: 1px solid ${border_strong}; border-radius: ${r_md}; padding: 8px 14px; font-weight: 500; }
            #secondary:hover { background: ${hover}; }
            """,
        )

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 1. Top Search Header
        search_bar = QFrame()
        search_bar.setObjectName("searchBar")
        search_layout = QHBoxLayout(search_bar)
        search_layout.setContentsMargins(18, 12, 18, 12)
        search_layout.setSpacing(10)

        search_icon = QLabel("◎")
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Cari tempat, gedung, atau jalan... (Enter untuk cari)")
        self.search_input.returnPressed.connect(self._search_location)

        self.search_button = QPushButton("Cari")
        self.search_button.setObjectName("secondary")
        self.search_button.clicked.connect(self._search_location)

        search_layout.addWidget(search_icon)
        search_layout.addWidget(self.search_input, 1)
        search_layout.addWidget(self.search_button)
        main_layout.addWidget(search_bar)

        # 2. Interactive Map View
        self.web_view = QWebEngineView()
        html = MAP_HTML_TEMPLATE.format(
            INITIAL_LAT=self.selected_lat,
            INITIAL_LNG=self.selected_lng,
            INITIAL_ZOOM=self._initial_zoom,
        )
        self.web_view.setHtml(html)
        main_layout.addWidget(self.web_view, 1)

        # 3. Bottom Action Bar
        bottom_bar = QFrame()
        bottom_bar.setObjectName("bottomBar")
        bottom_layout = QHBoxLayout(bottom_bar)
        bottom_layout.setContentsMargins(18, 14, 18, 14)
        bottom_layout.setSpacing(12)

        self.status_label = QLabel(
            f"Titik saat ini: <b>{self.selected_lat:.5f}, {self.selected_lng:.5f}</b>"
        )
        self.status_label.setTextFormat(Qt.TextFormat.RichText)

        bottom_layout.addWidget(self.status_label, 1)

        self.cancel_button = QPushButton("Batal")
        self.cancel_button.setObjectName("secondary")
        self.cancel_button.clicked.connect(self.reject)

        self.confirm_button = QPushButton("✓ Gunakan Lokasi Ini")
        self.confirm_button.setObjectName("primary")
        self.confirm_button.clicked.connect(self._confirm_selection)

        bottom_layout.addWidget(self.cancel_button)
        bottom_layout.addWidget(self.confirm_button)
        main_layout.addWidget(bottom_bar)

    def _search_location(self) -> None:
        query = self.search_input.text().strip()
        if not query:
            return
        self.search_button.setEnabled(False)
        self.status_label.setText("Mencari lokasi di peta...")
        self.search_worker = MapSearchWorker(query)
        self.search_worker.finished.connect(self._on_search_finished)
        self.search_worker.start()

    def _on_search_finished(self, result: object) -> None:
        self.search_button.setEnabled(True)
        if result and isinstance(result, tuple):
            lat, lng, label = result
            self.selected_lat = lat
            self.selected_lng = lng
            self.selected_address = label
            self.web_view.page().runJavaScript(f"setLocation({lat}, {lng}, 16);")
            self.status_label.setText(f"Ditemukan: <b>{lat:.5f}, {lng:.5f}</b> ({label[:50]}...)")
        else:
            self.status_label.setText("✕ Tempat tidak ditemukan. Coba kata kunci lain atau geser pin manual.")

    def _confirm_selection(self) -> None:
        self.confirm_button.setEnabled(False)
        self.web_view.page().runJavaScript("getMarkerData()", self._on_js_result)

    def _on_js_result(self, result: Any) -> None:
        if result and isinstance(result, str):
            try:
                data = json.loads(result)
                self.selected_lat = float(data.get("lat", self.selected_lat))
                self.selected_lng = float(data.get("lng", self.selected_lng))
                addr = str(data.get("address", "")).strip()
                if addr:
                    self.selected_address = addr
            except Exception:
                pass
        self.accept()
