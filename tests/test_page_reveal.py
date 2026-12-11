from __future__ import annotations

import os

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QAbstractAnimation, QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QColor, QMouseEvent, QPalette, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QGraphicsDropShadowEffect, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from app.ui import main_window, page_reveal
from app.ui.page_reveal import PageRevealStack


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def animate(monkeypatch):
    monkeypatch.setattr(page_reveal, "_reduced_motion", lambda: False)


@pytest.fixture
def stack(qapp):
    widget = PageRevealStack()
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    widget.resize(500, 400)
    for index in range(3):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel(f"Halaman {index}"))
        layout.addWidget(QLineEdit())
        layout.addWidget(QPushButton("Klik"))
        widget.addWidget(page)
    widget.show()
    QTest.qWait(30)
    try:
        yield widget
    finally:
        widget.close()
        sip.delete(widget)


def assert_finished(stack):
    assert stack._layer.isHidden()
    assert stack._layer.pixmap.isNull()
    assert not stack._capture_timer.isActive()
    assert stack._animation.state() == QAbstractAnimation.State.Stopped


def test_initial_page_reveals_then_releases_the_snapshot(stack):
    assert not stack._layer.isHidden()
    assert not stack._layer.pixmap.isNull()
    assert stack._animation.state() == QAbstractAnimation.State.Running
    initial = stack._layer.progress
    QTest.qWait(80)
    assert initial < stack._layer.progress < 1
    QTest.qWait(stack.DURATION_MS)
    assert_finished(stack)
    assert stack.currentWidget().isVisible()


def test_fade_and_upward_translation_match_power3_out_without_moving_layout(stack):
    page = stack.currentWidget()
    before = page.geometry()
    children = [(child, child.geometry()) for child in page.findChildren(QWidget)]
    stack._animation.setCurrentTime(400)
    assert stack._layer.progress == pytest.approx(0.9375)
    assert stack._layer.DISTANCE * (1 - stack._layer.progress) == pytest.approx(6.25)
    assert page.geometry() == before
    assert all(child.geometry() == geometry for child, geometry in children)
    assert page.graphicsEffect() is None


def test_each_visit_restarts_reveal_but_reselecting_the_open_page_does_not(stack):
    stack.finish_reveal()
    for index in (1, 2, 0, 1):
        stack.setCurrentIndex(index)
        assert stack._layer.progress == 0
        assert not stack._layer.isHidden()
        QTest.qWait(25)
        assert stack._animation.state() == QAbstractAnimation.State.Running
        stack._animation.setCurrentTime(stack.DURATION_MS)
        assert_finished(stack)
    stack.setCurrentIndex(1)
    assert_finished(stack)


def test_rapid_navigation_captures_only_the_latest_page(stack):
    for index in (1, 2, 0, 2):
        stack.setCurrentIndex(index)
    QTest.qWait(30)
    assert stack.currentIndex() == 2
    assert stack._layer.pixmap.toImage() == stack.currentWidget().grab().toImage()
    stack.setCurrentIndex(1)
    QTest.qWait(30)
    assert stack._layer.pixmap.toImage() == stack.currentWidget().grab().toImage()
    stack._animation.setCurrentTime(stack.DURATION_MS)
    assert_finished(stack)


def test_press_on_moving_content_finishes_reveal_without_activating_a_wrong_target(stack):
    button = stack.currentWidget().findChild(QPushButton)
    clicks = []
    button.clicked.connect(lambda: clicks.append(True))
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert clicks == []
    assert_finished(stack)
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert clicks == [True]


