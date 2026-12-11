"""The Alat PDF page: a queue of documents on the left, output settings on the right.

Only widgets live here. Every conversion, merge and squeeze goes through
``app.pdf_tools.worker``, so the window keeps painting while LibreOffice works.
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from app.pdf_tools import service
from app.pdf_tools.worker import PdfJobWorker
from app.ui import message_dialog, theme
from app.ui.call_chip import CallChip

ASSETS = Path(__file__).resolve().parents[2] / "assets"

FILE_FILTER = (
    "Semua yang didukung (*.pdf *.png *.jpg *.jpeg *.docx *.pptx);;"
    "Dokumen PDF (*.pdf);;Gambar (*.png *.jpg *.jpeg);;Word atau PowerPoint (*.docx *.pptx)"
)

MODE_TEXT = {
    service.MODE_MERGE: (
        "Gabung jadi satu PDF",
        "Semua file di antrean dikonversi bila perlu, lalu digabung menjadi satu dokumen berurutan.",
    ),
    service.MODE_EACH: (
        "Konversi masing-masing",
        "Format non-PDF diubah ke PDF, tapi tetap menjadi file yang terpisah.",
    ),
}

RUN_TEXT = {
    service.MODE_MERGE: "GABUNG & KOMPRES",
    service.MODE_EACH: "KONVERSI & KOMPRES",
}

TYPE_BADGES = {
    ".pdf": ("PDF", "pdfTypePdf"),
    ".docx": ("DOCX", "pdfTypeOffice"),
    ".pptx": ("PPTX", "pdfTypeOffice"),
    ".png": ("PNG", "pdfTypeImage"),
    ".jpg": ("JPG", "pdfTypeImage"),
    ".jpeg": ("JPG", "pdfTypeImage"),
}

# The engine's step labels open with a fixed verb; the chip shows that verb as
# its stage name and the remainder (usually a file name) as the argument.
# "Menekan ukuran ke " must be tested before "Menekan ukuran ".
STEP_STAGES = (
    ("Mengonversi ", "Konversi"),
    ("Membaca ", "Membaca"),
    ("Menekan ukuran ke ", "Kompresi"),
    ("Menekan ukuran ", "Kompresi"),
    ("Menggabung ", "Gabung"),
)


def _split_step(label: str) -> tuple[str, str]:
    for prefix, stage in STEP_STAGES:
        if label.startswith(prefix):
            return stage, label[len(prefix):]
    return "Memproses", label


def _brief_error(message: str) -> str:
    text = message.strip().splitlines()[0]
    head, sep, _ = text.partition(". ")
    brief = head + ("." if sep else "")
    return brief if len(brief) <= 80 else brief[:77].rstrip() + "…"


def _glyph(icon_name: str, color: str, size: int) -> QLabel:
    label = QLabel()
    label.setFixedSize(size, size)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    theme.paint_svg_glyph(label, str(ASSETS / icon_name), color, size)
    return label


def _heading(text: str, icon_name: str) -> tuple[QHBoxLayout, QLabel]:
    """The caption row every block on this page opens with.

    The glyph is muted on purpose: accent already means the choice you made and
    the button that runs it, so a section label may not spend the same colour.
    """
    row = QHBoxLayout()
    row.setSpacing(theme.SPACING["s_inline"])
    row.setContentsMargins(0, 0, 0, 0)
    row.addWidget(_glyph(icon_name, "${muted}", 16))
    label = QLabel(text)
    label.setObjectName("pdfHeading")
    row.addWidget(label)
    row.addStretch()
    return row, label


class FileQueue(QListWidget):
    """The queue: dragging a row reorders it, dragging files in from outside adds them."""

    paths_dropped = pyqtSignal(list)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("pdfQueue")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setIconSize(QSize(0, 0))
        self.setSpacing(4)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.toLocalFile()]
            if paths:
                self.paths_dropped.emit(paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)


class ModeRow(QFrame):
    """One output mode: the mockup's ring and its title.

    The story that used to sit under the title is the row's tooltip now -- a
    choice the user reads once does not need two lines of grey on the page.

    A QPushButton cannot be used as the container here: it sizes itself from its
    text and would clip the title it holds.
    """

    clicked = pyqtSignal()

    def __init__(self, mode_key: str, title: str, description: str, parent=None) -> None:
        super().__init__(parent)
        self.mode_key = mode_key
        self.setObjectName("pdfModeRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(description)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACING["s_inner"])

        self.ring = QFrame()
        self.ring.setObjectName("pdfModeRing")
        # Qt needs the radius to be exactly half the box for a true circle, and
        # the ladder only has rungs: 24 and 12 land on r_lg and r_sm.
        self.ring.setFixedSize(24, 24)
        ring_layout = QVBoxLayout(self.ring)
        ring_layout.setContentsMargins(0, 0, 0, 0)
        self.dot = QFrame()
        self.dot.setObjectName("pdfModeDot")
        self.dot.setFixedSize(12, 12)
        ring_layout.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.ring, 0, Qt.AlignmentFlag.AlignVCenter)

        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(2)
        self.title = QLabel(title)
        self.title.setObjectName("pdfModeTitle")
        self.desc = QLabel(description)
        self.desc.setObjectName("pdfModeDesc")
        self.desc.setWordWrap(True)
        # Kept on the row so the sentence stays one string in MODE_TEXT; hidden
        # because the tooltip is where it lives now.
        self.desc.setVisible(False)
        text.addWidget(self.title)
        text.addWidget(self.desc)
        layout.addLayout(text, 1)

        self.setChecked(False)

    def isChecked(self) -> bool:
        return bool(self.property("checked"))

    def setChecked(self, checked: bool) -> None:
        for widget in (self, self.ring, self.dot):
            widget.setProperty("checked", bool(checked))
        theme.repolish(self)

    def click(self) -> None:
        self.clicked.emit()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class PdfToolsPanel(QWidget):
    """View for the Alat PDF page, plus the thread that runs the job it starts."""

    settings_changed = pyqtSignal(str, float)

    def __init__(
        self,
        initial_mode: str = service.MODE_MERGE,
        initial_target_mb: float = service.DEFAULT_TARGET_MB,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._worker: PdfJobWorker | None = None
        self._items: list[service.QueueItem] = []
        self._mode = service.MODE_MERGE

        columns = QHBoxLayout(self)
        columns.setSpacing(theme.SPACING["s_gap"])
        columns.setContentsMargins(0, 0, 0, 0)
        # The band invites a drop, so the page has to catch one wherever it
        # lands: only widgets with acceptDrops receive the event at all.
        self.setAcceptDrops(True)

        left = QVBoxLayout()
        left.setSpacing(theme.SPACING["s_gap"])
        left.addWidget(self._build_dropzone())
        # Top-aligned so an empty queue stays a slim band instead of growing to
        # whatever height the column has left over.
        left.addWidget(self._build_queue(), 1, Qt.AlignmentFlag.AlignTop)
        columns.addLayout(left, 2)

        right = QVBoxLayout()
        right.setSpacing(theme.SPACING["s_gap"])
        # Aligned to the top on purpose: a QFrame would otherwise stretch to the
        # queue's full height and leave a third of the card empty.
        right.addWidget(self._build_settings(), 0, Qt.AlignmentFlag.AlignTop)
        right.addStretch()
        columns.addLayout(right, 0)

        self.set_mode(initial_mode, notify=False)
        self.set_target_mb(initial_target_mb, notify=False)

    # --- the blocks --------------------------------------------------------------

    def _build_dropzone(self) -> QFrame:
        """One row that invites a drop, not a stage for one.

        A QPushButton sizes itself from its text and ignores the labels laid out
        inside it, so the band is one of the clickable frames the task rows
        already use.
        """
        zone = QFrame()
        zone.setObjectName("pdfDropzone")
        zone.setCursor(Qt.CursorShape.PointingHandCursor)
        # The page, not the band, is what receives a drag that lands on it.
        zone.setAcceptDrops(False)
        zone.mousePressEvent = lambda event: self._browse()
        zone.setToolTip(
            "Seret file ke baris ini, atau klik untuk menelusuri. "
            f"Mendukung PDF, DOCX, PPTX, JPG, PNG "
            f"(maks {service.format_size(service.MAX_FILE_BYTES)}/file)."
        )
        layout = QHBoxLayout(zone)
        layout.setContentsMargins(*(theme.SPACING["s_block"], theme.SPACING["s_inner"]) * 2)
        layout.setSpacing(theme.SPACING["s_inner"])

        badge = QFrame()
        badge.setObjectName("pdfDropBadge")
        badge.setFixedSize(36, 36)
        badge_layout = QVBoxLayout(badge)
        badge_layout.setContentsMargins(0, 0, 0, 0)
        badge_layout.addWidget(_glyph("upload-file.svg", "${accent}", 18), 0, Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)

        text = QVBoxLayout()
        text.setSpacing(1)
        title = QLabel("Tarik & lepas file di sini")
        title.setObjectName("pdfDropTitle")
        text.addWidget(title)

        hint = QLabel('atau <span style="color: ${accent};">Telusuri dari komputer</span>')
        hint.setObjectName("pdfDropHint")
        theme.paint_rich_text(hint, hint.text())
        text.addWidget(hint)
        layout.addLayout(text, 1)
        return zone

    def _build_queue(self) -> QFrame:
        card = QFrame()
        card.setObjectName("pdfQueueCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACING["s_inline"])

        heading, self.queue_title = _heading("ANTREAN FILE", "bullet-list.svg")
        layout.addLayout(heading)

        self.notice = QLabel()
        self.notice.setObjectName("pdfNotice")
        self.notice.setWordWrap(True)
        self.notice.setVisible(False)
        layout.addWidget(self.notice)

        self.queue = FileQueue()
        self.queue.paths_dropped.connect(self.add_paths)
        # rowsMoved is the model's own signal: it fires for a hand-dragged row and
        # for anything else that rearranges the list, which indexesMoved does not.
        self.queue.model().rowsMoved.connect(lambda *args: self._remember_order())
        # _refresh_count sizes the list to its rows, so a scrollbar would only
        # ever mean the queue was being cut off.
        self.queue.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.queue, 1)

        self.empty_hint = QLabel("Belum ada file. Tarik file ke area di atas untuk memulai.")
        self.empty_hint.setObjectName("pdfQueueEmpty")
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # Deliberately inert: the band above is the only target on this card, and a
        # label that spans the whole column would otherwise open a file dialog
        # whenever the pointer lands near it.
        layout.addWidget(self.empty_hint)

        self._refresh_count()
        return card

    def _build_settings(self) -> QFrame:
        card = QFrame()
        card.setObjectName("pdfCard")
        theme.elevate(card)
        card.setFixedWidth(340)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(*(theme.SPACING["s_gap"],) * 4)
        layout.setSpacing(theme.SPACING["s_block"])

        layout.addLayout(_heading("PENGATURAN OUTPUT", "vertical-slider-square.svg")[0])

        # Each mode is one line now: the ring marks the choice and the row's
        # tooltip holds the sentence that used to sit under it.
        self.mode_box = QFrame()
        self.mode_box.setObjectName("pdfModeBox")
        mode_layout = QVBoxLayout(self.mode_box)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        mode_layout.setSpacing(theme.SPACING["s_inner"])
        self.mode_rows: dict[str, ModeRow] = {}
        for index, (mode_key, (label, description)) in enumerate(MODE_TEXT.items()):
            if index:
                divider = QFrame()
                divider.setObjectName("todayDivider")
                divider.setFixedHeight(1)
                mode_layout.addWidget(divider)
            row = ModeRow(mode_key, label, description)
            row.clicked.connect(lambda key=mode_key: self.set_mode(key))
            self.mode_rows[mode_key] = row
            mode_layout.addWidget(row)
        layout.addWidget(self.mode_box)

        self.target_box = QFrame()
        self.target_box.setObjectName("pdfTargetBox")
        target_layout = QVBoxLayout(self.target_box)
        target_layout.setContentsMargins(*(theme.SPACING["s_inner"],) * 4)
        target_layout.setSpacing(theme.SPACING["s_inline"])

        head = QHBoxLayout()
        head.setSpacing(theme.SPACING["s_inline"])
        head.addWidget(_glyph("archive-box.svg", "${muted}", 16))
        caption = QLabel("Target Ukuran")
        caption.setObjectName("pdfTargetLabel")
        head.addWidget(caption)
        head.addStretch()
        self.target_value = QLabel()
        self.target_value.setObjectName("pdfTargetValue")
        head.addWidget(self.target_value)
        target_layout.addLayout(head)

        # Counting tenths of a megabyte lets 0.5–10.0 at step 0.1 be a plain
        # integer QSlider rather than a spin box the mockup never asked for.
        self.target_slider = QSlider(Qt.Orientation.Horizontal)
        self.target_slider.setObjectName("travelSlider")
        self.target_slider.setRange(int(service.MIN_TARGET_MB * 10), int(service.MAX_TARGET_MB * 10))
        self.target_slider.setSingleStep(1)
        self.target_slider.valueChanged.connect(self._slider_moved)
        target_layout.addWidget(self.target_slider)

        ends = QHBoxLayout()
        low = QLabel("KOMPRESI MAKS")
        low.setObjectName("pdfTargetEnds")
        high = QLabel("KUALITAS ASLI")
        high.setObjectName("pdfTargetEnds")
        ends.addWidget(low)
        ends.addStretch()
        ends.addWidget(high)
        target_layout.addLayout(ends)
        layout.addWidget(self.target_box)

        self.run_button = QPushButton()
        self.run_button.setObjectName("primary")
        self.run_button.setMinimumHeight(44)
        # The one promise this page makes about the user's files: it is a tooltip,
        # not a caption under the button.
        self.run_button.setToolTip(
            "Pemrosesan dilakukan secara lokal. Tidak ada data yang dikirim ke internet."
        )
        run_layout = QHBoxLayout(self.run_button)
        run_layout.setContentsMargins(0, 0, 0, 0)
        run_layout.setSpacing(theme.SPACING["s_inline"])
        run_layout.addStretch(1)
        run_layout.addWidget(_glyph("archive-box.svg", "${ink}", 18))
        self.run_label = QLabel(RUN_TEXT[service.MODE_MERGE])
        self.run_label.setObjectName("pdfRunText")
        run_layout.addWidget(self.run_label)
        run_layout.addStretch(1)
        self.run_button.clicked.connect(self._start_job)
        layout.addWidget(self.run_button)

        self.pdf_call_chip = CallChip(
            self,
            height=36,
            progress_color=theme.active().accent or "#D6BE96",
            on_retry=self._start_job,
        )
        theme.remember(
            self.pdf_call_chip,
            lambda chip: chip.set_accent_color(theme.active().accent or "#D6BE96"),
        )
        self.pdf_call_chip.hide()
        layout.addWidget(self.pdf_call_chip)
        return card

    # --- the queue ---------------------------------------------------------------

    @property
    def paths(self) -> list[Path]:
        """Queue order, which is also the page order the merge will use."""
        return [item.path for item in self._items]

    def add_paths(self, raw_paths: list) -> int:
        """Accept what the queue can use and say out loud what it refused."""
        items = service.inspect_paths(raw_paths)
        accepted = [item for item in items if not item.error]
        refused = [item for item in items if item.error]
        for item in accepted:
            self._append_row(item)
        self._refresh_count()
        if refused:
            self._show_notice("\n".join(item.error for item in refused))
        else:
            self._show_notice("")
        return len(accepted)

    def _append_row(self, item: service.QueueItem) -> None:
        self._items.append(item)
        row, remove = self._file_row(item)
        list_item = QListWidgetItem()
        list_item.setSizeHint(row.sizeHint())
        list_item.setData(Qt.ItemDataRole.UserRole, str(item.path))
        self.queue.addItem(list_item)
        self.queue.setItemWidget(list_item, row)
        remove.clicked.connect(lambda checked=False, target=list_item: self._remove_row(target))

    def _file_row(self, item: service.QueueItem) -> tuple[QFrame, QPushButton]:
        row = QFrame()
        row.setObjectName("pdfFileRow")
        row.setCursor(Qt.CursorShape.OpenHandCursor)
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(theme.SPACING["s_inner"], 8, 8, theme.SPACING["s_inner"])
        layout.setSpacing(theme.SPACING["s_inner"])

        layout.addWidget(_glyph("one-finger-drag-vertical.svg", "${disabled}", 14), 0,
                         Qt.AlignmentFlag.AlignVCenter)

        badge_text, badge_style = TYPE_BADGES[item.suffix]
        tile = QFrame()
        tile.setObjectName("pdfTypeTile")
        tile.setFixedSize(32, 32)
        tile_layout = QVBoxLayout(tile)
        tile_layout.setContentsMargins(0, 0, 0, 0)
        tag = QLabel(badge_text)
        tag.setObjectName(badge_style)
        tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tile_layout.addWidget(tag)
        layout.addWidget(tile, 0, Qt.AlignmentFlag.AlignVCenter)

        text = QVBoxLayout()
        text.setSpacing(1)
        name = QLabel(item.path.name)
        name.setObjectName("pdfFileName")
        name.setToolTip(str(item.path))
        text.addWidget(name)

        meta = QHBoxLayout()
        meta.setSpacing(6)
        size = QLabel(service.format_size(item.size_bytes))
        size.setObjectName("pdfFileMeta")
        meta.addWidget(size)
        if item.needs_conversion:
            todo = QLabel("Akan dikonversi ke PDF")
            todo.setObjectName("pdfFileTodo")
            meta.addWidget(todo)
        meta.addStretch()
        text.addLayout(meta)
        layout.addLayout(text, 1)

        remove = QPushButton("✕")
        remove.setObjectName("pdfFileRemove")
        remove.setToolTip("Keluarkan dari antrean")
        remove.setFixedSize(24, 24)
        layout.addWidget(remove, 0, Qt.AlignmentFlag.AlignVCenter)
        return row, remove

    def _remove_row(self, list_item: QListWidgetItem) -> None:
        row = self.queue.row(list_item)
        if row < 0:
            return
        self.queue.takeItem(row)
        self._remember_order()

    def _remember_order(self) -> None:
        """Follow whatever the list settled on: it is the only order that matters."""
        by_path = {str(item.path): item for item in self._items}
        listed = [
            self.queue.item(row).data(Qt.ItemDataRole.UserRole) for row in range(self.queue.count())
        ]
        self._items = [by_path[str(path)] for path in listed if str(path) in by_path]
        self._refresh_count()

    def _refresh_count(self) -> None:
        self.queue_title.setText(f"ANTREAN FILE ({len(self._items)})")
        empty = not self._items
        self.empty_hint.setVisible(empty)
        self.queue.setVisible(not empty)
        # The list grows with its rows rather than scrolling inside a fixed box:
        # an order you have to scroll to read is the one thing the queue cannot
        # afford, since that order is the page order of the merge.
        rows = self.queue.count()
        # A row costs its own hint plus the list's spacing on both sides; summing
        # the hints alone saws the last row in half.
        needed = sum(self.queue.sizeHintForRow(row) + 2 * self.queue.spacing()
                     for row in range(rows))
        needed += 2 * self.queue.frameWidth()
        # The floor only has to look like a place to drop: two rows of air, not a
        # column of it, so a short queue does not leave a tray of nothing below.
        self.queue.setFixedHeight(max(112, needed))

    def _show_notice(self, text: str) -> None:
        self.notice.setText(text)
        self.notice.setVisible(bool(text))

    # --- the drop band -----------------------------------------------------------

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.toLocalFile()]
        if paths:
            self.add_paths(paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    # --- the settings ------------------------------------------------------------

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def target_mb(self) -> float:
        return self.target_slider.value() / 10

    def set_mode(self, mode: str, notify: bool = True) -> None:
        self._mode = mode if mode in MODE_TEXT else service.MODE_MERGE
        for key, row in self.mode_rows.items():
            row.setChecked(key == self._mode)
        self.run_label.setText(RUN_TEXT[self._mode])
        if notify:
            self.settings_changed.emit(self._mode, self.target_mb)

    def set_target_mb(self, value: float, notify: bool = True) -> None:
        # The slider is moved silently: a programmatic change would otherwise
        # read as a drag and write both keys back to .env on every start-up.
        self.target_slider.blockSignals(True)
        self.target_slider.setValue(int(round(float(value) * 10)))
        self.target_slider.blockSignals(False)
        self._show_target(self.target_slider.value())
        if notify:
            self.settings_changed.emit(self.mode, self.target_mb)

    def _show_target(self, tenths: int) -> None:
        self.target_value.setText(f"< {tenths / 10:.1f} MB")

    def _slider_moved(self, tenths: int) -> None:
        self._show_target(tenths)
        self.settings_changed.emit(self.mode, self.target_mb)

    # --- the job -----------------------------------------------------------------

    @property
    def worker(self) -> PdfJobWorker | None:
        return self._worker

    @property
    def is_busy(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def _browse(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Pilih file untuk diproses", self._suggested_folder(), FILE_FILTER
        )
        if files:
            self.add_paths(files)

    def _suggested_folder(self) -> str:
        if self._items:
            return str(self._items[0].path.parent)
        return str(Path.home())

    def _choose_output(self) -> Path | None:
        """Ask where the result goes: one file for the merge, a folder for the rest."""
        if self.mode == service.MODE_MERGE:
            stem = self._items[0].path.stem if self._items else "nudo"
            suggested = Path(self._suggested_folder()) / f"{stem} (gabungan).pdf"
            chosen, _ = QFileDialog.getSaveFileName(
                self, "Simpan hasil gabungan", str(suggested), "Dokumen PDF (*.pdf)"
            )
            return Path(chosen) if chosen else None
        chosen = QFileDialog.getExistingDirectory(self, "Pilih folder tujuan", self._suggested_folder())
        return Path(chosen) if chosen else None

    def _start_job(self) -> None:
        if self.is_busy:
            return
        if not self._items:
            self._show_notice("Antrean masih kosong. Tarik file ke area di atas dulu.")
            return
        output = self._choose_output()
        if output is None:
            return
        self._show_notice("")
        self.pdf_call_chip.show()
        self.pdf_call_chip.set_status(
            "running",
            name="Memproses",
            argument=self._items[0].path.name,
            expected_ms=2500,
            reset_timer=True,
        )
        self._set_busy(True)
        self._worker = PdfJobWorker(self.paths, self.mode, self.target_mb, output, self)
        self._worker.progress.connect(self._report_progress)
        self._worker.finished_result.connect(self._job_finished)
        self._worker.start()

    def _set_busy(self, busy: bool) -> None:
        for widget in (self.run_button, self.mode_box, self.target_slider, self.queue):
            widget.setEnabled(not busy)

    def _report_progress(self, done: int, total: int, label: str) -> None:
        stage, detail = _split_step(label)
        self.pdf_call_chip.set_step(stage, f"{detail} ({done}/{total})")

    def _job_finished(self, result, error: str, category: str) -> None:
        self._worker = None
        self._set_busy(False)
        if error:
            self.pdf_call_chip.set_status("error", name="Gagal", argument=_brief_error(error))
            message_dialog.warn(self, category or "Alat PDF", error)
            return
        self._show_notice("")
        self.pdf_call_chip.set_status("done", name="Selesai", argument=self._summary(result))

    def _summary(self, result: service.JobResult) -> str:
        if not result.outputs:
            return "Tidak ada hasil."
        if self.mode == service.MODE_EACH:
            total = sum(path.stat().st_size for path in result.outputs if path.exists())
            return f"{len(result.outputs)} file · {service.format_size(total)}"
        output = result.outputs[0]
        size = service.format_size(output.stat().st_size) if output.exists() else "?"
        if result.target_met:
            return f"{output.name} · {size}"
        return f"{output.name} · {size} · target tidak tercapai"
