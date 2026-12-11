"""The chat dock slides open and closed instead of appearing all at once.

Nothing here writes outside ``tmp_path``.
"""

from __future__ import annotations

import os

import pytest
from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFrame, QPushButton, QScrollArea

from app.config import LOCAL_LLM_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY
from app.ui import main_window
from app.ui.main_window import build_application

LLM_ENV_KEYS = (LOCAL_LLM_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY)
SLIDE_DONE_MS = main_window.CHAT_SLIDE_MS + 80


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_llm_env():
    """A window built here must not hand provider keys to the next Qt test file."""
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
    application, main = build_application(tmp_path / "chat_slide.sqlite3")
    main.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    # As wide as the real window: a narrower one lets the dock layout clamp the
    # dock to its minimum, which is a different resting width than the slide's.
    main.resize(1560, 900)
    main.show()
    qapp.processEvents()
    yield main
    main.close()
    qapp.processEvents()
    sip.delete(main)


def chat_corner_button(main) -> QPushButton:
    """The header's chat button on whichever page is open."""
    return next(
        button
        for button in main.pages.currentWidget().findChildren(QPushButton)
        if button.toolTip() in ("Buka Chat AI", "Buka/tutup chat AI")
    )


def test_clicking_the_corner_button_slides_the_dock_open(qapp, window):
    window._select_page(1)
    qapp.processEvents()

    chat_corner_button(window).click()
    qapp.processEvents()

    assert not window.chat_dock.isHidden()
    assert window._chat_visible
    assert window.chat_dock.x() > window._chat_root.width() - main_window.CHAT_REST_WIDTH


def test_the_open_slide_ends_at_the_resting_width_and_resizable_bounds(qapp, window):
    window._toggle_chat()
    QTest.qWait(SLIDE_DONE_MS)

    assert window.chat_dock.width() == main_window.CHAT_REST_WIDTH
    assert window.chat_dock.minimumWidth() == main_window.CHAT_REST_WIDTH
    assert window.chat_dock.maximumWidth() == main_window.CHAT_MAX_WIDTH
    assert not window.chat_dock.isHidden()
    assert not window._chat_animating


def test_the_close_button_slides_the_dock_away(qapp, window):
    window._toggle_chat()
    QTest.qWait(SLIDE_DONE_MS)

    close = next(
        button
        for button in window.chat_dock.findChildren(QPushButton)
        if button.objectName() == "chatClose"
    )
    close.click()
    qapp.processEvents()

    # Mid-slide it is still on screen; only the end of the slide hides it.
    assert not window.chat_dock.isHidden()
    QTest.qWait(SLIDE_DONE_MS)
    assert window.chat_dock.isHidden()
    assert not window._chat_visible


def test_a_second_click_mid_slide_reverses_it_without_losing_the_resting_width(qapp, window):
    window._toggle_chat()
    qapp.processEvents()

    # Reversing from wherever the slide happens to be.
    window._toggle_chat()
    qapp.processEvents()
    assert not window.chat_dock.isHidden()
    QTest.qWait(SLIDE_DONE_MS)
    assert window.chat_dock.isHidden()

    window._toggle_chat()
    QTest.qWait(SLIDE_DONE_MS)
    assert window.chat_dock.width() == main_window.CHAT_REST_WIDTH


def test_a_stretched_width_returns_to_the_resting_width_after_a_cycle(qapp, window):
    """The slide's bounds are the resting pair, so a stretched dock comes home.

    This matches the dock's own pre-slide behaviour: a width the user stretched
    to never survived a hide and show either, because the dock layout parks a
    re-shown dock at its minimum.
    """
    window._toggle_chat()
    QTest.qWait(SLIDE_DONE_MS)
    window.chat_dock.setFixedWidth(400)

    window._toggle_chat()
    QTest.qWait(SLIDE_DONE_MS)
    assert window.chat_dock.isHidden()

    window._toggle_chat()
    QTest.qWait(SLIDE_DONE_MS)
    assert window.chat_dock.width() == main_window.CHAT_REST_WIDTH


