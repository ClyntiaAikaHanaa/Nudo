from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import QApplication

from app.ui.main_window import TaskDialog, build_application


def test_task_dialog_validation_cancel_and_values():
    app = QApplication.instance() or QApplication([])
    dialog = TaskDialog()
    dialog.show()
    app.processEvents()

    dialog.save_button.click()
    assert dialog.error_label.text() == "Judul tugas wajib diisi."
    assert dialog.isVisible()

    dialog.title_input.setText("Laporan praktikum")
    dialog.description_input.setPlainText("Kumpulkan PDF")
    dialog.priority_input.setCurrentIndex(0)
    dialog.no_due_input.setChecked(False)
    due = datetime(2026, 10, 30, 20, 0, tzinfo=ZoneInfo("Asia/Jakarta"))
    dialog.due_input.setDateTime(due)
    values = dialog.values()
    assert values[:3] == ("Laporan praktikum", "Kumpulkan PDF", 1)
    assert values[3] is not None

    dialog.cancel_button.click()
    assert dialog.result() == 0


def test_task_dialog_save_persists_manual_fields(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    application, window = build_application(tmp_path / "dialog.sqlite3")
    window.show()
    window._select_page(2)
    window._save_dialog_task(
        "Tugas modal",
        "Detail modal",
        1,
        datetime(2026, 10, 30, 20, 0, tzinfo=ZoneInfo("Asia/Jakarta")),
    )
    tasks = window.task_service.list_tasks()

    assert len(tasks) == 1
    assert tasks[0].title == "Tugas modal"
    assert tasks[0].description == "Detail modal"
    assert tasks[0].priority == 1
    assert tasks[0].due_at is not None
    assert tasks[0].source is None
    window.close()


def test_dropdown_and_disabled_deadline_use_light_palette():
    app = QApplication.instance() or QApplication([])
    dialog = TaskDialog()
    dialog.show()
    app.processEvents()

    dialog.priority_input.showPopup()
    app.processEvents()
    popup = dialog.priority_input.view()
    assert dialog.priority_input.palette().color(QPalette.ColorRole.Base).name() == "#ffffff"
    assert dialog.priority_input.palette().color(QPalette.ColorRole.Text).name() == "#1b2330"
    assert popup.palette().color(QPalette.ColorRole.Base).name() == "#ffffff"
    assert popup.palette().color(QPalette.ColorRole.Text).name() == "#1b2330"
    dialog.priority_input.hidePopup()

    assert not dialog.due_input.isEnabled()
    assert dialog.due_input.palette().color(QPalette.ColorRole.Base).name() == "#f3f5f8"
    assert dialog.due_input.palette().color(QPalette.ColorRole.Text).name() == "#98a2b3"
    dialog.close()
