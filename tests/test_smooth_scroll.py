from __future__ import annotations

import os
from math import exp

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QAbstractSlider, QScrollArea, QTextEdit, QWidget

from app.ui import main_window
from app.ui.smooth_scroll import SmoothScrollArea


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def scroll(qapp):
    previous_lines = qapp.wheelScrollLines()
    qapp.setWheelScrollLines(3)
    area = SmoothScrollArea()
    area.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    content = QWidget()
    content.setMinimumSize(1000, 4000)
    area.setWidget(content)
    area.setWidgetResizable(True)
    area.resize(400, 280)
    area.show()
    QTest.qWait(20)
    try:
        yield area
    finally:
        area.close()
        sip.delete(area)
        qapp.setWheelScrollLines(previous_lines)


def wheel(widget, *, x=0, y=-120, pixels=None, modifiers=Qt.KeyboardModifier.NoModifier, inverted=False):
    event = QWheelEvent(
        QPointF(30, 30), QPointF(widget.mapToGlobal(QPoint(30, 30))),
        pixels or QPoint(), QPoint(x, y), Qt.MouseButton.NoButton,
        modifiers, Qt.ScrollPhase.NoScrollPhase, inverted,
    )
    QApplication.sendEvent(widget, event)
    return event


def test_wheel_glides_over_multiple_frames_then_stops(scroll):
    bar = scroll.verticalScrollBar()
    positions = []
    bar.valueChanged.connect(positions.append)

    event = wheel(scroll.viewport())

    assert event.isAccepted()
    assert bar.value() == 0
    QTest.qWait(80)
    assert 0 < bar.value() < 50
    QTest.qWait(1000)
    assert bar.value() == 50
    assert len(positions) > 4
    assert positions == sorted(positions)
    assert not scroll._vertical_motion._timer.isActive()


def test_damping_matches_lenis_and_is_independent_of_frame_rate(scroll):
    motion = scroll._vertical_motion
    motion.scroll_by(400)
    motion._advance(1 / 60)
    assert motion._position == pytest.approx(400 * (1 - exp(-0.1)))
    for _ in range(5):
        motion._advance(1 / 60)
    six_frames = motion._position

    scroll.verticalScrollBar().setValue(0)
    motion.scroll_by(400)
    motion._advance(0.1)
    assert motion._position == pytest.approx(six_frames)


def test_small_spaced_wheel_deltas_preserve_subpixel_distance(scroll):
    for _ in range(60):
        wheel(scroll.viewport(), y=-1)
        scroll._vertical_motion._advance(0.045)
    scroll._vertical_motion._advance(2)
    assert scroll.verticalScrollBar().value() == 25


@pytest.mark.parametrize("by_widget", [False, True])
def test_ensuring_an_already_visible_target_cancels_motion(scroll, by_widget):
    child = QWidget(scroll.widget())
    child.setGeometry(10, 10, 20, 20)
    child.show()
    wheel(scroll.viewport())
    if by_widget:
        scroll.ensureWidgetVisible(child)
    else:
        scroll.ensureVisible(20, 20)
    assert scroll.verticalScrollBar().value() == 0
    assert not scroll._vertical_motion._timer.isActive()


def test_bursts_accumulate_and_reverse_the_target_without_jumping(scroll):
    for _ in range(3):
        wheel(scroll.viewport())
    motion = scroll._vertical_motion
    assert motion._target == 150
    motion._advance(0.1)
    before = scroll.verticalScrollBar().value()

    wheel(scroll.viewport(), y=240)

    assert motion._target == 50
    assert scroll.verticalScrollBar().value() == before
    motion._advance(0.1)
    assert scroll.verticalScrollBar().value() < before
    motion._advance(2)
    assert scroll.verticalScrollBar().value() == 50


def test_reversing_before_the_first_frame_cancels_without_bubbling(scroll):
    wheel(scroll.viewport())
    event = wheel(scroll.viewport(), y=120)
    assert event.isAccepted()
    assert not scroll._vertical_motion._timer.isActive()
    assert scroll.verticalScrollBar().value() == 0


@pytest.mark.parametrize("inverted", [False, True])
def test_pixel_deltas_are_not_scaled_or_counted_twice(scroll, inverted):
    wheel(scroll.viewport(), pixels=QPoint(0, -37), inverted=inverted)
    assert scroll._vertical_motion._target == 37
    scroll._vertical_motion._advance(2)
    assert scroll.verticalScrollBar().value() == 37


def test_horizontal_wheel_and_shift_wheel_use_the_horizontal_bar(scroll):
    wheel(scroll.viewport(), x=-120, y=0)
    wheel(scroll.viewport(), modifiers=Qt.KeyboardModifier.ShiftModifier)
    assert scroll._horizontal_motion._target == 100
    assert not scroll._vertical_motion._timer.isActive()
    scroll._horizontal_motion._advance(2)
    assert scroll.horizontalScrollBar().value() == 100


def test_ctrl_wheel_does_not_start_page_scrolling(scroll):
    event = wheel(scroll.viewport(), modifiers=Qt.KeyboardModifier.ControlModifier)
    assert not event.isAccepted()
    assert not scroll._vertical_motion._timer.isActive()


@pytest.mark.parametrize("horizontal", [False, True])
def test_wheel_over_the_scrollbar_also_glides(scroll, horizontal):
    bar = scroll.horizontalScrollBar() if horizontal else scroll.verticalScrollBar()
    assert wheel(bar).isAccepted()
    assert bar.value() == 0
    QTest.qWait(80)
    assert 0 < bar.value() < 50


