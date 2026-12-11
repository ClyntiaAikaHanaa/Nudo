"""Dialogs for adding, editing, and importing schedule events."""

from __future__ import annotations

from pathlib import Path
from typing import Callable
from PyQt6.QtCore import Qt, QTime, QMimeData
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from app.ui import message_dialog, theme


DAYS = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
EVENT_KINDS = ("Kuliah", "Praktikum", "Responsi", "Organisasi", "Kerja", "Lainnya")
# Events of these kinds default to the campus address saved in Pengaturan.
COURSE_KINDS = ("Kuliah",)
CHATGPT_SCHEDULE_PROMPT = (
    "Ekstrak data jadwal kuliah dari gambar KRS terlampir, lalu urutkan secara "
    "kronologis berdasarkan hari (Senin hingga Jumat) dan waktu pelaksanaannya. "
    "Gunakan format output persis seperti ini: [Hari], [Nama Mata Kuliah], "
    "[Waktu Mulai] - [Waktu Selesai], [Ruangan] (Contoh: Senin, Basis Data, "
    "08:00 - 09:40, Gedung B R.204). Tampilkan murni hasil akhirnya saja tanpa "
    "teks pengantar atau komentar apa pun, dan pastikan setiap jadwal berada di "
    "baris baru."
)


def location_display(name: str, address: str) -> str:
    """Format a saved location the same way the dialog and schedule rows show it."""
    if address and address != name:
        return f"{name} ({address})"
    return name


def campus_default_location(location_repo: object | None, kind: str) -> str:
    """Return the saved campus address for course kinds, or an empty string."""
    if kind not in COURSE_KINDS or location_repo is None:
        return ""
    try:
        from app.models.location import LocationType

        campus = location_repo.get_by_type(LocationType.CAMPUS)
    except Exception:
        return ""
    if campus is None:
        return ""
    return location_display(campus.name, campus.address)


