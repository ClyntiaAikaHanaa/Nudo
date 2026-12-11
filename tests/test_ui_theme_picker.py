"""The Pengaturan picker has to repaint the running app, not just remember a choice."""

from __future__ import annotations

import os

import pytest
from PyQt6.QtWidgets import QApplication, QWidget

from app.config import (
    LOCAL_LLM_KEY,
    OLLAMA_IDLE_KEY,
    OLLAMA_MODEL_KEY,
    OLLAMA_URL_KEY,
    THEME_KEY,
    THEME_MODE_KEY,
)
from app.ui import theme
from tests.test_ui_local_llm import discard, open_settings_window

LLM_ENV_KEYS = (LOCAL_LLM_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY, OLLAMA_IDLE_KEY)
THEME_ENV_KEYS = (THEME_KEY, THEME_MODE_KEY)


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_env():
    """Neither the AI keys nor a stored theme may travel between these tests."""
    saved = {key: os.environ.get(key) for key in LLM_ENV_KEYS + THEME_ENV_KEYS}
    for key in LLM_ENV_KEYS + THEME_ENV_KEYS:
        os.environ.pop(key, None)
    yield
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@pytest.fixture()
def appearance_window(qapp, tmp_path, monkeypatch):
    window = open_settings_window(qapp, tmp_path, monkeypatch)
    window._select_page(5)  # Pengaturan page
    window.settings_tabs.setCurrentIndex(3)
    qapp.processEvents()
    yield window
    discard(window)


def test_the_appearance_tab_offers_every_palette_once(appearance_window):
    window = appearance_window
    assert window.settings_tabs.tabText(3) == "Tampilan"
    assert list(window.theme_choices) == list(theme.PALETTES)
    # Only the palette in force is ringed as chosen.
    chosen = [pid for pid, choice in window.theme_choices.items() if choice.is_selected]
    assert chosen == [theme.DEFAULT_PALETTE]


def test_a_choice_previews_the_colours_of_its_own_palette(appearance_window):
    """The miniature is the palette's own, so two cards never look alike."""
    choice = appearance_window.theme_choices["dusk-teal"]
    tokens = theme.tokens_for("dusk-teal", theme.MODE_DARK)
    assert tokens.bg.lower() in choice.preview.styleSheet().lower()
    assert tokens.accent.lower() in choice.accent_bar.styleSheet().lower()
    assert tokens.surface.lower() in choice.panel.styleSheet().lower()
    assert theme.tokens_for(theme.DEFAULT_PALETTE, theme.MODE_DARK).accent.lower() not in (
        choice.accent_bar.styleSheet().lower()
    )


def test_clicking_a_palette_repaints_the_app_and_stores_the_choice(appearance_window):
    window = appearance_window
    previous_accent = theme.active().accent
    window.theme_choices["hutan-senja"].click()
    QApplication.processEvents()

    assert window.theme_id == "hutan-senja"
    assert theme.active() is theme.tokens_for("hutan-senja", theme.MODE_SYSTEM)
    assert "${" not in window.styleSheet()
    assert (THEME_KEY, "hutan-senja") in window._persisted
    # The remembered inline colours follow the switch instead of keeping the old accent.
    # The picker cards are excluded: they show the palettes they are not using.
    pickers = set(window.theme_choices.values())
    stale = [
        widget.objectName() or widget.metaObject().className()
        for widget in window.findChildren(QWidget)
        if not any(picker.isAncestorOf(widget) for picker in pickers)
        and previous_accent.upper() in widget.styleSheet().upper()
    ]
    assert stale == []


def dominant_colour(icon) -> str:
    """The colour a tinted glyph is actually painted with."""
    image = icon.pixmap(32, 32).toImage()
    painted = {
        image.pixelColor(x, y).name().upper()
        for x in range(image.width())
        for y in range(image.height())
        if image.pixelColor(x, y).alpha() == 255
    }
    assert painted != set(), "the icon painted nothing"
    assert len(painted) == 1, painted
    return painted.pop()


def painted_colours(icon) -> set[str]:
    """Every colour an icon actually puts down, gradients included."""
    image = icon.pixmap(32, 32).toImage()
    return {
        image.pixelColor(x, y).name().upper()
        for x in range(image.width())
        for y in range(image.height())
        if image.pixelColor(x, y).alpha() == 255
    }


def test_the_palette_glyph_is_coloured_by_the_theme(appearance_window):
    """A glyph that freezes one amber while everything else changes colour reads as
    a leftover, so the Tampilan tab icon is drawn from the accent and re-tinted."""
    window = appearance_window
    accent = theme.active().accent.upper()
    assert dominant_colour(window.settings_tabs.tabIcon(3)) == accent

    window.theme_choices["hutan-senja"].click()
    QApplication.processEvents()
    switched = theme.active().accent.upper()
    assert switched != accent
    assert dominant_colour(window.settings_tabs.tabIcon(3)) == switched


def test_the_app_icon_follows_the_theme_without_losing_its_gradient(appearance_window):
    """The mark is painted from the accent like every other glyph, but the fold is
    the logo: a flat tint would read as a different brand, so it stays multi-tone."""
    window = appearance_window
    before = painted_colours(QApplication.instance().windowIcon())
    assert len(before) > 1, "the brand mark lost its gradient"

    window.theme_choices["hutan-senja"].click()
    QApplication.processEvents()
    after = painted_colours(QApplication.instance().windowIcon())
    assert len(after) > 1, "the brand mark lost its gradient after the switch"
    assert before != after, "the taskbar mark ignored the theme switch"


def test_the_mode_picker_overrides_what_windows_uses(appearance_window):
    window = appearance_window
    window.theme_mode_select.setCurrentIndex(1)
    QApplication.processEvents()

    assert window.theme_mode == theme.MODE_LIGHT
    assert window._theme_resolved == theme.MODE_LIGHT
    assert theme.active() is theme.tokens_for(theme.DEFAULT_PALETTE, theme.MODE_LIGHT)
    assert (THEME_MODE_KEY, theme.MODE_LIGHT) in window._persisted
    assert window.theme_choices[theme.DEFAULT_PALETTE].preview_mode == theme.MODE_LIGHT
    light = theme.tokens_for(theme.DEFAULT_PALETTE, theme.MODE_LIGHT)
    assert light.bg.lower() in window.theme_choices[theme.DEFAULT_PALETTE].preview.styleSheet().lower()


def test_an_unknown_stored_theme_falls_back_to_the_shipped_one(qapp, tmp_path, monkeypatch):
    os.environ[THEME_KEY] = "tema-yang-dihapus"
    os.environ[THEME_MODE_KEY] = "terang-sekali"
    window = open_settings_window(qapp, tmp_path, monkeypatch)
    try:
        assert window.theme_id == theme.DEFAULT_PALETTE
        assert window.theme_mode == theme.MODE_SYSTEM
        assert theme.active() is theme.tokens_for(theme.DEFAULT_PALETTE, theme.MODE_SYSTEM)
    finally:
        discard(window)
