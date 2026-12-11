"""The theme layer has to answer for every colour the app can paint with."""

from __future__ import annotations

import ast
import re
from dataclasses import fields
from pathlib import Path

import pytest
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication, QFrame, QLabel, QVBoxLayout, QWidget

from app.ui import theme

MAIN_WINDOW = Path(__file__).resolve().parents[1] / "app" / "ui" / "main_window.py"
HEX_PATTERN = re.compile(r"#([0-9a-fA-F]{6})\b")
COMBOS = [(pid, mode) for pid in theme.PALETTES for mode in (theme.MODE_LIGHT, theme.MODE_DARK)]


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


def _literals(node: ast.expr | None) -> list[str]:
    """The text a theme.paint() call remembers, f-string parts included."""
    if node is None:
        return []
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return [
            part.value
            for part in node.values
            if isinstance(part, ast.Constant) and isinstance(part.value, str)
        ]
    return []


def test_every_palette_answers_for_every_token_in_both_modes():
    for palette_id, mode in COMBOS:
        tokens = theme.tokens_for(palette_id, mode)
        for field in fields(tokens):
            value = getattr(tokens, field.name)
            assert HEX_PATTERN.fullmatch(value), f"{palette_id}/{mode}.{field.name} = {value!r}"


def test_the_stylesheet_template_is_fully_tokenised():
    """A colour left in the template, or a name it invents, would break every theme."""
    template = theme.QSS_TEMPLATE.template
    assert HEX_PATTERN.search(template) is None, "the stylesheet still hardcodes a colour"
    token_names = {field.name for field in fields(theme.Tokens)} | set(theme.SCALE_VARS)
    used = set(re.findall(r"\$\{(\w+)\}", template))
    assert used, "the stylesheet has no tokens at all"
    assert used - token_names == set()
    for palette_id, mode in COMBOS:
        assert "${" not in theme.render_qss(theme.tokens_for(palette_id, mode))


# Glyph buttons, avatar icons and the close cross carry a size of their own;
# they are pictures, not text, so the type ladder does not apply to them.
GLYPH_FONT_SIZES = {"14", "16", "20"}


def test_every_font_size_is_a_rung_of_the_type_ladder():
    used = set(re.findall(r"font-size:\s*(\d+(?:\.\d+)?)px", theme.QSS_TEMPLATE.template))
    ladder = {value[:-2] for value in theme.TYPE_SCALE.values()}
    assert used - ladder == GLYPH_FONT_SIZES
    assert ladder >= {"34", "26", "22", "18", "15", "13", "12", "11", "10"}


def test_every_corner_is_a_rung_of_the_radius_ladder():
    corners = set()
    for declaration in re.findall(r"border(?:-top|-bottom|-left|-right)?-radius:\s*([^;]+);", theme.render_qss()):
        corners.update(declaration.split())
    assert corners <= set(theme.RADIUS.values()) | {"0"}


def test_inline_paint_styles_resolve_the_ladder_too():
    css = "font-size: ${fs_body}; border-radius: ${r_md}; color: ${accent};"
    resolved = theme.resolve(css)
    assert "13px" in resolved and "8px" in resolved and "${" not in resolved


# Only a rule that opens a line with a bare id paints on its own: a selector like
# "#scroll > QWidget#viewport" needs an ancestor, so a lone frame named after it
# would stay unpainted and look exactly like the truncation this test hunts for.
CARD_RULE = re.compile(r"^#([A-Za-z_][\w-]*)\s*\{[^}]*background: \$\{bg_card\}", re.M)


def test_the_stylesheet_has_no_line_that_qt_would_read_as_a_selector():
    """A '#' comment is not a comment in a style sheet -- it is the start of an id
    selector, and the parser abandons every rule that follows it."""
    offenders = [
        line
        for line in theme.QSS_TEMPLATE.template.splitlines()
        if line.startswith("#") and "{" not in line
    ]
    assert offenders == []


