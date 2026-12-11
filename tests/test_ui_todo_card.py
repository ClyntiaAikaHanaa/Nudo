"""UI tests for the TO DO LIST card on the Hari ini page."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QEnterEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFrame, QLabel, QPushButton

from app.config import LOCAL_LLM_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY
from app.ai.recommendations import ActivityRecommendation
from app.models.task import Task
from app.ui import todo_card
from app.ui.main_window import build_application
from app.ui.todo_card import JAKARTA, clean_title

LLM_ENV_KEYS = (LOCAL_LLM_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY)


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_env():
    saved = {key: os.environ.get(key) for key in LLM_ENV_KEYS}
    for key in LLM_ENV_KEYS:
        os.environ.pop(key, None)
    yield
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@pytest.fixture()
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("app.ui.main_window.update_env_value", lambda *args, **kwargs: None)
    _, win = build_application(tmp_path / "todo_ui.sqlite3")
    win.show()
    win._select_page(0)
    qapp.processEvents()
    yield win
    win.close()
    qapp.processEvents()
    sip.delete(win)


def seed_task(window, title: str, hours: float, course: str = "FTII.208262") -> Task:
    return window.task_service.repository.add(
        Task(title=title, due_at=todo_card.datetime.now(JAKARTA) + timedelta(hours=hours), course=course)
    )


def rows(card):
    return [w for w in card._rows if w.objectName() == "todaySchedRow"]


def row_title(row) -> str:
    for name in ("todayTaskTitle", "todayTaskTitleDone"):
        labels = row.findChildren(QLabel, name)
        if labels:
            return labels[0].text()
    return ""


def row_check(row) -> QFrame:
    for name in ("todayTaskCheck", "todayTaskCheckDone"):
        frames = row.findChildren(QFrame, name)
        if frames:
            return frames[0]
    raise AssertionError("row has no checkbox")


def today() -> str:
    return todo_card.datetime.now(JAKARTA).date().isoformat()


# --- header, fallback, capacity ----------------------------------------------------


def test_fallback_shows_the_three_nearest_deadlines(window):
    for hours in (96, 24 * 5, 48, 72):
        seed_task(window, f"tugas {hours}", hours)
    card = window.todo_card
    card.refresh()

    entries = card.get_visible_todos()

    assert [e.kind for e in entries] == ["dekat", "dekat", "dekat"]
    assert [e.task.title for e in entries] == ["tugas 48", "tugas 72", "tugas 96"]
    assert card.count_label.text() == "3/5"
    assert card.add_button.isEnabled()


def test_mandatory_locks_the_top_and_pushes_the_bottom_manual(window):
    seed_task(window, "wajib besok", 20)
    for index in range(5):
        window.todo_repository.add(f"manual {index}", today())
    card = window.todo_card
    card.refresh()

    entries = card.get_visible_todos()

    assert len(entries) == 5
    assert entries[0].kind == "wajib"
    assert [e.todo.text for e in entries[1:]] == [f"manual {i}" for i in range(4)]
    assert not card.add_button.isEnabled()
    wajib_row = rows(card)[0]
    assert wajib_row.findChildren(QPushButton, "todoRemove") == []
    badge = wajib_row.findChildren(QLabel, "todayTaskDue")[0]
    assert badge.text().startswith("Wajib ·")


def test_plus_disables_at_five_manual_without_mandatory(window):
    for index in range(5):
        window.todo_repository.add(f"manual {index}", today())
    window.todo_card.refresh()

    assert window.todo_card.count_label.text() == "5/5"
    assert not window.todo_card.add_button.isEnabled()


def test_fallback_stays_off_once_a_manual_exists(window):
    seed_task(window, "jauh", 24 * 6)
    window.todo_repository.add("satu-satunya", today())
    window.todo_card.refresh()

    assert [e.kind for e in window.todo_card.get_visible_todos()] == ["manual"]


def test_empty_card_invites_the_plus(window):
    card = window.todo_card

    assert card.count_label.text() == "0/5"
    assert "Tekan +" in card._rows[0].text()


# --- inline input -------------------------------------------------------------------


def test_enter_saves_the_inline_input_and_closes_it(window):
    card = window.todo_card
    card.add_button.click()
    assert card.inline_row.isVisible()

    QTest.keyClicks(card.input, "Beli materai")
    QTest.keyClick(card.input, Qt.Key.Key_Return)

    assert not card.inline_row.isVisible()
    assert [m.text for m in window.todo_repository.list_todos()] == ["Beli materai"]
    assert row_title(rows(card)[0]) == "Beli materai"


def test_escape_and_cancel_button_drop_the_inline_input(window):
    card = window.todo_card
    card.add_button.click()
    QTest.keyClicks(card.input, "jangan disimpan")
    QTest.keyClick(card.input, Qt.Key.Key_Escape)

    assert not card.inline_row.isVisible()
    assert window.todo_repository.list_todos() == []

    card.add_button.click()
    card.inline_row.findChildren(QPushButton, "todoInputCancel")[0].click()
    assert not card.inline_row.isVisible()
    assert window.todo_repository.list_todos() == []


# --- raw OLU text ---------------------------------------------------------------------


def test_titles_are_unescaped_and_stripped_of_lms_suffixes(window):
    seed_task(window, "Tugas 1. Judul &gt; Pustaka &amp; Python is due", 24 * 3)
    window.todo_card.refresh()

    assert row_title(rows(window.todo_card)[0]) == "Tugas 1. Judul > Pustaka & Python"
    assert clean_title("Kuis opens") == "Kuis"
    assert clean_title("Forum closes") == "Forum"


# --- check-off ------------------------------------------------------------------------


def test_checking_a_manual_dims_strikes_and_sinks_it(window):
    first = window.todo_repository.add("pertama", today())
    window.todo_repository.add("kedua", today())
    card = window.todo_card
    card.refresh()

    row_check(rows(card)[0]).mousePressEvent(None)

    stored = window.todo_repository.list_todos()
    assert stored[0].text == "kedua" and not stored[0].completed
    assert stored[1].id == first.id and stored[1].completed
    assert stored[1].completed_date == today()
    done_row = rows(card)[-1]
    assert row_title(done_row) == "pertama"
    assert done_row.graphicsEffect() is not None
    title = done_row.findChildren(QLabel, "todayTaskTitleDone")[0]
    assert title.font().strikeOut()

    row_check(done_row).mousePressEvent(None)
    assert not window.todo_repository.list_todos()[0].completed
    assert window.todo_repository.list_todos()[0].completed_date is None


def test_checking_a_sync_row_updates_tugas_and_the_sidebar(window):
    task = seed_task(window, "wajib hari ini", 5)
    card = window.todo_card
    card.refresh()
    assert window.sidebar_progress.value() == 0

    row_check(rows(card)[0]).mousePressEvent(None)

    assert window.task_service.repository.list_tasks()[0].is_completed
    assert window.sidebar_progress.value() == 100
    assert "1" in window.stats_progress_val.text()
    assert task.id in window.todo_repository.sync_done_on(today())
    entries = card.get_visible_todos()
    assert entries[-1].completed and entries[-1].task.id == task.id

    row_check(rows(card)[-1]).mousePressEvent(None)

    assert not window.task_service.repository.list_tasks()[0].is_completed
    assert window.sidebar_progress.value() == 0
    assert window.todo_repository.sync_done_on(today()) == set()


def test_a_check_on_the_tugas_page_also_sinks_the_row(window):
    task = seed_task(window, "dicentang di halaman tugas", 30)
    window._toggle_task(task)

    entries = window.todo_card.get_visible_todos()
    assert entries[-1].completed and entries[-1].task.id == task.id


def test_hover_reveals_the_manual_remove_button(window):
    window.todo_repository.add("hapus saya", today())
    card = window.todo_card
    card.refresh()
    QApplication.processEvents()
    row = rows(card)[0]
    remove = row.findChildren(QPushButton, "todoRemove")[0]
    assert not remove.isVisible()

    row.enterEvent(QEnterEvent(QPointF(1, 1), QPointF(1, 1), QPointF(1, 1)))
    assert remove.isVisible()
    row.leaveEvent(QEvent(QEvent.Type.Leave))
    assert not remove.isVisible()

    remove.click()

    assert window.todo_repository.list_todos() == []


# --- persistence & the next day ---------------------------------------------------------


def test_yesterdays_checked_manuals_are_purged_on_refresh(window):
    yesterday = (todo_card.datetime.now(JAKARTA) - timedelta(days=1)).date().isoformat()
    done = window.todo_repository.add("sudah kemarin", yesterday)
    window.todo_repository.set_completed(done.id, True, yesterday)
    window.todo_repository.add("masih terbuka", yesterday)
    task = seed_task(window, "sync kemarin", 5)
    window.todo_repository.mark_sync_done(task.id, yesterday)

    window.todo_card.refresh()

    assert [m.text for m in window.todo_repository.list_todos()] == ["masih terbuka"]
    assert window.todo_repository.sync_done_on(yesterday) == set()


def test_a_date_rollover_triggers_the_purge(window):
    yesterday = (todo_card.datetime.now(JAKARTA) - timedelta(days=1)).date().isoformat()
    done = window.todo_repository.add("sudah kemarin", yesterday)
    window.todo_repository.set_completed(done.id, True, yesterday)
    card = window.todo_card
    card._today = yesterday

    card._check_date()

    assert window.todo_repository.list_todos() == []
    assert card._today == today()


# --- the link ---------------------------------------------------------------------------


def test_the_link_still_opens_the_tugas_page(window):
    link = window.todo_card.findChildren(QPushButton, "todayLink")[0]

    link.click()

    assert window.pages.currentIndex() == 2


# --- the SARAN AKTIVITAS add button ------------------------------------------------------


def suggestion_row(window, title: str = "Rapikan meja", reason: str = "Meja rapi, pikiran tenang"):
    window._render_suggestions([ActivityRecommendation(15, title, reason)], "Saran uji")
    QApplication.processEvents()
    return window._suggestion_items[0]


def hover(row) -> None:
    row.enterEvent(QEnterEvent(QPointF(1, 1), QPointF(1, 1), QPointF(1, 1)))


def unhover(row) -> None:
    row.leaveEvent(QEvent(QEvent.Type.Leave))


def test_the_apply_button_is_gone_and_saran_lain_remains(window):
    assert not hasattr(window, "_suggestion_apply_button")
    texts = [button.text() for button in window.findChildren(QPushButton)]
    assert "Terapkan ke jadwal" not in texts
    assert window._suggestion_other_button is not None
    assert window._suggestion_other_button.isEnabled()


def test_the_add_button_stays_hidden_until_the_subcard_is_hovered(window):
    row = suggestion_row(window)
    button = row.btn_add
    assert not button.isVisible()
    title = row.findChildren(QLabel, "todaySugTitle")[0]
    before = title.geometry()

    hover(row)

    assert button.isVisible()
    assert button.isEnabled()
    assert button.toolTip() == "Tambahkan ke To Do List"
    assert (button.x(), button.y()) == (row.width() - 34, 10)
    assert title.geometry() == before

    unhover(row)

    assert not button.isVisible()


def test_clicking_add_saves_the_clean_title_and_refreshes_the_todo_card(window):
    row = suggestion_row(window, title="Rapikan meja")

    hover(row)
    row.btn_add.click()

    todos = window.todo_repository.list_todos()
    assert len(todos) == 1
    assert todos[0].text == "Rapikan meja"
    assert todos[0].completed is False
    assert todos[0].created_date == today()
    card = window.todo_card
    assert "Rapikan meja" in [row_title(item) for item in rows(card)]
    assert card.count_label.text() == "1/5"
    # Still hovered: the button now reports the duplicate instead of adding twice.
    assert not row.btn_add.isEnabled()
    assert row.btn_add.toolTip() == "Sudah ada di To Do List"


def test_hover_shows_a_disabled_check_when_the_title_is_already_active(window):
    window.todo_repository.add("Rapikan meja", today())
    window.todo_card.refresh()
    row = suggestion_row(window)

    hover(row)

    assert row.btn_add.isVisible()
    assert not row.btn_add.isEnabled()
    assert row.btn_add.toolTip() == "Sudah ada di To Do List"

    unhover(row)

    assert not row.btn_add.isVisible()

    # A checked-off copy no longer blocks adding the idea again.
    todo = window.todo_repository.list_todos()[0]
    window.todo_repository.set_completed(todo.id, True, today())
    hover(row)
    assert row.btn_add.isEnabled()


def test_hover_shows_a_disabled_plus_when_the_todo_slots_are_full(window):
    seed_task(window, "Wajib satu", 5)
    seed_task(window, "Wajib dua", 20)
    for text in ("satu", "dua", "tiga"):
        window.todo_repository.add(text, today())
    window.todo_card.refresh()
    row = suggestion_row(window, title="Ide baru")

    hover(row)

    assert row.btn_add.isVisible()
    assert not row.btn_add.isEnabled()
    assert row.btn_add.toolTip() == "Slot To Do List penuh (maks. 5)"

    row.btn_add.click()

    assert len(window.todo_repository.list_todos()) == 3
    assert "Ide baru" not in [row_title(item) for item in rows(window.todo_card)]