def test_the_today_columns_do_not_stack_when_the_chat_overlay_opens(qapp, window):
    """The floating chat overlay sits above the content without taking room from Today."""
    window._select_page(0)
    qapp.processEvents()

    page = window.pages.currentWidget()
    scroll = page.findChild(QScrollArea)
    viewport = scroll.viewport()
    assert not window._today_stacked
    assert viewport.width() >= window._today_pair_width

    window._toggle_chat()
    QTest.qWait(SLIDE_DONE_MS)
    qapp.processEvents()

    assert not window._today_stacked
    assert scroll.horizontalScrollBar().maximum() == 0
    cards = [
        card
        for card in scroll.widget().findChildren(QFrame)
        if card.objectName() == "todayCard"
    ]
    assert cards
    assert all(card.width() <= viewport.width() for card in cards)

    window._toggle_chat()
    QTest.qWait(SLIDE_DONE_MS)
    qapp.processEvents()
    assert not window._today_stacked


def test_the_window_refuses_widths_the_two_columns_cannot_fit(qapp, window):
    """The floor keeps the side-by-side page whole, so stacking is a fallback
    for the chat dock and small screens, not the window's resting look."""
    window._select_page(0)
    qapp.processEvents()

    assert window.minimumWidth() == main_window.WINDOW_MIN_WIDTH
    assert not window._today_stacked

    window.resize(main_window.WINDOW_MIN_WIDTH, 900)
    qapp.processEvents()
    assert window.width() == main_window.WINDOW_MIN_WIDTH
    assert not window._today_stacked
    scroll = window.pages.currentWidget().findChild(QScrollArea)
    assert scroll.horizontalScrollBar().maximum() == 0


def test_floating_overlay_resizing_handle_respects_bounds(qapp, window):
    window._toggle_chat()
    QTest.qWait(SLIDE_DONE_MS)
    qapp.processEvents()

    handle = window._resize_handle
    assert handle is not None
    assert handle.cursor().shape() == Qt.CursorShape.SizeHorCursor

    initial_page_geo = window.pages.geometry()

    # Simulate drag to expand
    handle._set_width(450)
    assert window._chat_panel_width == 450
    assert window._chat_overlay.width() == 450
    # Pages geometry behind the overlay has not moved or changed
    assert window.pages.geometry() == initial_page_geo

    # Simulate clamp to maximum (560px)
    handle._set_width(900)
    assert window._chat_panel_width == main_window.CHAT_MAX_WIDTH
    assert window._chat_overlay.width() == main_window.CHAT_MAX_WIDTH

    # Simulate clamp to minimum (320px)
    handle._set_width(100)
    assert window._chat_panel_width == main_window.CHAT_REST_WIDTH
    assert window._chat_overlay.width() == main_window.CHAT_REST_WIDTH


def test_window_resize_repositions_floating_overlay(qapp, window):
    window._toggle_chat()
    QTest.qWait(SLIDE_DONE_MS)
    qapp.processEvents()

    window.resize(1700, 950)
    qapp.processEvents()

    expected_x = window._chat_root.width() - window._chat_panel_width
    assert window._chat_overlay.x() == expected_x
    assert window._chat_overlay.height() == window._chat_root.height()


def test_no_cpu_bottleneck_drop_shadow_on_chat_panel(window):
    """QGraphicsDropShadowEffect is eliminated to prevent CPU offscreen blur bottlenecks."""
    assert window._chat_panel.graphicsEffect() is None


def test_slide_animation_uses_snapshot_proxy_and_restores_widget(qapp, window):
    """During animation, a lightweight snapshot proxy is displayed while interactive panel is hidden."""
    window._select_page(1)
    qapp.processEvents()

    # Trigger open slide
    chat_corner_button(window).click()
    qapp.processEvents()

    # Mid-flight: proxy is active, interactive panel is hidden
    assert window._chat_animating
    assert window._chat_proxy.isVisible()
    assert not window._chat_proxy._pixmap.isNull()
    assert window._chat_panel.isHidden()

    # Wait for completion: proxy is hidden, interactive panel is restored
    QTest.qWait(SLIDE_DONE_MS)
    qapp.processEvents()
    assert not window._chat_animating
    assert window._chat_proxy.isHidden()
    assert not window._chat_panel.isHidden()