def test_the_whole_sheet_survives_parsing(qapp):
    """The only honest check is on screen: a rule Qt never reached paints nothing,
    and the sheet looks fine right up to the line where it quietly stopped."""
    theme.set_active(theme.DEFAULT_PALETTE, theme.MODE_DARK)
    app_stylesheet = theme.render_qss(theme.active())
    qapp.setStyleSheet(app_stylesheet)
    tokens = theme.active()

    window = QWidget()
    layout = QVBoxLayout(window)
    layout.setContentsMargins(12, 12, 12, 12)
    frames = []
    for name in CARD_RULE.findall(theme.QSS_TEMPLATE.template):
        assert name in app_stylesheet, f"the stylesheet lost the {name} card"
        frame = QFrame()
        frame.setObjectName(name)
        frame.setFixedSize(120, 44)
        layout.addWidget(frame)
        frames.append((name, frame))
    window.adjustSize()
    window.show()
    try:
        for _ in range(8):
            qapp.processEvents()
        dead = []
        for name, frame in frames:
            image = frame.grab().toImage()
            painted = QColor(image.pixelColor(image.width() // 2, image.height() // 2)).name().upper()
            if painted != tokens.bg_card:
                dead.append(f"{name} painted {painted}, not {tokens.bg_card}")
        assert dead == []
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_no_rung_is_big_enough_for_qt_to_give_up_on():
    """Qt paints a corner square once the radius passes half the widget, so the ladder
    stays inside the smallest element it is meant to round."""
    rungs = sorted(int(value[:-2]) for value in theme.RADIUS.values())
    assert rungs == [3, 6, 8, 12, 14, 18]


def test_every_token_the_widgets_use_is_a_real_role():
    assert set(theme.HEX_TO_TOKEN.values()) <= {f.name for f in fields(theme.Tokens)}


@pytest.mark.parametrize(
    ("token", "against", "floor"),
    [
        ("text", "bg", 4.5),
        ("text", "surface", 4.5),
        ("text", "bg_card", 4.5),
        ("text", "input", 4.5),
        ("muted", "bg", 3.0),
        ("accent", "bg", 3.0),
        ("ink", "accent", 4.5),
        # Quiet labels and status text live on cards and chips as often as on
        # the page, so the surfaces they actually sit on carry the floor too.
        ("info", "bg_card", 3.0),
        ("muted", "bg_card", 3.0),
        ("success", "success_deep_bg", 4.5),
        ("danger", "danger_deep_bg", 4.5),
        ("warn", "warn_deep_bg", 4.5),
        ("success_bright", "success_status_bg", 4.5),
        ("danger_bright", "danger_status_bg", 4.5),
        ("info_bright", "info_deep_bg", 4.5),
    ],
)
def test_colour_pairs_stay_readable(token, against, floor):
    for palette_id, mode in COMBOS:
        tokens = theme.tokens_for(palette_id, mode)
        ratio = theme.contrast_ratio(getattr(tokens, token), getattr(tokens, against))
        assert ratio >= floor, f"{palette_id}/{mode}: {token} on {against} is {ratio:.2f}"


def test_the_shipped_look_keeps_its_accent_and_a_neutral_page():
    """nudo-ungu dark is the theme a fresh install opens with; its signature stays."""
    tokens = theme.tokens_for(theme.DEFAULT_PALETTE, theme.MODE_DARK)
    assert tokens.accent == "#7C6CF8"
    assert theme.luminance(tokens.bg) < 0.2


def test_chrome_stays_neutral_and_lets_the_accent_be_the_colour():
    """A page tinted by its own palette reads as broken, not as themed."""
    for palette_id, mode in COMBOS:
        tokens = theme.tokens_for(palette_id, mode)
        for role in ("bg", "bg_inset", "surface", "bg_card", "input", "border", "text", "muted"):
            colour = getattr(tokens, role)
            chroma = QColor(colour).saturationF()
            assert chroma <= 0.20, f"{palette_id}/{mode}: {role} {colour} is too colourful"
        assert QColor(tokens.accent).saturationF() > 0.35, f"{palette_id}/{mode}: no identity"


def test_quiet_labels_sit_a_step_below_the_body_text():
    for palette_id, mode in COMBOS:
        tokens = theme.tokens_for(palette_id, mode)
        gap = abs(QColor(tokens.text).lightnessF() - QColor(tokens.muted).lightnessF())
        assert gap >= 0.16, f"{palette_id}/{mode}: text and muted collapse together"


@pytest.mark.parametrize(
    ("role", "centre", "spread"),
    [("success", 135, 45), ("danger", 5, 30), ("warn", 38, 25), ("info", 210, 40)],
)
def test_status_colours_keep_their_meaning_in_every_theme(role, centre, spread):
    """Green means done and red means late in every palette, or the badges lie."""
    for palette_id, mode in COMBOS:
        hue = QColor(getattr(theme.tokens_for(palette_id, mode), role)).hue()
        distance = min(abs(hue - centre), 360 - abs(hue - centre))
        assert distance <= spread, f"{palette_id}/{mode}: {role} drifted to {hue} degrees"


def test_the_ramp_is_one_colour_getting_quieter():
    tokens = theme.set_active("bordeaux-teal", theme.MODE_DARK)
    try:
        steps = [theme.ramp(index, 4) for index in range(4)]
        assert len(set(steps)) == 4
        assert QColor(steps[0]).saturationF() > QColor(steps[-1]).saturationF()
        for step in steps:
            assert theme.contrast_ratio(tokens.text, step) >= 3.0, f"{step} too faint to label"
    finally:
        theme.set_active(theme.DEFAULT_PALETTE, theme.MODE_DARK)


def test_unknown_preferences_fall_back_to_the_shipped_theme():
    assert theme.palette_id("tema-yang-dihapus") == theme.DEFAULT_PALETTE
    assert theme.palette_id(None) == theme.DEFAULT_PALETTE
    assert theme.mode_choice("terang-sekali") == theme.MODE_SYSTEM
    assert theme.mode_choice(theme.MODE_LIGHT) == theme.MODE_LIGHT
    assert theme.tokens_for("tema-yang-dihapus", "terang-sekali") is theme.tokens_for(
        theme.DEFAULT_PALETTE, theme.resolve_mode(theme.MODE_SYSTEM)
    )


def test_system_mode_follows_windows(monkeypatch):
    monkeypatch.setattr(theme, "system_is_light", lambda: True)
    assert theme.resolve_mode(theme.MODE_SYSTEM) == theme.MODE_LIGHT
    monkeypatch.setattr(theme, "system_is_light", lambda: False)
    assert theme.resolve_mode(theme.MODE_SYSTEM) == theme.MODE_DARK
    # A chosen mode is a choice, not a suggestion.
    assert theme.resolve_mode(theme.MODE_LIGHT) == theme.MODE_LIGHT


def test_the_native_palette_matches_the_active_tokens():
    tokens = theme.tokens_for("graphite-gold", theme.MODE_LIGHT)
    palette = theme.build_palette(tokens)
    assert palette.color(QPalette.ColorRole.Window).name().upper() == tokens.bg


def test_paint_replays_a_widgets_own_colours_after_a_switch(qapp):
    """#D4AA7D is a legacy hex the table reroutes to the accent role, so what the
    widget ends up wearing is whatever the theme in force calls the accent."""
    label = QLabel()
    try:
        theme.set_active(theme.DEFAULT_PALETTE, theme.MODE_DARK)
        theme.paint(label, "color: #D4AA7D;")
        assert label.styleSheet() == f"color: {theme.active().accent};"

        theme.set_active("graphite-gold", theme.MODE_DARK)
        theme.repolish(label)
        assert label.styleSheet() == f"color: {theme.active().accent};"
    finally:
        theme.set_active(theme.DEFAULT_PALETTE, theme.MODE_DARK)


def test_inline_colours_in_the_window_are_all_themeable():
    """A hardcoded colour that no token knows about would survive every theme switch."""
    untracked: list[str] = []
    for node in ast.walk(ast.parse(MAIN_WINDOW.read_text(encoding="utf-8"))):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "paint"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "theme"
            and len(node.args) == 2
        ):
            continue
        for literal in _literals(node.args[1]):
            for hexed in HEX_PATTERN.findall(literal):
                if hexed.lower() not in theme.HEX_TO_TOKEN:
                    untracked.append(f"line {node.lineno}: #{hexed}")
    assert untracked == []
