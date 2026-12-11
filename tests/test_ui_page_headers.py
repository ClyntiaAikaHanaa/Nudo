"""The five page headers must render their title the same way, and park their
corner buttons in one identical spot, on every page."""

from __future__ import annotations

import os

import pytest
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

from app.config import LOCAL_LLM_KEY, OLLAMA_IDLE_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY
from app.ui import theme
from tests.test_ui_local_llm import discard, open_settings_window

LLM_ENV_KEYS = (LOCAL_LLM_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY, OLLAMA_IDLE_KEY)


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


def titles_in(window) -> dict[str, QLabel]:
    """The one pageTitle label of every page, including the pages on other tabs."""
    found: dict[str, QLabel] = {}
    for index in range(window.pages.count()):
        window._select_page(index)
        window.pages.currentWidget().setVisible(True)
        QApplication.processEvents()
        for label in window.pages.currentWidget().findChildren(QLabel):
            if label.objectName() == "pageTitle":
                found[label.text()] = label
    return found


def corners_in(window) -> dict[str, tuple[QLabel, list[QPushButton]]]:
    """Each page's title label and the square action buttons sitting beside it.

    Only the header band is walked, never the whole page: the settings page reuses
    the same button class for its inline save and reveal controls, and those are not
    part of the corner.
    """
    found: dict[str, tuple[QLabel, list[QPushButton]]] = {}
    for index in range(window.pages.count()):
        window._select_page(index)
        window.pages.currentWidget().setVisible(True)
        QApplication.processEvents()
        page = window.pages.currentWidget()
        row = page.layout().itemAt(0).layout().itemAt(0).layout()
        heading: QLabel | None = None
        buttons: list[QPushButton] = []
        for slot in range(row.count()):
            widget = row.itemAt(slot).widget()
            if isinstance(widget, QLabel) and widget.objectName() == "pageTitle":
                heading = widget
            if isinstance(widget, QPushButton) and widget.objectName().startswith("pageActionBtn"):
                buttons.append(widget)
        assert heading is not None and buttons, page
        found[heading.text()] = (heading, buttons)
    return found


def test_corner_buttons_share_one_spot_and_size_on_every_page(qapp, tmp_path, monkeypatch):
    window = open_settings_window(qapp, tmp_path, monkeypatch)
    try:
        corners = corners_in(window)
        assert len(corners) == 6, sorted(corners)

        sizes = {(button.width(), button.height()) for _, buttons in corners.values() for button in buttons}
        assert sizes == {(38, 38)}, sizes

        square = 38
        for title, (heading, buttons) in corners.items():
            # The corner sits on the title line, so its centre is the title's centre
            # whatever else the header band carries below it.
            expected_y = heading.mapTo(window, QPoint(0, 0)).y() + (heading.height() - square) // 2
            points = sorted(
                (button.mapTo(window, QPoint(0, 0)) for button in buttons),
                key=lambda point: point.x(),
            )
            assert [point.y() for point in points] == [expected_y] * len(points), title
            # One gap between members, and the group flush against the same margin.
            # The ladder rungs are spelled out here rather than read off the app's
            # constants, so a page that quietly picks its own gap fails this test.
            gaps = [later.x() - earlier.x() for earlier, later in zip(points, points[1:])]
            assert all(gap == square + theme.SPACING["s_inline"] for gap in gaps), (title, gaps)
            assert max(point.x() for point in points) == window.width() - theme.SPACING["s_gap"] - square, title
    finally:
        discard(window)


def test_every_page_title_is_the_same_size_and_sits_in_the_same_place(qapp, tmp_path, monkeypatch):
    window = open_settings_window(qapp, tmp_path, monkeypatch)
    try:
        titles = titles_in(window)
        assert len(titles) == 6, sorted(titles)
        for label in titles.values():
            # The widget font is what the stylesheet leaves behind; QFontInfo resolves
            # against the screen, which offscreen runs report as "unset". The size is
            # whatever rung of the type ladder the page title role names.
            title_size = int(theme.TYPE_SCALE["fs_title"][:-2])
            assert (label.font().pixelSize(), label.font().weight()) == (title_size, 700), label.text()
            assert label.y() == 16, label.text()
            # Without the shared min-height the header row is only as tall as the
            # buttons beside it, so the 24px text drifts up to 6px between pages.
            assert label.height() == 44, label.text()
            assert label.x() == 24, label.text()
    finally:
        discard(window)