def test_pointer_movement_reveals_live_controls_before_clicking(stack):
    button = stack.currentWidget().findChild(QPushButton)
    clicks = []
    button.clicked.connect(lambda: clicks.append(True))
    position = button.rect().center()
    event = QMouseEvent(
        QEvent.Type.MouseMove, QPointF(position), QPointF(button.mapToGlobal(position)),
        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(button, event)
    assert_finished(stack)
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert clicks == [True]


def test_typing_finishes_reveal_without_losing_the_first_character(stack):
    editor = stack.currentWidget().findChild(QLineEdit)
    editor.setFocus()
    QTest.keyClicks(editor, "catatan")
    assert editor.text() == "catatan"
    assert_finished(stack)


@pytest.mark.parametrize("action", ["hide", "resize", "palette", "style", "close"])
def test_visual_changes_cancel_the_snapshot(stack, action):
    if action == "hide":
        stack.hide()
    elif action == "resize":
        stack.resize(550, 420)
    elif action == "palette":
        palette = QPalette(stack.palette())
        palette.setColor(QPalette.ColorRole.Window, QColor("#112233"))
        stack.setPalette(palette)
    elif action == "style":
        stack.setStyleSheet("QStackedWidget { background: #112233; }")
    else:
        stack.close()
    assert_finished(stack)
    QTest.qWait(30)
    assert_finished(stack)


def test_navigation_while_hidden_defers_until_show(stack):
    stack.hide()
    stack.setCurrentIndex(2)
    stack.resize(560, 430)
    assert stack._pending_reveal
    assert not stack._capture_timer.isActive()
    stack.show()
    QTest.qWait(30)
    assert stack.currentIndex() == 2
    assert not stack._layer.isHidden()
    assert stack._animation.state() == QAbstractAnimation.State.Running


def test_reduced_motion_shows_live_content_immediately(stack, monkeypatch):
    monkeypatch.setattr(page_reveal, "_reduced_motion", lambda: True)
    stack.setCurrentIndex(1)
    assert_finished(stack)
    assert stack.currentWidget().isVisible()
    assert not stack._pending_reveal


def test_card_graphics_effects_survive_reveal(stack):
    label = stack.widget(1).findChild(QLabel)
    effect = QGraphicsDropShadowEffect(label)
    label.setGraphicsEffect(effect)
    stack.setCurrentIndex(1)
    QTest.qWait(30)
    assert label.graphicsEffect() is effect
    assert effect.isEnabled()
    assert not stack._layer.pixmap.isNull()
    stack._animation.setCurrentTime(stack.DURATION_MS)
    assert label.graphicsEffect() is effect


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    saved = {key: value for key, value in os.environ.items() if key.startswith("SMARTPLANER_")}
    for key in saved:
        os.environ.pop(key)
    monkeypatch.setattr(main_window, "update_env_value", lambda *args, **kwargs: None)
    main = None
    try:
        _, main = main_window.build_application(tmp_path / "reveal.sqlite3")
        main.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        main.resize(1560, 900)
        main.show()
        QTest.qWait(50)
        yield main
    finally:
        if main is not None:
            main.close()
            qapp.processEvents()
            sip.delete(main)
        for key in list(os.environ):
            if key.startswith("SMARTPLANER_"):
                os.environ.pop(key)
        os.environ.update(saved)


@pytest.mark.parametrize("palette,mode", [("amber-malam", "dark"), ("nudo-ungu", "light")])
def test_all_six_feature_pages_reveal_without_rebuilding(window, palette, mode):
    window.theme_id, window.theme_mode = palette, mode
    window._repaint_theme()
    pages = [window.pages.widget(index) for index in range(6)]
    for index in (1, 2, 3, 4, 5, 0):
        window._select_page(index)
        QTest.qWait(40)
        assert window.pages.currentWidget() is pages[index]
        assert not window.pages._layer.isHidden(), index
        assert not window.pages._layer.pixmap.isNull(), index
        assert window.pages._animation.state() == QAbstractAnimation.State.Running, index
        window.pages._animation.setCurrentTime(window.pages.DURATION_MS)
        assert_finished(window.pages)


def test_returning_preserves_task_scroll_and_scratch_draft(window):
    for index in range(20):
        window.task_service.add_task(f"Tugas reveal {index}")
    window._refresh_tasks()
    window._select_page(2)
    QTest.qWait(40)
    bar = window.task_scroll_area.verticalScrollBar()
    bar.setValue(300)
    window._select_page(3)
    window.scratchpad_panel.body_input.setPlainText("Draf yang belum disimpan")
    window._select_page(2)
    QTest.qWait(40)
    assert bar.value() == 300
    window._select_page(3)
    assert window.scratchpad_panel.body_input.toPlainText() == "Draf yang belum disimpan"


def test_wheel_during_reveal_reaches_the_existing_smooth_scroll(window):
    for index in range(20):
        window.task_service.add_task(f"Tugas scroll {index}")
    window._refresh_tasks()
    window._select_page(2)
    QTest.qWait(40)
    area = window.task_scroll_area
    viewport = area.viewport()
    event = QWheelEvent(
        QPointF(30, 30), QPointF(viewport.mapToGlobal(QPoint(30, 30))),
        QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
    )
    QApplication.sendEvent(viewport, event)
    assert_finished(window.pages)
    assert event.isAccepted()
    assert area._vertical_motion._timer.isActive()
    QTest.qWait(80)
    assert area.verticalScrollBar().value() > 0


def test_chat_slide_and_theme_change_during_reveal_remain_usable(window):
    window._select_page(1)
    QTest.qWait(40)
    window._toggle_chat()
    QTest.qWait(main_window.CHAT_SLIDE_MS + 80)
    assert_finished(window.pages)
    assert not window.chat_dock.isHidden()
    assert window.chat_dock.width() == main_window.CHAT_REST_WIDTH
    window._select_page(5)
    QTest.qWait(40)
    window.theme_id, window.theme_mode = "nudo-ungu", "light"
    window._repaint_theme()
    assert_finished(window.pages)
    assert window.pages.currentIndex() == 5