def test_endpoints_do_not_accumulate_hidden_scroll_distance(scroll):
    bar = scroll.verticalScrollBar()
    bar.setValue(bar.maximum() - 20)
    for _ in range(6):
        wheel(scroll.viewport())
    motion = scroll._vertical_motion
    assert motion._target == bar.maximum()
    motion._advance(2)
    assert not wheel(scroll.viewport()).isAccepted()
    wheel(scroll.viewport(), y=120)
    assert motion._target == bar.maximum() - 50
    motion._advance(2)
    assert bar.value() == bar.maximum() - 50
    bar.setValue(0)
    assert not wheel(scroll.viewport(), y=120).isAccepted()


@pytest.mark.parametrize("action", ["programmatic", "drag", "keyboard"])
def test_manual_or_programmatic_scrolling_cancels_pending_motion(scroll, action):
    wheel(scroll.viewport())
    scroll._vertical_motion._advance(0.1)
    bar = scroll.verticalScrollBar()
    if action == "programmatic":
        bar.setValue(300)
    elif action == "drag":
        bar.setSliderDown(True)
    else:
        bar.triggerAction(QAbstractSlider.SliderAction.SliderPageStepAdd)
    assert not scroll._vertical_motion._timer.isActive()
    value = bar.value()
    QTest.qWait(80)
    assert bar.value() == value
    bar.setSliderDown(False)


def test_content_shrinking_clamps_and_stops_the_animation(qapp, scroll):
    scroll.scroll_by(dy=2500)
    scroll._vertical_motion._advance(0.2)
    scroll.widget().setMinimumSize(100, 100)
    QTest.qWait(40)
    assert scroll.verticalScrollBar().maximum() == 0
    assert scroll.verticalScrollBar().value() == 0
    assert not scroll._vertical_motion._timer.isActive()


def test_hiding_an_area_stops_its_timer(scroll):
    wheel(scroll.viewport())
    scroll.hide()
    assert not scroll._vertical_motion._timer.isActive()
    scroll.show()
    wheel(scroll.viewport())
    motion = scroll._vertical_motion
    timer = motion._timer
    scroll.setParent(None)
    scroll.close()
    assert not timer.isActive()


def test_nested_editor_keeps_its_own_wheel_and_text_selection(qapp, scroll):
    editor = QTextEdit(scroll.widget())
    editor.setGeometry(10, 10, 260, 180)
    editor.setPlainText("\n".join(f"Baris {n}" for n in range(100)))
    editor.show()
    qapp.processEvents()
    editor.selectAll()
    selected = editor.textCursor().selectedText()
    editor.verticalScrollBar().setValue(0)
    wheel(editor.viewport())
    assert editor.verticalScrollBar().value() > 0
    assert scroll.verticalScrollBar().value() == 0
    assert not scroll._vertical_motion._timer.isActive()
    assert editor.textCursor().selectedText() == selected


def test_nested_scroll_area_consumes_its_wheel_until_the_boundary(qapp, scroll):
    nested = SmoothScrollArea(scroll.widget())
    nested.setGeometry(10, 10, 260, 180)
    content = QWidget()
    content.setMinimumHeight(1000)
    nested.setWidget(content)
    nested.setWidgetResizable(True)
    nested.show()
    qapp.processEvents()
    assert wheel(nested.viewport()).isAccepted()
    assert nested._vertical_motion._timer.isActive()
    assert not scroll._vertical_motion._timer.isActive()
    nested.verticalScrollBar().setValue(nested.verticalScrollBar().maximum())
    assert not wheel(nested.viewport()).isAccepted()


def test_app_pages_and_chat_use_smooth_scrolling(qapp, tmp_path, monkeypatch):
    saved = {key: value for key, value in os.environ.items() if key.startswith("SMARTPLANER_")}
    for key in saved:
        os.environ.pop(key)
    monkeypatch.setattr(main_window, "update_env_value", lambda *args, **kwargs: None)
    window = None
    try:
        _, window = main_window.build_application(tmp_path / "smooth.sqlite3")
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.resize(1560, 650)
        for index in range(18):
            window.task_service.add_task(f"Tugas scroll {index}")
        window._refresh_tasks()
        window.show()
        window._select_page(2)
        QTest.qWait(80)
        areas = window.findChildren(QScrollArea)
        assert len(areas) >= 8
        assert all(isinstance(area, SmoothScrollArea) for area in areas)
        area = window.task_scroll_area
        assert area.verticalScrollBar().maximum() > 0
        wheel(area.viewport())
        QTest.qWait(80)
        assert area.verticalScrollBar().value() > 0
        window._select_page(0)
        assert not area._vertical_motion._timer.isActive()

        window._toggle_chat()
        QTest.qWait(main_window.CHAT_SLIDE_MS + 80)
        for index in range(18):
            window._add_chat_message("AI", f"Pesan uji {index}: " + "teks panjang " * 12)
        QTest.qWait(120)
        bar = window.chat_scroll.verticalScrollBar()
        assert bar.maximum() > 0
        bar.setValue(0)
        wheel(window.chat_scroll.viewport())
        assert window.chat_scroll._vertical_motion._timer.isActive()
        window._scroll_chat_to_bottom()
        assert bar.value() == bar.maximum()
        assert not window.chat_scroll._vertical_motion._timer.isActive()
        window.chat_scroll.scroll_by(dy=-50)
        window._scroll_chat_to_bottom()
        assert bar.value() == bar.maximum()
        assert not window.chat_scroll._vertical_motion._timer.isActive()
    finally:
        if window is not None:
            window.close()
            qapp.processEvents()
            sip.delete(window)
        for key in list(os.environ):
            if key.startswith("SMARTPLANER_"):
                os.environ.pop(key)
        os.environ.update(saved)