def _minutes_to_qtime(minutes: int) -> QTime:
    h = (minutes // 60) % 24
    m = minutes % 60
    return QTime(h, m)


def _qtime_to_minutes(time: QTime) -> int:
    return time.hour() * 60 + time.minute()


def _format_time(minutes: int) -> str:
    h = (minutes // 60) % 24
    m = minutes % 60
    return f"{h:02d}:{m:02d}"


class ScheduleEventDialog(QDialog):
    """Dialog to create or edit a weekly schedule event."""

    def __init__(
        self,
        parent: QWidget | None = None,
        event: object | None = None,
        default_day: str = "Senin",
        conflict_checker: Callable[[str, int, int, str], list[object]] | None = None,
        location_repo: object | None = None,
    ) -> None:
        super().__init__(parent)
        self.event = event
        self.is_edit = event is not None
        self.conflict_checker = conflict_checker
        self.location_repo = location_repo
        self.deleted = False
        self._selected_lat: float | None = None
        self._selected_lng: float | None = None
        self._auto_location_text = ""

        self.setWindowTitle("Edit Acara Jadwal" if self.is_edit else "Tambah Acara Jadwal")
        self.setMinimumWidth(480)
        self.setModal(True)
        self._init_ui(default_day)
        self._load_data()
        self._apply_campus_default_location()
        self._validate_and_check_conflicts()

    def _init_ui(self, default_day: str) -> None:
        self.setPalette(theme.build_palette())
        theme.paint(
            self,
            """
            QDialog { background: ${bg}; color: ${text}; }
            QLabel { color: ${text}; }
            """,
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)

        # Title label
        title_lbl = QLabel("Edit Acara" if self.is_edit else "Tambah Acara Baru")
        theme.paint(title_lbl, "font-size: ${fs_heading}; font-weight: 700; color: ${text};")
        layout.addWidget(title_lbl)

        sub_lbl = QLabel("Jadwal ini akan dihitung ulang secara otomatis untuk estimasi bangun dan berangkat.")
        theme.paint(sub_lbl, "font-size: ${fs_small}; color: ${muted}; margin-bottom: 4px;")
        sub_lbl.setWordWrap(True)
        layout.addWidget(sub_lbl)

        # Field: Judul / Nama Acara
        layout.addWidget(QLabel("Nama Acara / Mata Kuliah *"))
        self.title_input = QLineEdit()
        self.title_input.setPlaceholderText("Contoh: Basis Data, Algoritma, Rapat...")
        self.title_input.textChanged.connect(self._validate_and_check_conflicts)
        layout.addWidget(self.title_input)

        # Row: Hari & Kategori
        row1 = QHBoxLayout()
        row1.setSpacing(12)

        day_col = QVBoxLayout()
        day_col.setSpacing(4)
        day_col.addWidget(QLabel("Hari"))
        self.day_select = QComboBox()
        self.day_select.addItems(DAYS)
        self.day_select.setCurrentText(default_day)
        self.day_select.currentTextChanged.connect(self._validate_and_check_conflicts)
        day_col.addWidget(self.day_select)
        row1.addLayout(day_col, 1)

        kind_col = QVBoxLayout()
        kind_col.setSpacing(4)
        kind_col.addWidget(QLabel("Kategori"))
        self.kind_select = QComboBox()
        self.kind_select.addItems(EVENT_KINDS)
        kind_col.addWidget(self.kind_select)
        self.kind_select.currentTextChanged.connect(self._on_kind_changed)
        row1.addLayout(kind_col, 1)
        layout.addLayout(row1)

        # Row: Jam Mulai & Jam Selesai
        row2 = QHBoxLayout()
        row2.setSpacing(12)

        start_col = QVBoxLayout()
        start_col.setSpacing(4)
        start_col.addWidget(QLabel("Jam Mulai"))
        self.start_input = QTimeEdit()
        self.start_input.setDisplayFormat("HH:mm")
        self.start_input.setTime(QTime(8, 0))
        self.start_input.timeChanged.connect(self._validate_and_check_conflicts)
        start_col.addWidget(self.start_input)
        row2.addLayout(start_col, 1)

        end_col = QVBoxLayout()
        end_col.setSpacing(4)
        end_col.addWidget(QLabel("Jam Selesai"))
        self.end_input = QTimeEdit()
        self.end_input.setDisplayFormat("HH:mm")
        self.end_input.setTime(QTime(9, 40))
        self.end_input.timeChanged.connect(self._validate_and_check_conflicts)
        end_col.addWidget(self.end_input)
        row2.addLayout(end_col, 1)
        layout.addLayout(row2)

        # Field: Lokasi / Ruangan with Pin Map button & Saved Location Dropdown
        loc_header = QHBoxLayout()
        loc_lbl = QLabel("Lokasi / Ruangan")
        theme.paint(loc_lbl, "font-size: ${fs_body}; font-weight: 600; color: ${text};")
        loc_header.addWidget(loc_lbl)
        loc_header.addStretch()

        self.pin_map_btn = QPushButton("◉ Pin di Peta")
        self.pin_map_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pin_map_btn.setObjectName("secondary")
        self.pin_map_btn.setToolTip("Buka peta interaktif Leaflet untuk memilih titik lokasi secara akurat")
        self.pin_map_btn.clicked.connect(self._open_map_picker)
        loc_header.addWidget(self.pin_map_btn)
        layout.addLayout(loc_header)

        # Dropdown for saved locations from Pengaturan
        self.saved_loc_combo = QComboBox()
        self._populate_saved_locations()
        self.saved_loc_combo.currentIndexChanged.connect(self._on_saved_location_selected)
        layout.addWidget(self.saved_loc_combo)

        # Text input for custom details (e.g., room/gedung)
        self.location_input = QLineEdit()
        self.location_input.setPlaceholderText("Atau ketik nama gedung / ruangan (misal: Gedung B, R. 204)...")
        layout.addWidget(self.location_input)

        # Status badge for coordinates
        self.map_status_lbl = QLabel()
        theme.paint(self.map_status_lbl, "color: ${success}; font-size: ${fs_caption};")
        self.map_status_lbl.hide()
        layout.addWidget(self.map_status_lbl)

        # Warning / Conflict banner
        self.warning_banner = QFrame()
        theme.paint(
            self.warning_banner,
            "background: ${warn_deep_bg}; border: 1px solid ${warn_border}; border-radius: ${r_md}; padding: 6px 10px;",
        )
        wb_layout = QHBoxLayout(self.warning_banner)
        wb_layout.setContentsMargins(8, 6, 8, 6)
        self.warning_label = QLabel()
        theme.paint(self.warning_label, "color: ${warn}; font-size: ${fs_small};")
        self.warning_label.setWordWrap(True)
        wb_layout.addWidget(self.warning_label)
        layout.addWidget(self.warning_banner)
        self.warning_banner.hide()

        # Action buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        if self.is_edit:
            self.delete_btn = QPushButton("✕ Hapus Acara")
            self.delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.delete_btn.setObjectName("danger")
            self.delete_btn.clicked.connect(self._confirm_delete)
            btn_row.addWidget(self.delete_btn)

        btn_row.addStretch()

        self.cancel_btn = QPushButton("Batal")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.setObjectName("secondary")
        self.cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.cancel_btn)

        self.save_btn = QPushButton("Simpan Perubahan" if self.is_edit else "Tambah Acara")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.setObjectName("primary")
        self.save_btn.clicked.connect(self._save)
        btn_row.addWidget(self.save_btn)

        layout.addLayout(btn_row)

    def _populate_saved_locations(self) -> None:
        self.saved_loc_combo.blockSignals(True)
        self.saved_loc_combo.clear()
        self.saved_loc_combo.addItem("◆ Pilih dari lokasi tersimpan di Pengaturan...", None)
        if self.location_repo:
            try:
                from app.models.location import LocationType
                locations = self.location_repo.list_locations()
                for loc in locations:
                    icon = "● " if loc.type == LocationType.HOME else ("◆ " if loc.type == LocationType.CAMPUS else "◉ ")
                    addr_hint = f" ({loc.address[:30]}...)" if loc.address else ""
                    self.saved_loc_combo.addItem(f"{icon}{loc.name}{addr_hint}", loc)
            except Exception:
                pass
        self.saved_loc_combo.blockSignals(False)

    def _saved_campus(self):
        """Return the campus location saved in Pengaturan, or None when unusable."""
        if not self.location_repo:
            return None
        try:
            from app.models.location import LocationType

            campus = self.location_repo.get_by_type(LocationType.CAMPUS)
        except Exception:
            return None
        if campus and (campus.name or campus.address):
            return campus
        return None

    def _on_kind_changed(self, _kind: str) -> None:
        self._apply_campus_default_location()
        self._validate_and_check_conflicts()

    def _apply_campus_default_location(self) -> None:
        """Start course events at the saved campus address without blocking manual edits."""
        if self.kind_select.currentText() not in COURSE_KINDS:
            return
        campus = self._saved_campus()
        if campus is None:
            return
        current = self.location_input.text().strip()
        if current and current != self._auto_location_text:
            return

        for i in range(self.saved_loc_combo.count()):
            data = self.saved_loc_combo.itemData(i)
            if data is not None and getattr(data, "id", None) == campus.id:
                self.saved_loc_combo.setCurrentIndex(i)
                break
        else:
            self.location_input.setText(location_display(campus.name, campus.address))
        self._auto_location_text = self.location_input.text().strip()

    def _on_saved_location_selected(self, index: int) -> None:
        loc = self.saved_loc_combo.itemData(index)
        if not loc:
            return
        self._auto_location_text = ""
        display_text = loc.name
        if loc.address and loc.address != loc.name:
            display_text = f"{loc.name} ({loc.address})"
        self.location_input.setText(display_text)
        if loc.has_coords:
            self._selected_lat = loc.lat
            self._selected_lng = loc.lng
            self.map_status_lbl.setText(f"✓ Koordinat tersimpan: {loc.lat:.5f}, {loc.lng:.5f}")
            self.map_status_lbl.show()
        else:
            self._selected_lat = None
            self._selected_lng = None
            self.map_status_lbl.hide()

    def _open_map_picker(self) -> None:
        from app.ui.map_dialog import MapPickerDialog

        picker = MapPickerDialog(
            parent=self,
            initial_lat=self._selected_lat,
            initial_lng=self._selected_lng,
        )
        curr_text = self.location_input.text().strip()
        if curr_text and not self._selected_lat:
            picker.search_input.setText(curr_text)

        if picker.exec() == QDialog.DialogCode.Accepted:
            lat = picker.selected_lat
            lng = picker.selected_lng
            address = picker.selected_address.strip() if picker.selected_address else ""

            self._selected_lat = lat
            self._selected_lng = lng

            display = address if address else f"Titik Peta ({lat:.5f}, {lng:.5f})"
            self.location_input.setText(display)
            self.map_status_lbl.setText(f"✓ Titik disetel dari peta: {lat:.5f}, {lng:.5f}")
            self.map_status_lbl.show()

            # Ask user whether they want to save this new pinned location
            self._prompt_save_pinned_location(lat, lng, address)

    def _prompt_save_pinned_location(self, lat: float, lng: float, address: str) -> None:
        if not self.location_repo:
            return

        if not message_dialog.confirm(
            self,
            "Simpan Lokasi Baru ke Pengaturan?",
            f"Titik lokasi berhasil dipilih dari peta:\n"
            f"◉ {address or f'{lat:.5f}, {lng:.5f}'}\n\n"
            "Apakah Anda ingin menyimpan pin lokasi ini ke daftar lokasi di Pengaturan "
            "agar bisa digunakan berulang kali untuk jadwal kuliah / acara lainnya?",
            yes="Ya, simpan",
        ):
            return

        from app.models.location import Location, LocationType, MAX_CUSTOM_LOCATIONS

        if self.location_repo.count_custom() >= MAX_CUSTOM_LOCATIONS:
            message_dialog.warn(
                self,
                "Batas Lokasi Tercapai",
                f"Jumlah lokasi kustom sudah mencapai batas maksimal ({MAX_CUSTOM_LOCATIONS} lokasi).\n"
                "Lokasi ini tetap digunakan untuk acara ini, namun tidak dapat disimpan ke Pengaturan.",
            )
            return

        default_name = address.split(",")[0].strip() if address else "Lokasi Kustom"
        if len(default_name) > 30:
            default_name = default_name[:30]

        name, ok = QInputDialog.getText(
            self,
            "Beri Nama Lokasi",
            "Masukkan nama pengenal lokasi (misal: Kampus B, Kantor, Lab Riset):",
            QLineEdit.EchoMode.Normal,
            default_name,
        )

        if not ok or not name.strip():
            return

        clean_name = name.strip()
        new_loc = Location(
            name=clean_name,
            address=address or f"{lat:.5f}, {lng:.5f}",
            type=LocationType.CUSTOM,
            lat=lat,
            lng=lng,
        )
        saved = self.location_repo.save_location(new_loc)

        # Update parent MainWindow if applicable
        parent = self.parent()
        if parent and hasattr(parent, "_refresh_location_list"):
            try:
                parent._refresh_location_list()
            except Exception:
                pass

        # Update dropdown and select newly saved location
        self._populate_saved_locations()
        for i in range(self.saved_loc_combo.count()):
            data = self.saved_loc_combo.itemData(i)
            if data and getattr(data, "id", None) == saved.id:
                self.saved_loc_combo.setCurrentIndex(i)
                break

        self.location_input.setText(clean_name)

        message_dialog.inform(
            self,
            "Lokasi Berhasil Disimpan",
            f"Lokasi '{clean_name}' berhasil disimpan ke Pengaturan dan kini siap digunakan berulang kali!",
        )

    def _load_data(self) -> None:
        if not self.event:
            return
        self.title_input.setText(getattr(self.event, "title", ""))
        day = getattr(self.event, "day", "Senin")
        if day in DAYS:
            self.day_select.setCurrentText(day)
        start_min = getattr(self.event, "start", 480)
        end_min = getattr(self.event, "end", 580)
        self.start_input.setTime(_minutes_to_qtime(start_min))
        self.end_input.setTime(_minutes_to_qtime(end_min))
        loc_str = getattr(self.event, "location", "")
        self.location_input.setText(loc_str)
        kind = getattr(self.event, "kind", "Kuliah")
        if kind in EVENT_KINDS:
            self.kind_select.setCurrentText(kind)

        # Match saved location in combo if possible
        if loc_str and hasattr(self, "saved_loc_combo"):
            for i in range(1, self.saved_loc_combo.count()):
                data = self.saved_loc_combo.itemData(i)
                if data and (data.name == loc_str or (data.address and data.address in loc_str)):
                    self.saved_loc_combo.setCurrentIndex(i)
                    break

    def _validate_and_check_conflicts(self) -> None:
        title = self.title_input.text().strip()
        start = _qtime_to_minutes(self.start_input.time())
        end = _qtime_to_minutes(self.end_input.time())
        day = self.day_select.currentText()

        # Check time ordering
        if start >= end:
            self.warning_label.setText("▲ Jam selesai harus lebih lambat dari jam mulai.")
            self.warning_banner.show()
            self.save_btn.setEnabled(False)
            return

        self.save_btn.setEnabled(bool(title))

        # Check conflict with existing events
        if self.conflict_checker:
            event_id = getattr(self.event, "id", "") if self.event else ""
            conflicts = self.conflict_checker(day, start, end, event_id)
            if conflicts:
                first_conflict = conflicts[0]
                c_title = getattr(first_conflict, "title", "Acara lain")
                c_start = _format_time(getattr(first_conflict, "start", 0))
                c_end = _format_time(getattr(first_conflict, "end", 0))
                self.warning_label.setText(
                    f"▲ Perhatian: Jadwal ini bertabrakan dengan '{c_title}' ({c_start} – {c_end})!"
                )
                self.warning_banner.show()
                return

        self.warning_banner.hide()

    def _confirm_delete(self) -> None:
        if message_dialog.confirm(
            self,
            "Konfirmasi Hapus",
            f"Hapus acara '{self.title_input.text()}' dari jadwal?",
            yes="Ya, hapus",
            destructive=True,
        ):
            self.deleted = True
            self.accept()

    def _save(self) -> None:
        if not self.title_input.text().strip():
            self.warning_label.setText("▲ Nama acara wajib diisi.")
            self.warning_banner.show()
            return
        start = _qtime_to_minutes(self.start_input.time())
        end = _qtime_to_minutes(self.end_input.time())
        if start >= end:
            self.warning_label.setText("▲ Jam selesai harus lebih lambat dari jam mulai.")
            self.warning_banner.show()
            return
        self.accept()

    def get_data(self) -> dict:
        return {
            "title": self.title_input.text().strip(),
            "day": self.day_select.currentText(),
            "start": _qtime_to_minutes(self.start_input.time()),
            "end": _qtime_to_minutes(self.end_input.time()),
            "location": self.location_input.text().strip(),
            "kind": self.kind_select.currentText(),
        }


class ImportScheduleDialog(QDialog):
    """Dialog to import schedule from text, CSV, or iCalendar."""

    def __init__(
        self,
        parent: QWidget | None = None,
        location_repo: object | None = None,
    ) -> None:
        super().__init__(parent)
        self.location_repo = location_repo
        self.parsed_entries: list[dict] = []
        self.replace_all = True
        self.replace_locations = False
        self.selected_import_location = ""
        self.setAcceptDrops(True)

        self.setWindowTitle("Impor Jadwal Kuliah")
        self.resize(820, 820)
        self.setMinimumSize(720, 700)
        self.setModal(True)
        self._init_ui()

    def _init_ui(self) -> None:
        self.setPalette(theme.build_palette())
        theme.paint(
            self,
            """
            QDialog { background: ${bg}; color: ${text}; }
            QLabel { color: ${text}; }
            """,
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(14)

        title = QLabel("Impor Jadwal")
        theme.paint(
            title,
            "font-size: ${fs_heading}; font-weight: 700; color: ${text}; "
            "padding-bottom: 2px;",
        )
        layout.addWidget(title)

        desc = QLabel(
            "Tempel hasil ChatGPT atau masukkan data dari file teks, CSV, atau iCalendar. "
            "Periksa pratinjau sebelum menerapkan perubahan."
        )
        theme.paint(desc, "font-size: ${fs_small}; color: ${muted}; line-height: 1.4;")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        source_title = QLabel("1. Pilih sumber data")
        theme.paint(source_title, "font-weight: 700; color: ${text};")
        layout.addWidget(source_title)

        # File picker button
        file_row = QHBoxLayout()
        load_file_btn = QPushButton("▼ Muat File (.ics / .txt / .csv)")
        load_file_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        load_file_btn.setObjectName("secondary")
        load_file_btn.clicked.connect(self._browse_file)
        file_row.addWidget(load_file_btn)
        file_row.addStretch()

        layout.addLayout(file_row)

        self.drop_label = QLabel("Jatuhkan file iCalendar, teks, atau CSV di sini")
        self.drop_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.drop_label.setMinimumHeight(42)
        self.drop_label.setObjectName("muted")
        theme.paint(
            self.drop_label,
            "color: ${muted}; background: ${surface}; border: 1px dashed ${border}; "
            "border-radius: ${r_md}; padding: 8px;",
        )
        layout.addWidget(self.drop_label)

        ai_help_title = QLabel("Bantuan ChatGPT untuk gambar KRS")
        theme.paint(
            ai_help_title,
            "font-weight: 700; color: ${text}; margin-top: 8px;",
        )
        layout.addWidget(ai_help_title)

        self.chatgpt_prompt_input = QTextEdit()
        self.chatgpt_prompt_input.setPlainText(CHATGPT_SCHEDULE_PROMPT)
        self.chatgpt_prompt_input.setReadOnly(True)
        self.chatgpt_prompt_input.setFixedHeight(100)
        theme.paint(
            self.chatgpt_prompt_input,
            "background: ${input}; border: 1px solid ${border}; border-radius: ${r_md}; "
            "color: ${text}; padding: 8px; font-size: ${fs_small};",
        )
        layout.addWidget(self.chatgpt_prompt_input)

        prompt_actions = QHBoxLayout()
        self.copy_chatgpt_prompt_btn = QPushButton("Salin Prompt")
        self.copy_chatgpt_prompt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_chatgpt_prompt_btn.setObjectName("secondary")
        self.copy_chatgpt_prompt_btn.clicked.connect(self._copy_chatgpt_prompt)
        prompt_actions.addWidget(self.copy_chatgpt_prompt_btn)
        self.copy_prompt_status = QLabel()
        theme.paint(self.copy_prompt_status, "color: ${success}; font-size: ${fs_small};")
        prompt_actions.addWidget(self.copy_prompt_status)
        prompt_actions.addStretch()
        layout.addLayout(prompt_actions)

        input_title_row = QHBoxLayout()
        input_title = QLabel("2. Masukkan data jadwal")
        theme.paint(input_title, "font-weight: 700; color: ${text};")
        input_title_row.addWidget(input_title)
        input_title_row.addStretch()
        input_badge = QLabel("1 baris = 1 acara")
        theme.paint(input_badge, "color: ${muted}; font-size: ${fs_small};")
        input_title_row.addWidget(input_badge)
        layout.addLayout(input_title_row)

        # Text area
        format_hint = QLabel(
            "Format setiap baris: <b>Hari, Nama Acara, HH:MM - HH:MM, Lokasi</b><br>"
            "Contoh: <code>Senin, Basis Data, 08:00 - 09:40, Gedung B R.204</code>"
        )
        theme.paint(format_hint, "color: ${muted}; font-size: ${fs_small};")
        format_hint.setWordWrap(True)
        layout.addWidget(format_hint)

        self.text_input = QTextEdit()
        self.text_input.setPlaceholderText(
            "Contoh:\n"
            "Senin, Basis Data, 08:00 - 09:40, Gedung B R.204\n"
            "Senin, Pemrograman Lanjut, 10:00 - 11:40, Lab Komputer 2\n"
            "Selasa, Algoritma, 10:00 - 11:40, Gedung C R.302\n"
            "Rabu, Basis Data, 08:00 - 09:40, Gedung B R.204\n"
            "Kamis, Jaringan Komputer, 13:30 - 15:10, Gedung A R.101\n"
            "Jumat, Pemrograman Lanjut, 07:30 - 09:10, Lab Komputer 2"
        )
        self.text_input.setMinimumHeight(140)
        self.text_input.textChanged.connect(self._preview_parsed)
        theme.paint(
            self.text_input,
            "background: ${input}; border: 1px solid ${border}; border-radius: ${r_md}; "
            "color: ${text}; padding: 10px; font-family: monospace; font-size: ${fs_small};",
        )
        layout.addWidget(self.text_input, 1)

        preview_title_row = QHBoxLayout()
        preview_title = QLabel("3. Periksa pratinjau")
        theme.paint(preview_title, "font-weight: 700; color: ${text};")
        preview_title_row.addWidget(preview_title)
        preview_title_row.addStretch()
        self.preview_status = QLabel("Belum ada data")
        theme.paint(self.preview_status, "color: ${muted}; font-size: ${fs_small};")
        preview_title_row.addWidget(self.preview_status)
        layout.addLayout(preview_title_row)

        # Preview table
        self.preview_table = QTableWidget()
        self.preview_table.setColumnCount(4)
        self.preview_table.setHorizontalHeaderLabels(["Hari", "Waktu", "Nama Acara", "Lokasi"])
        self.preview_table.horizontalHeader().setStretchLastSection(True)
        self.preview_table.setAlternatingRowColors(True)
        self.preview_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.preview_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.preview_table.hide()
        layout.addWidget(self.preview_table, 1)

        options_title = QLabel("4. Opsi penerapan")
        theme.paint(options_title, "font-weight: 700; color: ${text};")
        layout.addWidget(options_title)

        # Mode selector (replace or append)
        mode_row = QHBoxLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["Ganti seluruh jadwal dengan data baru", "Tambahkan ke jadwal yang sudah ada"])
        mode_label = QLabel("Metode:")
        theme.paint(mode_label, "color: ${muted}; font-size: ${fs_small};")
        mode_row.addWidget(mode_label)
        mode_row.addWidget(self.mode_combo)
        mode_row.addStretch()
        layout.addLayout(mode_row)

        # Optional location override for every imported event.
        location_row = QVBoxLayout()
        self.replace_location_check = QCheckBox(
            "Ganti semua lokasi pada jadwal yang akan diimpor dengan lokasi tersimpan"
        )
        self.replace_location_check.toggled.connect(self._toggle_location_override)
        location_row.addWidget(self.replace_location_check)

        self.import_location_combo = QComboBox()
        self._populate_import_locations()
        self.import_location_combo.setEnabled(False)
        location_row.addWidget(self.import_location_combo)
        layout.addLayout(location_row)

        # Bottom buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        btn_row.addStretch()

        cancel_btn = QPushButton("Batal")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setObjectName("secondary")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        self.import_btn = QPushButton("Terapkan ke Jadwal")
        self.import_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.import_btn.setObjectName("primary")
        self.import_btn.clicked.connect(self._do_import)
        btn_row.addWidget(self.import_btn)

        layout.addLayout(btn_row)

    def _copy_chatgpt_prompt(self) -> None:
        QApplication.clipboard().setText(CHATGPT_SCHEDULE_PROMPT)
        self.copy_prompt_status.setText("Prompt berhasil disalin.")

    def _populate_import_locations(self) -> None:
        self.import_location_combo.clear()
        self.import_location_combo.addItem("Pilih lokasi tersimpan...", None)
        if self.location_repo is None:
            self.replace_location_check.setEnabled(False)
            self.replace_location_check.setToolTip(
                "Belum ada database lokasi tersimpan yang tersedia."
            )
            return

        try:
            locations = self.location_repo.list_locations()
        except Exception:
            locations = []

        for location in locations:
            self.import_location_combo.addItem(
                location_display(
                    getattr(location, "name", ""),
                    getattr(location, "address", ""),
                ),
                location,
            )

        if not locations:
            self.replace_location_check.setEnabled(False)
            self.replace_location_check.setToolTip(
                "Belum ada lokasi tersimpan yang dapat dipilih."
            )

    def _toggle_location_override(self, checked: bool) -> None:
        self.import_location_combo.setEnabled(checked)
        if not checked:
            self.import_location_combo.setCurrentIndex(0)

    def _parse_time_str(self, time_str: str) -> tuple[int, int]:
        parts = time_str.split("-")
        if len(parts) != 2:
            return 480, 580
        s_parts = parts[0].strip().split(":")
        e_parts = parts[1].strip().split(":")
        start_min = int(s_parts[0]) * 60 + int(s_parts[1]) if len(s_parts) == 2 else 480
        end_min = int(e_parts[0]) * 60 + int(e_parts[1]) if len(e_parts) == 2 else start_min + 90
        return start_min, end_min

    def _parse_text(self, text: str) -> list[dict]:
        results = []
        lines = text.strip().split("\n")
        day_aliases = {
            "senin": "Senin", "mon": "Senin", "monday": "Senin",
            "selasa": "Selasa", "tue": "Selasa", "tuesday": "Selasa",
            "rabu": "Rabu", "wed": "Rabu", "wednesday": "Rabu",
            "kamis": "Kamis", "thu": "Kamis", "thursday": "Kamis",
            "jumat": "Jumat", "fri": "Jumat", "friday": "Jumat",
            "sabtu": "Sabtu", "sat": "Sabtu", "saturday": "Sabtu",
            "minggu": "Minggu", "sun": "Minggu", "sunday": "Minggu",
        }

        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split(",") if p.strip()]
            if len(parts) < 2:
                continue

            day_raw = parts[0].lower()
            matched_day = day_aliases.get(day_raw, "Senin")

            # Check if second part looks like time or title
            title = ""
            start_min, end_min = 480, 580
            location = ""

            if "-" in parts[1] and ":" in parts[1]:
                # Format: Hari, Waktu, Judul, Lokasi
                start_min, end_min = self._parse_time_str(parts[1])
                title = parts[2] if len(parts) > 2 else "Kuliah"
                location = parts[3] if len(parts) > 3 else ""
            else:
                # Format: Hari, Judul, Waktu, Lokasi
                title = parts[1]
                if len(parts) > 2 and "-" in parts[2]:
                    start_min, end_min = self._parse_time_str(parts[2])
                location = parts[3] if len(parts) > 3 else ""

            results.append({
                "day": matched_day,
                "title": title,
                "start": start_min,
                "end": end_min,
                "location": location,
                "kind": "Kuliah",
            })
        return results

    def _browse_file(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Pilih File Jadwal",
            "",
            "File Jadwal (*.ics *.txt *.csv);;Semua File (*.*)",
        )
        if not file_path:
            return

        try:
            self._browse_path(file_path)
        except Exception as e:
            message_dialog.warn(self, "Gagal Membaca File", f"Tidak dapat membaca file: {e}")

    def dragEnterEvent(self, event) -> None:
        mime: QMimeData = event.mimeData()
        if mime.hasUrls() and any(
            Path(url.toLocalFile()).suffix.lower()
            in {".ics", ".txt", ".csv"}
            for url in mime.urls()
        ):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path:
                self._browse_path(path)
                event.acceptProposedAction()
                return
        event.ignore()

    def _browse_path(self, file_path: str) -> None:
        p = Path(file_path)
        if p.suffix.lower() == ".ics":
            self._parse_ics_file(file_path)
        else:
            self.text_input.setText(p.read_text(encoding="utf-8"))

    def _parse_ics_file(self, path: str) -> None:
        try:
            from icalendar import Calendar
            data = Path(path).read_bytes()
            cal = Calendar.from_ical(data)
            entries = []
            day_map = {0: "Senin", 1: "Selasa", 2: "Rabu", 3: "Kamis", 4: "Jumat", 5: "Sabtu", 6: "Minggu"}
            for component in cal.walk():
                if component.name == "VEVENT":
                    summary = str(component.get("summary", "Acara"))
                    dtstart = component.get("dtstart")
                    dtend = component.get("dtend")
                    location = str(component.get("location", ""))
                    if dtstart and hasattr(dtstart.dt, "hour"):
                        day_name = day_map.get(dtstart.dt.weekday(), "Senin")
                        start_min = dtstart.dt.hour * 60 + dtstart.dt.minute
                        end_min = dtend.dt.hour * 60 + dtend.dt.minute if dtend and hasattr(dtend.dt, "hour") else start_min + 90
                        entries.append({
                            "day": day_name,
                            "title": summary,
                            "start": start_min,
                            "end": end_min,
                            "location": location,
                            "kind": "Kuliah",
                        })
            if entries:
                # Format to text
                text_lines = [
                    f"{e['day']}, {e['title']}, {_format_time(e['start'])} - {_format_time(e['end'])}, {e['location']}"
                    for e in entries
                ]
                self.text_input.setText("\n".join(text_lines))
                self._preview_parsed()
            else:
                message_dialog.inform(self, "Info", "Tidak ada acara kalender yang ditemukan dalam file ini.")
        except Exception as e:
            message_dialog.warn(self, "Error iCal", f"Gagal membaca file iCalendar: {e}")

    def _preview_parsed(self) -> None:
        parsed = self._parse_text(self.text_input.toPlainText())
        if not parsed:
            self.preview_table.setRowCount(0)
            self.preview_table.hide()
            self.preview_status.setText("Belum ada data yang terbaca")
            return

        self.preview_table.setRowCount(len(parsed))
        for row, item in enumerate(parsed):
            self.preview_table.setItem(row, 0, QTableWidgetItem(item["day"]))
            self.preview_table.setItem(
                row, 1, QTableWidgetItem(f"{_format_time(item['start'])} – {_format_time(item['end'])}")
            )
            self.preview_table.setItem(row, 2, QTableWidgetItem(item["title"]))
            self.preview_table.setItem(row, 3, QTableWidgetItem(item["location"]))
        self.preview_table.show()
        self.preview_status.setText(
            f"{len(parsed)} acara terbaca"
        )

    def _do_import(self) -> None:
        self.parsed_entries = self._parse_text(self.text_input.toPlainText())
        if not self.parsed_entries:
            message_dialog.warn(self, "Peringatan", "Silakan masukkan teks jadwal atau muat file terlebih dahulu.")
            return
        if self.replace_location_check.isChecked():
            location = self.import_location_combo.currentData()
            if location is None:
                message_dialog.warn(
                    self,
                    "Lokasi Belum Dipilih",
                    "Pilih lokasi tersimpan terlebih dahulu atau hapus centang penggantian lokasi.",
                )
                return
            self.selected_import_location = location_display(
                getattr(location, "name", ""),
                getattr(location, "address", ""),
            )
        else:
            self.selected_import_location = ""
        self.replace_all = self.mode_combo.currentIndex() == 0
        self.accept()
