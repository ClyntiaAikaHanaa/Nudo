from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

from app.models.task import Task, TaskStatus
from app.ui.main_window import build_application


def test_task_rows_keep_content_visible_for_olu_and_manual_tasks(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    database = tmp_path / "ui.sqlite3"
    application, window = build_application(database)
    repository = window.task_service.repository
    repository.add(
        Task(
            title="Tugas 2. Control Flow is due",
            description="Keterangan fixture",
            source="olu",
            external_id="fixture-row",
            course="Pemrograman Lanjut",
            event_type="assignment",
            due_at=datetime(2026, 10, 27, 23, 59, tzinfo=ZoneInfo("Asia/Jakarta")),
            source_status="completed",
        )
    )
    repository.add(Task(title="Tugas manual"))
    window.show()
    window._select_page(2)
    window._refresh_tasks()
    app.processEvents()

    assert window.task_list.count() == 2
    rows = [
        window.task_list.itemWidget(window.task_list.item(index))
        for index in range(window.task_list.count())
    ]
    olu_row = next(row for row in rows if "DARI OLU" in " ".join(
        label.text() for label in row.findChildren(QLabel)
    ))
    manual_row = next(row for row in rows if "Tugas manual" in " ".join(
        label.text() for label in row.findChildren(QLabel)
    ))
    olu_text = " ".join(label.text() for label in olu_row.findChildren(QLabel))
    manual_text = " ".join(label.text() for label in manual_row.findChildren(QLabel))

    assert "Tugas 2. Control Flow is due" in olu_text
    assert "Pemrograman Lanjut" not in olu_text
    assert "27 Oktober 2026" in olu_text
    assert "Keterangan fixture" in olu_text
    assert "Sudah dikumpulkan" in olu_text
    assert "Terlambat" not in olu_text
    assert "Tugas manual" in manual_text
    assert olu_row.width() > 0
    assert olu_row.findChild(QLabel, "taskDescription") is not None
    window.close()


def test_past_submitted_status_takes_precedence_over_overdue(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    application, window = build_application(tmp_path / "submitted.sqlite3")
    window.task_service.repository.add(
        Task(
            title="Tugas sudah dikumpulkan",
            description=r"Links: ------ [1] https://drive.example.test/file\nDetail",
            source="olu",
            external_id="submitted-row",
            course="FTI.208262",
            event_type="assignment",
            due_at=datetime(2026, 10, 23, tzinfo=ZoneInfo("Asia/Jakarta")),
            source_status=" SUBMITTED ",
        )
    )
    window.show()
    window._select_page(2)
    window._refresh_tasks()
    app.processEvents()

    row = window.task_list.itemWidget(window.task_list.item(0))
    texts = " ".join(label.text() for label in row.findChildren(QLabel))
    assert "Sudah dikumpulkan" in texts
    assert "Terlambat" not in texts
    assert "FTI.208262" not in texts
    assert "https://drive.example.test" not in texts
    assert r"\n" not in texts
    window.close()


def test_checked_manual_and_olu_rows_show_green_completion_state(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    application, window = build_application(tmp_path / "checked.sqlite3")
    repository = window.task_service.repository
    repository.add(
        Task(
            title="OLU overdue checked",
            source="olu",
            external_id="checked-olu",
            event_type="assignment",
            due_at=datetime(2026, 10, 23, tzinfo=ZoneInfo("Asia/Jakarta")),
            status=TaskStatus.DONE,
            priority=1,
        )
    )
    repository.add(Task(title="Manual checked", status=TaskStatus.DONE))
    window.show()
    window._select_page(2)
    window._refresh_tasks()
    app.processEvents()

    rows = [
        window.task_list.itemWidget(window.task_list.item(index))
        for index in range(window.task_list.count())
    ]
    olu_row = next(row for row in rows if "OLU overdue checked" in " ".join(
        label.text() for label in row.findChildren(QLabel)
    ))
    manual_row = next(row for row in rows if "Manual checked" in " ".join(
        label.text() for label in row.findChildren(QLabel)
    ))
    olu_text = " ".join(label.text() for label in olu_row.findChildren(QLabel))
    manual_text = " ".join(label.text() for label in manual_row.findChildren(QLabel))

    assert "Sudah selesai" in olu_text
    assert "Terlambat" not in olu_text
    assert "Selesai" in manual_text
    assert olu_row.findChild(QPushButton, "completedTaskToggle") is not None
    assert olu_row.findChild(QLabel, "completedTaskStatus") is not None
    window.close()


def test_task_list_has_dedicated_smooth_scroll_area(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    application, window = build_application(tmp_path / "scroll.sqlite3")
    repository = window.task_service.repository
    for index in range(18):
        repository.add(Task(title=f"Tugas scroll {index}"))
    window.show()
    window._select_page(2)
    window._refresh_tasks()
    app.processEvents()

    assert window.task_scroll_area.widgetResizable()
    assert window.task_scroll_area.horizontalScrollBarPolicy().name == "ScrollBarAlwaysOff"
    assert window.task_scroll_area.verticalScrollBarPolicy().name == "ScrollBarAsNeeded"
    assert window.task_list.verticalScrollBarPolicy().name == "ScrollBarAlwaysOff"
    assert window.task_list.verticalScrollMode().name == "ScrollPerPixel"
    assert window.task_list.count() == 18
    assert window.task_list.minimumHeight() > window.task_scroll_area.viewport().height()
    window.resize(720, 540)
    app.processEvents()
    assert window.task_scroll_area.widgetResizable()
    assert all(
        window.task_list.itemWidget(window.task_list.item(index)).width() > 0
        for index in range(window.task_list.count())
    )
    window.close()
