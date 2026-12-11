"""UI tests for the Alat PDF page: the queue's rows, the refusals, and the job state.

Nothing here talks to LibreOffice or writes outside ``tmp_path``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QUrl
from PyQt6.QtGui import QDropEvent, QMouseEvent
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

from app.config import LOCAL_LLM_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY, PDF_MODE_KEY, PDF_TARGET_KEY
from app.pdf_tools import service
from app.ui import pdf_tools_page, theme
from app.ui.pdf_tools_page import PdfToolsPanel
from app.ui.main_window import build_application
from tests.test_pdf_tools import make_pdf, make_photo

LLM_ENV_KEYS = (LOCAL_LLM_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY)


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_env():
    """A window built here must not hand provider keys to the next Qt test file."""
    saved = {key: os.environ.get(key) for key in LLM_ENV_KEYS + (PDF_MODE_KEY, PDF_TARGET_KEY)}
    for key in LLM_ENV_KEYS + (PDF_MODE_KEY, PDF_TARGET_KEY):
        os.environ.pop(key, None)
    yield
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@pytest.fixture()
def panel(qapp, tmp_path, monkeypatch):
    """A live panel, reached through the real window so the theme is applied."""
    monkeypatch.setattr("app.ui.main_window.update_env_value", lambda *args, **kwargs: None)
    _, window = build_application(tmp_path / "pdf_ui.sqlite3")
    window.show()
    window._select_page(4)
    qapp.processEvents()
    yield window.pdf_panel
    window.close()
    qapp.processEvents()
    sip.delete(window)


def row_at(panel: PdfToolsPanel, index: int):
    return panel.queue.itemWidget(panel.queue.item(index))


def row_text(row) -> str:
    return " ".join(label.text() for label in row.findChildren(QLabel))


def remove_button(row) -> QPushButton:
    return next(button for button in row.findChildren(QPushButton) if button.objectName() == "pdfFileRemove")


_WARNINGS: list[tuple[str, str]] = []


@pytest.fixture(autouse=True)
def _no_modal_dialogs(monkeypatch):
    """Message dialogs are modal; a test collects their text instead of showing one."""
    _WARNINGS.clear()
    monkeypatch.setattr(
        pdf_tools_page.message_dialog,
        "warn",
        lambda parent, title, message: _WARNINGS.append((title, message)),
    )
    yield
    _WARNINGS.clear()


# --- where the page lives -------------------------------------------------------


def test_alat_pdf_is_the_last_row_of_the_working_nav(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("app.ui.main_window.update_env_value", lambda *args, **kwargs: None)
    _, window = build_application(tmp_path / "pdf_nav.sqlite3")
    try:
        assert [button.text() for button in window.nav_buttons] == [
            "Hari ini",
            "Jadwal mingguan",
            "Tugas",
            "Catatan Kilat",
            "Alat PDF",
        ]
        window._select_page(4)
        assert window.pages.currentWidget().findChildren(PdfToolsPanel) == [window.pdf_panel]
    finally:
        window.close()
        qapp.processEvents()
        sip.delete(window)


# --- the queue ------------------------------------------------------------------


def test_rows_show_name_size_and_the_conversion_promise(panel):
    pdf = make_pdf(Path(panel._suggested_folder()) / "cover.pdf", pages=2)
    photo = make_photo(Path(pdf.parent) / "scan.jpg")

    assert panel.add_paths([pdf, photo]) == 2

    assert panel.queue_title.text() == "ANTREAN FILE (2)"
    assert "cover" in row_text(row_at(panel, 0))
    assert service.format_size(pdf.stat().st_size) in row_text(row_at(panel, 0))
    assert "Akan dikonversi ke PDF" not in row_text(row_at(panel, 0))
    assert "Akan dikonversi ke PDF" in row_text(row_at(panel, 1))
    assert panel.empty_hint.isVisible() is False


def test_an_unsupported_file_is_refused_without_reaching_the_queue(panel, tmp_path, monkeypatch):
    monkeypatch.setattr(service, "MAX_FILE_BYTES", 1024)
    text = tmp_path / "catatan.txt"
    text.write_text("bukan dokumen", encoding="utf-8")
    huge = tmp_path / "kebesaran.pdf"
    huge.write_bytes(b"%PDF-1.4\n" + b"0" * 4096)

    assert panel.add_paths([text, huge]) == 0

    assert panel.paths == []
    assert panel.notice.isVisible() is True
    assert "tidak didukung" in panel.notice.text()
    assert "melewati batas" in panel.notice.text()


def test_a_drop_of_files_lands_in_the_queue(panel):
    pdf = make_pdf(Path(panel._suggested_folder()) / "hasil.pdf")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(pdf))])
    centre = panel.queue.viewport().rect().center()
    event = QDropEvent(
        QPointF(centre.x(), centre.y()),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )

    panel.queue.dropEvent(event)
    QApplication.processEvents()

    assert panel.paths == [pdf]


def test_a_drop_anywhere_on_the_page_reaches_the_queue(panel):
    pdf = make_pdf(Path(panel._suggested_folder()) / "sampul.pdf")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(pdf))])
    event = QDropEvent(
        QPointF(10, 10),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )

    assert panel.acceptDrops()
    panel.dropEvent(event)
    QApplication.processEvents()

    assert panel.paths == [pdf]


def test_the_empty_queue_stays_a_slim_band(panel):
    assert panel.empty_hint.isVisible()
    assert not panel.queue.isVisible()
    assert panel.empty_hint.height() < 160


def test_the_empty_queue_line_is_not_a_second_target(panel):
    """Only the band above opens a dialog; the line spans the whole column, so a
    click handler on it would turn dead space into a trap."""
    assert "mousePressEvent" not in panel.empty_hint.__dict__
    assert panel.empty_hint.cursor().shape() != Qt.CursorShape.PointingHandCursor
    assert "klik" not in panel.empty_hint.text()


def test_an_office_file_is_refused_before_it_reaches_the_save_dialog(panel, tmp_path, monkeypatch):
    monkeypatch.setattr(service, "find_soffice", lambda: None)
    docx = tmp_path / "makalah.docx"
    docx.write_bytes(b"not really a docx")

    panel.add_paths([docx])

    assert panel.paths == []
    assert "LibreOffice" in panel.notice.text()


def test_the_remove_button_takes_the_row_out_of_the_merge_order(panel, tmp_path):
    first = make_pdf(tmp_path / "satu.pdf")
    second = make_pdf(tmp_path / "dua.pdf")
    third = make_pdf(tmp_path / "tiga.pdf")
    panel.add_paths([first, second, third])

    remove_button(row_at(panel, 1)).click()

    assert panel.paths == [first, third]
    assert panel.queue.count() == 2
    assert panel.queue_title.text() == "ANTREAN FILE (2)"


def test_dragging_a_row_up_changes_the_order_the_merge_will_use(panel, tmp_path):
    first = make_pdf(tmp_path / "satu.pdf")
    second = make_pdf(tmp_path / "dua.pdf")
    panel.add_paths([first, second])

    model = panel.queue.model()
    parent = model.index(0, 0).parent()
    # Destination 2 is "below the last row": a downward move counts the rows it
    # is lifting out from, so row 0 has to be asked for twice as far down as it looks.
    model.moveRow(parent, 0, parent, 2)

    assert panel.queue.item(0).data(Qt.ItemDataRole.UserRole) == str(second)
    assert panel.paths == [second, first]


# --- output settings -------------------------------------------------------------


def test_the_target_slider_reads_megabytes_out_of_tenths(panel):
    seen: list[tuple[str, float]] = []
    panel.settings_changed.connect(lambda mode, target: seen.append((mode, target)))

    panel.target_slider.setValue(34)

    assert panel.target_value.text() == "< 3.4 MB"
    assert panel.target_mb == pytest.approx(3.4)
    assert seen == [(service.MODE_MERGE, 3.4)]


def test_the_action_button_names_whatever_the_mode_will_do(panel):
    assert panel.run_label.text() == "GABUNG & KOMPRES"

    panel.mode_rows[service.MODE_EACH].click()

    assert panel.mode == service.MODE_EACH
    assert panel.run_label.text() == "KONVERSI & KOMPRES"
    assert panel.mode_rows[service.MODE_EACH].isChecked()
    assert not panel.mode_rows[service.MODE_MERGE].isChecked()
    assert "terpisah" in panel.mode_rows[service.MODE_EACH].desc.text()


def test_every_mode_row_shows_its_own_story(panel):
    assert panel.mode_rows[service.MODE_MERGE].title.text() == "Gabung jadi satu PDF"
    assert "berurutan" in panel.mode_rows[service.MODE_MERGE].desc.text()
    assert panel.mode_rows[service.MODE_EACH].title.text() == "Konversi masing-masing"


def test_the_page_reopens_where_it_was_left(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("app.ui.main_window.update_env_value", lambda *args, **kwargs: None)
    os.environ[PDF_MODE_KEY] = service.MODE_EACH
    os.environ[PDF_TARGET_KEY] = "6.5"
    _, window = build_application(tmp_path / "pdf_env.sqlite3")
    try:
        assert window.pdf_panel.mode == service.MODE_EACH
        assert window.pdf_panel.target_mb == pytest.approx(6.5)
    finally:
        window.close()
        qapp.processEvents()
        sip.delete(window)


def test_reopening_at_the_slider_minimum_shows_the_target_and_writes_no_env(qapp, tmp_path, monkeypatch):
    written: list[tuple[str, str]] = []
    monkeypatch.setattr("app.ui.main_window.update_env_value", lambda *args: written.append(args))
    os.environ[PDF_MODE_KEY] = service.MODE_MERGE
    os.environ[PDF_TARGET_KEY] = "0.5"
    _, window = build_application(tmp_path / "pdf_env_min.sqlite3")
    try:
        # The slider already sits on 0.5, so moving it there changes nothing and
        # the chip would stay blank unless it is written directly.
        assert window.pdf_panel.target_value.text() == "< 0.5 MB"
        assert not any(key in (PDF_MODE_KEY, PDF_TARGET_KEY) for key, _ in written)
    finally:
        window.close()
        qapp.processEvents()
        sip.delete(window)


# --- the job ---------------------------------------------------------------------


class FakeWorker:
    """Stands in for PdfJobWorker so a test can drive the two finish paths itself."""

    instances: list["FakeWorker"] = []

    def __init__(self, paths, mode, target_mb, output, parent=None) -> None:
        self.paths = list(paths)
        self.mode = mode
        self.target_mb = target_mb
        self.output = Path(output)
        self.progress = _Signal()
        self.finished_result = _Signal()
        self._running = False
        FakeWorker.instances.append(self)

    def start(self) -> None:
        self._running = True

    def isRunning(self) -> bool:
        return self._running

    # closeEvent calls these on any worker still running; without them the
    # AttributeError inside the Qt virtual aborts the whole test process.
    def requestInterruption(self) -> None:
        self._running = False

    def wait(self, msecs: int | None = None) -> bool:
        return True

    def succeed(self, result) -> None:
        self._running = False
        self.finished_result.emit(result, "", "")

    def fail(self, message: str, category: str) -> None:
        self._running = False
        self.finished_result.emit(None, message, category)


class _Signal:
    def __init__(self) -> None:
        self.slots: list = []

    def connect(self, slot) -> None:
        self.slots.append(slot)

    def emit(self, *args) -> None:
        for slot in self.slots:
            slot(*args)


@pytest.fixture()
def fake_workers(monkeypatch):
    FakeWorker.instances.clear()
    monkeypatch.setattr(pdf_tools_page, "PdfJobWorker", FakeWorker)
    return FakeWorker.instances


def test_an_empty_queue_is_answered_without_starting_a_thread(panel, fake_workers):
    panel._start_job()

    assert fake_workers == []
    assert panel.notice.isVisible() is True
    assert "kosong" in panel.notice.text()


def test_a_running_job_locks_the_page_then_reports_the_file(panel, fake_workers, tmp_path):
    pdf = make_pdf(tmp_path / "cover.pdf")
    panel.add_paths([pdf])
    target = tmp_path / "hasil.pdf"
    panel._choose_output = lambda: target

    panel._start_job()

    assert panel.is_busy is True
    assert panel.run_button.isEnabled() is False
    assert panel.queue.isEnabled() is False
    assert fake_workers[0].paths == [pdf]

    worker = fake_workers[0]
    chip = panel.pdf_call_chip
    assert chip.isVisible() is True
    assert chip._status == "running"
    assert chip._name == "Memproses"
    assert chip._argument == "cover.pdf"

    worker.progress.emit(1, 5, "Membaca cover.pdf")
    assert chip._name == "Membaca"
    assert chip._argument == "cover.pdf (1/5)"
    worker.progress.emit(2, 5, "Menggabung 1 dokumen")
    assert chip._name == "Gabung"
    assert chip._argument == "1 dokumen (2/5)"

    worker.succeed(service.JobResult((target,), True, 0))

    assert panel.is_busy is False
    assert panel.run_button.isEnabled() is True
    assert chip._status == "done"
    assert chip._name == "Selesai"
    assert target.name in chip._argument


def test_a_cancelled_choice_starts_nothing(panel, fake_workers, tmp_path):
    panel.add_paths([make_pdf(tmp_path / "cover.pdf")])
    panel._choose_output = lambda: None

    panel._start_job()

    assert fake_workers == []
    assert panel.is_busy is False


def test_a_failed_job_shows_the_reason_the_backend_gave(panel, fake_workers, tmp_path):
    panel.add_paths([make_pdf(tmp_path / "cover.pdf")])
    panel._choose_output = lambda: tmp_path / "hasil.pdf"

    panel._start_job()
    fake_workers[0].fail(service.SOFFICE_MISSING_MESSAGE, "LibreOffice")

    assert _WARNINGS and _WARNINGS[0][0] == "LibreOffice"
    assert "LibreOffice" in _WARNINGS[0][1]
    assert panel.is_busy is False
    chip = panel.pdf_call_chip
    assert chip._status == "error"
    assert chip._name == "Gagal"
    assert "LibreOffice" in chip._argument


def test_the_chip_stays_hidden_until_a_job_runs(panel):
    assert panel.pdf_call_chip.isVisible() is False


def test_clicking_a_failed_chip_runs_the_same_job_again(panel, fake_workers, tmp_path):
    panel.add_paths([make_pdf(tmp_path / "cover.pdf")])
    panel._choose_output = lambda: tmp_path / "hasil.pdf"

    panel._start_job()
    fake_workers[0].fail("Gagal membaca dokumen.", "PDF")
    chip = panel.pdf_call_chip
    QApplication.processEvents()

    centre = QPointF(chip.width() / 2, chip.height() / 2)
    chip.mousePressEvent(QMouseEvent(
        QEvent.Type.MouseButtonPress, centre,
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    ))
    chip.mouseReleaseEvent(QMouseEvent(
        QEvent.Type.MouseButtonRelease, centre,
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    ))

    assert len(fake_workers) == 2
    assert chip._status == "running"


def test_a_missed_target_is_admitted_in_the_chip(panel, fake_workers, tmp_path):
    output = tmp_path / "hasil.pdf"
    output.write_bytes(b"%PDF-1.4")
    panel.add_paths([make_pdf(tmp_path / "cover.pdf")])
    panel._choose_output = lambda: output
    panel.set_target_mb(0.5, notify=False)

    panel._start_job()
    fake_workers[0].succeed(service.JobResult((output,), False, 1))

    assert "tidak tercapai" in panel.pdf_call_chip._argument


# --- the real thread ---------------------------------------------------------------


def test_the_real_worker_merges_without_freezing_the_page(qapp, panel, tmp_path):
    first = make_pdf(tmp_path / "satu.pdf")
    second = make_pdf(tmp_path / "dua.pdf")
    panel.add_paths([first, second])
    output = tmp_path / "gabung.pdf"
    panel._choose_output = lambda: output

    panel._start_job()
    worker = panel.worker
    assert worker is not None and worker.isRunning()
    assert panel.run_button.isEnabled() is False
    # The thread is busy while the page still answers, which is the whole point
    # of keeping the work off the UI thread.
    qapp.processEvents()
    assert panel.queue.isEnabled() is False

    assert worker.wait(10000)
    for _ in range(50):
        qapp.processEvents()
        if panel.pdf_call_chip._status == "done":
            break

    assert panel.is_busy is False
    assert output.exists()
    assert panel.pdf_call_chip._status == "done"
    assert output.name in panel.pdf_call_chip._argument
    assert panel.run_button.isEnabled() is True
