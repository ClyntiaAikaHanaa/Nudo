"""Colour tokens, palettes and the stylesheet renderer for SmartPlanner.

Everything the app paints comes from one Tokens object, so switching a theme is
one dictionary lookup plus a stylesheet rebuild.  Only ten colours are authored
per palette; the rest are derived so a new palette cannot forget a hover state.
"""

from __future__ import annotations

import re
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from string import Template

from PyQt6.QtCore import QBuffer, QIODevice, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QImage, QImageReader, QPainter, QPalette, QPixmap
from PyQt6.QtWidgets import QGraphicsDropShadowEffect, QWidget

MODE_DARK = "dark"
MODE_LIGHT = "light"
MODE_SYSTEM = "system"
MODE_CHOICES = (MODE_SYSTEM, MODE_LIGHT, MODE_DARK)

DEFAULT_PALETTE = "nudo-ungu"

# The app's typographic ladder and corner vocabulary. Every font-size and
# border-radius in a stylesheet comes from here: a size that is not a rung of
# the ladder does not exist, which is what keeps twelve theme combinations
# from drifting apart one half-pixel at a time.
FONT_FAMILY = '"Segoe UI Variable Text", "Segoe UI", sans-serif'

TYPE_SCALE: dict[str, str] = {
    "fs_hero": "44px",
    "fs_display": "34px",
    "fs_stat": "26px",
    "fs_title": "22px",
    "fs_heading": "18px",
    "fs_subheading": "15px",
    "fs_body": "13px",
    "fs_small": "12px",
    "fs_caption": "11px",
    "fs_micro": "10px",
}

RADIUS: dict[str, str] = {
    "r_bar": "3px",
    "r_sm": "6px",
    "r_md": "8px",
    "r_lg": "12px",
    "r_round": "14px",
    "r_circle": "18px",
}

# Proximity is the cheapest way to make a page read as groups instead of rows: a
# card's own contents sit tighter than the air between two cards. The widest rung
# is the page gutter every title already lines up on, so layouts and stylesheets
# pull the same number instead of one widget inventing a near-miss.
SPACING: dict[str, int] = {"s_inline": 8, "s_inner": 12, "s_block": 16, "s_gap": 24}

SCALE_VARS: dict[str, str] = {
    **TYPE_SCALE,
    **RADIUS,
    "font_family": FONT_FAMILY,
    # The same four gaps, in pixels, so a stylesheet's padding is drawn from the
    # ladder too and not invented one widget at a time.
    **{key: f"{value}px" for key, value in SPACING.items()},
}


def mix(left: str, right: str, ratio: float) -> str:
    """Blend two colours; ratio 0 keeps left, ratio 1 keeps right."""
    a, b = QColor(left), QColor(right)
    channels = []
    for part in ("red", "green", "blue"):
        start, end = getattr(a, part)(), getattr(b, part)()
        channels.append(round(start + (end - start) * ratio))
    return QColor(*channels).name().upper()


def with_alpha(color: str, alpha: float) -> str:
    """A token colour as a translucent QSS rgba(), so a surface can let the GPU layer show through."""
    value = QColor(color)
    return f"rgba({value.red()}, {value.green()}, {value.blue()}, {alpha})"


def luminance(color: str) -> float:
    """WCAG relative luminance, so the contrast gate means what it says."""
    value = QColor(color)
    parts = []
    for channel in (value.red(), value.green(), value.blue()):
        srgb = channel / 255
        parts.append(srgb / 12.92 if srgb <= 0.03928 else ((srgb + 0.055) / 1.055) ** 2.4)
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def contrast_ratio(left: str, right: str) -> float:
    """WCAG-style contrast, used by the tests to keep every theme readable."""
    first, second = sorted((luminance(left), luminance(right)), reverse=True)
    return (first + 0.05) / (second + 0.05)


def tinted(colour: str, hue: str, amount: float) -> str:
    """``colour`` flattened to a grey, then given back ``amount`` of the theme's hue.

    Both halves are set to the same HSL lightness first, so tinting only ever
    changes how colourful a surface is -- never how high it sits in the ladder.
    """
    grey = QColor(colour)
    grey.setHsl(grey.hue(), 0, grey.lightness())
    carry = QColor(hue)
    carry.setHsl(carry.hue(), carry.saturation(), grey.lightness())
    return mix(grey.name(QColor.NameFormat.HexRgb), carry.name(QColor.NameFormat.HexRgb), amount)


def legible(colour: str, background: str, ratio: float = 3.0) -> str:
    """Push a colour toward white or black until it reads on ``background``."""
    step = "#FFFFFF" if luminance(background) < 0.5 else "#000000"
    for _ in range(24):
        if contrast_ratio(colour, background) >= ratio:
            return colour
        colour = mix(colour, step, 0.05)
    return colour


@dataclass(frozen=True)
class Base:
    """The ten colours a designer actually picks for one mode of one palette."""

    bg: str
    surface: str
    border: str
    text: str
    muted: str
    accent: str
    success: str
    danger: str
    warn: str
    info: str


@dataclass(frozen=True)
class Tokens:
    """Every colour the stylesheet can ask for."""

    bg: str
    bg_inset: str
    bg_card: str
    surface: str
    surface_deep: str
    input: str
    border: str
    border_soft: str
    border_strong: str
    border_accent: str
    border_accent_strong: str
    hover: str
    hover_neutral: str
    row_hover: str
    row_active: str
    accent_deep_bg: str
    emphasis_bg: str
    text: str
    muted: str
    accent: str
    accent_hover: str
    ink: str
    success: str
    success_soft: str
    success_bright: str
    success_deep_bg: str
    success_status_bg: str
    success_border: str
    danger: str
    danger_bright: str
    danger_deep_bg: str
    danger_status_bg: str
    danger_border: str
    warn: str
    warn_deep_bg: str
    warn_border: str
    info: str
    info_soft: str
    info_bright: str
    info_deep_bg: str
    info_border: str
    disabled: str
    nav_pill: str
    nav_pill_text: str
    nav_hover: str
    panel_soft: str
    status_soft: str
    track: str


# The surfaces that sit on the GPU background wear their token colour at partial
# opacity. The names live in SCALE_VARS so the sheet stays fully tokenised, and
# render_qss recomputes them from whichever tokens are in force.
SURFACE_ALPHAS: dict[str, tuple[str, float]] = {
    "bg_card_alpha": ("bg_card", 0.84),
    "surface_alpha": ("surface", 0.90),
}


def _alpha_vars(tokens: Tokens) -> dict[str, str]:
    return {
        name: with_alpha(getattr(tokens, role), alpha)
        for name, (role, alpha) in SURFACE_ALPHAS.items()
    }


def ink_for(accent: str) -> str:
    """The colour of text sitting on the accent, whichever side reads better."""
    lighter, darker = mix(accent, "#FFFFFF", 0.94), mix(accent, "#000000", 0.90)
    return lighter if contrast_ratio(lighter, accent) >= contrast_ratio(darker, accent) else darker


# Status colours mean the same thing in every palette -- green is done, red is
# late -- but each palette authors its own weight of that meaning, so a theme's
# danger chip carries the red its picker promised instead of one global red.

# How much of the palette's hue the neutral parts of the interface are allowed to
# carry.  Chrome stays grey-ish so the accent is the only thing that reads as colour.
TINT_CHROME = 0.10


def _status(colour: str, hue: str, dark: bool, background: str) -> str:
    """One palette-authored semantic colour, leaning into the theme and then made readable."""
    colour = mix(colour, hue, 0.16 if dark else 0.10)
    colour = mix(colour, "#FFFFFF" if dark else "#000000", 0.14 if dark else 0.10)
    return legible(colour, background, 3.0)


def derive(base: Base, tint: float = TINT_CHROME, tint_hue: str | None = None) -> Tokens:
    """Expand the ten authored colours into the full token set.

    The palette's hue is spent on the accent and the status colours; backgrounds,
    borders and body text are pulled back to a near-neutral of the same lightness,
    so a page never ends up tinted butter-yellow or flooded with its own hue.
    ``tint_hue`` lets the chrome carry a second colour from the palette -- the one
    behind the accent -- so a theme stays recognisable without being painted over.
    """
    dark = luminance(base.bg) < 0.5
    hue = base.accent
    chrome = tint_hue or base.accent
    bg = tinted(base.bg, chrome, tint)
    surface = tinted(base.surface, chrome, tint * 0.85)
    border = tinted(base.border, chrome, min(0.30, tint * 1.2))
    text = tinted(base.text, chrome, tint * 0.9)
    accent = legible(base.accent, bg, 3.0)
    # A quiet label has to sit a visible step below the body text; two authored
    # swatches can share a lightness, and then the page loses its hierarchy.
    muted = tinted(base.muted, chrome, tint * 0.75)
    if abs(QColor(muted).lightnessF() - QColor(text).lightnessF()) < 0.16:
        muted = mix(text, bg, 0.40)
    muted = legible(muted, bg, 3.0)
    success = _status(base.success, hue, dark, bg)
    danger = _status(base.danger, hue, dark, bg)
    warn = _status(base.warn, hue, dark, bg)
    info = _status(base.info, hue, dark, bg)
    chip_bg = 0.12 if dark else 0.20
    chip_border = 0.28 if dark else 0.42
    # Panels and fields sit above the page, so they lift away from the background:
    # barely lighter in a dark theme, close to the surface colour in a light one.
    raised = text if dark else surface
    bg_card = mix(bg, raised, 0.10 if dark else 0.75)
    # The card carries a whisper of the palette's hue so a theme stays
    # recognisable in its body, not only in the accent and the picker preview.
    bg_card = tinted(bg_card, chrome, tint * 0.5)
    # Quiet labels and status text live on cards and chips as often as on the
    # page, so those surfaces join the readability floor instead of only bg.
    info = legible(info, bg_card, 3.0)
    muted = legible(muted, bg_card, 3.0)
    success_deep_bg = mix(bg, success, chip_bg)
    danger_deep_bg = mix(bg, danger, chip_bg)
    warn_deep_bg = mix(bg, warn, chip_bg)
    info_deep_bg = mix(bg, info, chip_bg)
    success = legible(success, success_deep_bg, 4.5)
    danger = legible(danger, danger_deep_bg, 4.5)
    warn = legible(warn, warn_deep_bg, 4.5)
    # Chip text has to read on its own chip in both modes: lifted toward white
    # in a dark theme, pressed toward black in a light one.
    chip_lift = "#FFFFFF" if dark else "#000000"
    success_chip = legible(mix(success, chip_lift, 0.30), success_deep_bg, 4.5)
    danger_chip = legible(mix(danger, chip_lift, 0.25), danger_deep_bg, 4.5)
    info_chip = legible(mix(info, chip_lift, 0.35), info_deep_bg, 4.5)
    # A row that is hovered or open is tinted *on the card it lives in*, because
    # the page's own hover colour is mixed against the page and simply vanishes
    # once it is painted onto a panel.
    #
    # The navigation column is the quietest place in the app, so its washes are
    # the faintest ones: the open page is named by a whisper of accent behind the
    # label rather than a block of colour that competes with the page itself.
    nav_pill = mix(surface, accent, 0.05 if dark else 0.07)
    panel_soft = mix(surface, accent, 0.03 if dark else 0.045)
    return Tokens(
        bg=bg,
        # An inset is a shallow tray sitting in the card, not a hole in the page:
        # in a dark theme it is lifted a touch toward the text instead of mixed
        # with black, so the box separates its contents without swallowing them.
        bg_inset=mix(bg_card, "#FFFFFF" if dark else "#000000", 0.06 if dark else 0.05),
        bg_card=bg_card,
        surface=surface,
        surface_deep=mix(bg, surface, 0.5),
        input=mix(bg, raised, 0.02 if dark else 0.85),
        border=border,
        border_soft=mix(bg, border, 0.7),
        border_strong=mix(border, text, 0.12 if dark else 0.22),
        border_accent=mix(surface, accent, 0.22 if dark else 0.35),
        border_accent_strong=mix(surface, accent, 0.45 if dark else 0.55),
        hover=mix(surface, accent, 0.05 if dark else 0.16),
        hover_neutral=mix(bg, surface, 0.4),
        row_hover=mix(bg_card, accent, 0.09 if dark else 0.10),
        row_active=mix(bg_card, accent, 0.17 if dark else 0.20),
        accent_deep_bg=mix(surface, accent, 0.10 if dark else 0.22),
        emphasis_bg=mix(bg, accent, 0.06 if dark else 0.18),
        text=text,
        muted=muted,
        accent=accent,
        accent_hover=mix(accent, "#000000" if dark else "#FFFFFF", 0.16),
        ink=ink_for(accent),
        success=success,
        success_soft=mix(success, "#000000", 0.07),
        success_bright=success_chip,
        success_deep_bg=success_deep_bg,
        success_status_bg=success_deep_bg,
        success_border=mix(bg, success, chip_border),
        danger=danger,
        danger_bright=danger_chip,
        danger_deep_bg=danger_deep_bg,
        danger_status_bg=danger_deep_bg,
        danger_border=mix(bg, danger, chip_border),
        warn=warn,
        warn_deep_bg=warn_deep_bg,
        warn_border=mix(bg, warn, chip_border),
        info=info,
        info_soft=mix(info, "#FFFFFF", 0.18),
        info_bright=info_chip,
        info_deep_bg=info_deep_bg,
        info_border=mix(bg, info, chip_border),
        disabled=mix(muted, bg, 0.5),
        nav_pill=nav_pill,
        nav_pill_text=legible(mix(accent, chip_lift, 0.18), nav_pill, 4.5),
        nav_hover=mix(surface, accent, 0.03 if dark else 0.045),
        panel_soft=panel_soft,
        status_soft=mix(surface, success, 0.06 if dark else 0.09),
        track=mix(surface, border, 0.55 if dark else 0.45),
    )


@dataclass(frozen=True)
class Palette:
    """One selectable theme.

    ``tint`` is how much colour the neutral chrome may carry; ``tint_hue`` is the
    colour it carries, which is the palette's second voice rather than its accent
    so that a theme reads as a place, not as a wall of one hue.
    """

    id: str
    label: str
    dark: Base
    light: Base
    tint: float = TINT_CHROME
    tint_hue: str = ""


PALETTES: dict[str, Palette] = {
    "nudo-ungu": Palette(
        id="nudo-ungu",
        label="Nudo Ungu",
        dark=Base(
            bg="#171528", surface="#221F38", border="#332E4E", text="#EFECFB", muted="#A79FC8",
            accent="#7C6CF8", success="#7BD3A0", danger="#E8788A", warn="#F2B84B", info="#8FA2E8",
        ),
        light=Base(
            bg="#F5F4FC", surface="#FFFFFF", border="#DCD7F0", text="#1C1D2B", muted="#5D5878",
            accent="#5B4BD6", success="#2E8C5A", danger="#B0434B", warn="#8A6A00", info="#3D5CA8",
        ),
        tint=0.10,
        tint_hue="#4B3FD1",
    ),
    "amber-malam": Palette(
        id="amber-malam",
        label="Amber Malam",
        dark=Base(
            bg="#272727", surface="#333333", border="#3D3D3D", text="#EFD09E", muted="#B8C4D0",
            accent="#D4AA7D", success="#8CBE8A", danger="#D4A0A0", warn="#FCD34D", info="#8FA6B8",
        ),
        light=Base(
            bg="#F5EFE3", surface="#FFFDF7", border="#DCCFB8", text="#3B2F1E", muted="#7A6A55",
            accent="#7E5522", success="#4B6B3A", danger="#9C3B3B", warn="#8A6520", info="#3F6379",
        ),
        tint=0.14,
    ),
    "hutan-senja": Palette(
        id="hutan-senja",
        label="Hutan Senja",
        dark=Base(
            bg="#0B2410", surface="#17301A", border="#2C4230", text="#F7E6C8", muted="#8FA37F",
            accent="#A78E65", success="#7FBF8E", danger="#672625", warn="#D9A441", info="#7FA0BE",
        ),
        light=Base(
            bg="#EFF2E4", surface="#FBFCF5", border="#C9CFB4", text="#16240F", muted="#4E6340",
            accent="#2F5D2A", success="#3A7040", danger="#8C3A34", warn="#7A5A28", info="#3A5468",
        ),
        tint=0.10,
        tint_hue="#0A460D",
    ),
    "neon-listrik": Palette(
        id="neon-listrik",
        label="Neon Listrik",
        dark=Base(
            bg="#0D0624", surface="#1F1A33", border="#3A2E5C", text="#F3FAE1", muted="#B9A0FF",
            accent="#C04CFD", success="#7EF29A", danger="#FC6D7B", warn="#FFD166", info="#7B8BFF",
        ),
        light=Base(
            bg="#F3FAE1", surface="#FFFFFF", border="#DCD3F2", text="#2A0B5E", muted="#6B3FA0",
            accent="#7A1FE0", success="#4C8A2E", danger="#D02A4A", warn="#B4890A", info="#3D63FF",
        ),
        tint=0.10,
        tint_hue="#5E2BFF",
    ),
    "graphite-gold": Palette(
        id="graphite-gold",
        label="Graphite Gold",
        dark=Base(
            bg="#343434", surface="#404040", border="#4E4E4E", text="#F7FFF7", muted="#85BCD4",
            accent="#FFE66D", success="#9DC5D4", danger="#E08A8A", warn="#F0B45C", info="#6CA6C1",
        ),
        light=Base(
            bg="#F7FFF7", surface="#FFFFFF", border="#CBD6D2", text="#232323", muted="#3E6E88",
            accent="#8A6C00", success="#2E8C5A", danger="#B0434B", warn="#8A6A00", info="#2F3061",
        ),
        tint=0.05,
        tint_hue="#2F3061",
    ),
    "bordeaux-teal": Palette(
        id="bordeaux-teal",
        label="Bordeaux Teal",
        dark=Base(
            bg="#111F23", surface="#1E3238", border="#2F4A52", text="#FFF3B0", muted="#8FA9B0",
            accent="#E09F3E", success="#5FB0A6", danger="#9E2A2B", warn="#D9A441", info="#5F8FC0",
        ),
        light=Base(
            bg="#FFF9E0", surface="#FFFDF3", border="#D9CBA6", text="#23343A", muted="#4A6A72",
            accent="#8C5809", success="#1F6E62", danger="#540B0E", warn="#8A5A10", info="#335C67",
        ),
        tint=0.10,
        tint_hue="#335C67",
    ),
    "dusk-teal": Palette(
        id="dusk-teal",
        label="Dusk Teal",
        dark=Base(
            bg="#1B1D2D", surface="#2A2D42", border="#3D4160", text="#F4EDED", muted="#A99A8C",
            accent="#F9DB6D", success="#4FA8A3", danger="#D08A93", warn="#E0A83E", info="#7C86C4",
        ),
        light=Base(
            bg="#F4EDED", surface="#FFFFFF", border="#D8CFCB", text="#2A2E44", muted="#5E6A85",
            accent="#7A5F08", success="#2C7A76", danger="#A8505C", warn="#8A6A20", info="#464D77",
        ),
        tint=0.08,
        tint_hue="#36827F",
    ),
}


def palette_id(value: str | None) -> str:
    """A stored preference may name a palette that no longer exists."""
    return value if value in PALETTES else DEFAULT_PALETTE


def mode_choice(value: str | None) -> str:
    """Follow Windows unless the stored preference names a mode we know."""
    return value if value in MODE_CHOICES else MODE_SYSTEM


def system_is_light() -> bool:
    """Ask Windows for the app-level light/dark choice; assume dark when unknown."""
    try:
        import winreg
    except ImportError:
        return False
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
    except OSError:
        return False
    return bool(value)


def resolve_mode(preference: str | None) -> str:
    if preference == MODE_LIGHT or preference == MODE_DARK:
        return preference
    return MODE_LIGHT if system_is_light() else MODE_DARK


_CACHE: dict[tuple[str, str], Tokens] = {}


def tokens_for(preference_palette: str | None, preference_mode: str | None) -> Tokens:
    """Tokens for a stored preference, with the mode resolved against Windows."""
    chosen = palette_id(preference_palette)
    mode = resolve_mode(preference_mode)
    cached = _CACHE.get((chosen, mode))
    if cached is None:
        palette = PALETTES[chosen]
        base = palette.dark if mode == MODE_DARK else palette.light
        cached = derive(base, palette.tint, palette.tint_hue or None)
        _CACHE[(chosen, mode)] = cached
    return cached


_ACTIVE = tokens_for(DEFAULT_PALETTE, MODE_DARK)
SCALE_VARS.update(_alpha_vars(_ACTIVE))


def active() -> Tokens:
    """The tokens the widgets currently on screen were painted with."""
    return _ACTIVE


def set_active(preference_palette: str | None, preference_mode: str | None) -> Tokens:
    global _ACTIVE
    _ACTIVE = tokens_for(preference_palette, preference_mode)
    return _ACTIVE


def background_ramp(tokens: Tokens | None = None) -> list[str]:
    """The GPU background's four-stop ramp (dark to bright), drawn from the theme so the glow carries the accent."""
    active = tokens or _ACTIVE
    return [active.bg, active.surface, mix(active.surface, active.accent, 0.5), active.accent]


def ramp(index: int, count: int) -> str:
    """One step of the accent's own scale, strongest first.

    A row of related values reads as one measurement this way; four different
    palette colours in the same row reads as four unrelated things.
    """
    tokens = _ACTIVE
    depth = 0.30 - 0.20 * (index / max(count - 1, 1))
    return mix(tokens.surface, tokens.accent, depth)


def render_qss(tokens: Tokens | None = None) -> str:
    active = tokens or _ACTIVE
    return QSS_TEMPLATE.substitute({**asdict(active), **SCALE_VARS, **_alpha_vars(active)})


def asdict(tokens: Tokens) -> dict[str, str]:
    return {field: getattr(tokens, field) for field in tokens.__dataclass_fields__}


# Every colour the widgets were written with before themes existed, keyed by the
# role it plays.  substitute() reroutes the colours theme.paint() remembers so a
# switch can rebuild every inline stylesheet from the same recipe.
HEX_TO_TOKEN: dict[str, str] = {
    "272727": "bg", "202020": "bg_inset", "222222": "bg_inset", "232323": "bg_inset",
    "242424": "bg_inset", "252525": "bg_inset", "25282a": "bg_inset",
    "282828": "bg_card", "292929": "bg_card", "2a2a2a": "input", "2b2b2b": "hover_neutral",
    "2d2d2d": "surface_deep", "333333": "surface", "363636": "border_soft", "383838": "border_soft",
    "3a3a3a": "border_soft", "3b3b3b": "border_soft", "363d42": "border", "3d3d3d": "border",
    "444444": "border_strong", "4a4a4a": "border_strong",
    "3a3530": "hover", "332f2b": "hover", "38322b": "hover",
    "3d3530": "accent_deep_bg", "3d2f23": "emphasis_bg", "2c2925": "emphasis_bg",
    "554a3e": "border_accent", "5a4b3b": "border_accent", "8c7355": "border_accent",
    "7d5a37": "border_accent_strong",
    "666666": "disabled", "6a6a6a": "disabled", "888888": "disabled", "8a8a8a": "disabled",
    "efd09e": "text", "b8c4d0": "muted", "d4aa7d": "accent", "c49a6d": "accent_hover",
    "e8c9a0": "accent", "ffffff": "ink",
    "d2d8b3": "success", "c5c9a5": "success_soft", "6ee7b7": "success_bright",
    "2d3a30": "success_deep_bg", "3d4a3d": "success_deep_bg", "183324": "success_status_bg",
    "236540": "success_border",
    "d4a0a0": "danger", "fc8181": "danger_bright", "fca5a5": "danger_bright",
    "3d2a2a": "danger_deep_bg", "3b1717": "danger_status_bg", "792525": "danger_border",
    "fcd34d": "warn", "3b2a14": "warn_deep_bg", "784f18": "warn_border",
    "8fa6b8": "info", "90a9b7": "info_soft", "90cdf4": "info_bright", "a0c0d6": "info_bright",
    "667085": "info", "4a6572": "info_border", "262c33": "info_deep_bg", "324759": "info_border",
}

_HEX_PATTERN = re.compile(r"#([0-9a-fA-F]{6})\b")


def substitute(text: str) -> str:
    """Rewrite the colours a widget was hardcoded with into the active theme's."""
    values = asdict(_ACTIVE)
    return _HEX_PATTERN.sub(
        lambda match: values.get(HEX_TO_TOKEN.get(match.group(1).lower(), ""), match.group(0)),
        text,
    )


# Widgets that colour themselves keep their raw CSS in a dynamic property, so one
# walk of the tree can redo every inline sheet, glyph and palette after a switch.
_STYLE_PROPERTY = "smartplanerThemeStyle"
_REPLAY_PROPERTY = "smartplanerThemeReplay"


def resolve(css: str) -> str:
    """A stylesheet recipe: legacy hexes rerouted to the theme, tokens filled.

    Colour tokens name the active theme's palette, scale tokens the ladder, so
    an inline sheet can ask for either and still replay correctly on a switch.
    """
    return Template(substitute(css)).safe_substitute(
        {**asdict(_ACTIVE), **SCALE_VARS, **_alpha_vars(_ACTIVE)}
    )


def paint(widget: QWidget, css: str) -> None:
    """A widget's own stylesheet, remembered so a theme change can replay it."""
    widget.setProperty(_STYLE_PROPERTY, css)
    widget.setStyleSheet(resolve(css))


def paint_ramp(widget: QWidget, css: str, index: int, count: int) -> None:
    """A stylesheet whose ``${step}`` is one rung of the accent's ramp.

    The rung is computed from whichever theme is active when the widget is
    repainted, so a ramp survives a theme switch without remembering colours.
    """

    def repaint(target: QWidget) -> None:
        resolved = Template(substitute(css)).substitute(
            step=ramp(index, count), **asdict(_ACTIVE), **SCALE_VARS
        )
        target.setStyleSheet(resolved)

    remember(widget, repaint)
    repaint(widget)


def paint_rich_text(label: QWidget, html: str) -> None:
    """Rich text colours itself, so remember its source and recolour it on a switch."""

    def repaint(target: QWidget) -> None:
        target.setText(resolve(html))

    remember(label, repaint)
    repaint(label)


def elevate(widget: QWidget, strength: float = 1.0) -> None:
    """Lift a card off the page.

    QSS has no box-shadow, so this is a real graphics effect -- and its ink is
    mixed from whichever background is active, because a shadow that reads on a
    dark page is invisible on a light one.
    """

    def repaint(target: QWidget) -> None:
        dark = luminance(_ACTIVE.bg) < 0.5
        effect = QGraphicsDropShadowEffect(target)
        effect.setBlurRadius(int(26 * strength))
        effect.setOffset(0.0, 4.0 * strength)
        effect.setColor(QColor(mix(_ACTIVE.bg, "#000000", 0.72 if dark else 0.45)))
        target.setGraphicsEffect(effect)

    remember(widget, repaint)
    repaint(widget)


def remember(widget: QWidget, replay: Callable[[QWidget], None]) -> None:
    """Register a recipe for colours baked into a widget at build time.

    ``replay`` is handed the widget when it runs, so the closure never holds a
    reference back to it and a widget that is destroyed cannot leak its recipe.
    """
    owner = weakref.ref(widget)

    def replay_once() -> None:
        target = owner()
        if target is not None:
            replay(target)

    replays = list(widget.property(_REPLAY_PROPERTY) or ())
    replays.append(replay_once)
    widget.setProperty(_REPLAY_PROPERTY, replays)


def repolish(root: QWidget) -> None:
    """Re-run every remembered colour decision below ``root``, in place."""
    for widget in (root, *root.findChildren(QWidget)):
        css = widget.property(_STYLE_PROPERTY)
        if isinstance(css, str):
            widget.setStyleSheet(resolve(css))
        for replay in widget.property(_REPLAY_PROPERTY) or ():
            replay()
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)


def tint(pixmap: QPixmap, color: str) -> QPixmap:
    """Recolour a black-and-white asset with the theme colour behind that hex.

    Resolved rather than merely substituted so a caller can ask for a role by name
    ("${accent}") and a replay after a theme switch picks up the new palette.
    """
    if pixmap.isNull():
        return pixmap
    value = QColor(resolve(color))
    colored = QPixmap(pixmap.size())
    colored.fill(Qt.GlobalColor.transparent)
    painter = QPainter(colored)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    painter.drawPixmap(0, 0, pixmap)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.setBrush(value)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRect(pixmap.rect())
    painter.end()
    return colored


def scale_to(pixmap: QPixmap, size: int) -> QPixmap:
    """Fit a square glyph into ``size`` without losing the smooth edges."""
    return pixmap.scaled(
        size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
    )


def tinted_icon(pixmap: QPixmap, color: str, size: int) -> QIcon:
    """A PNG asset recoloured for the active theme, ready to hand to a button or tab."""
    if pixmap.isNull():
        return QIcon()
    return QIcon(scale_to(tint(pixmap, color), size))


def paint_glyph(label: QWidget, icon_path: str, color: str, size: int) -> None:
    """Put a themed PNG on a label and re-tint it whenever the theme changes."""

    def repaint(target: QWidget) -> None:
        pixmap = QPixmap(icon_path)
        if not pixmap.isNull():
            target.setPixmap(scale_to(tint(pixmap, color), size))

    remember(label, repaint)
    repaint(label)


def svg_pixmap(icon_path: str, color: str, size: int) -> QPixmap:
    """A themed SVG asset re-rendered for the active theme at the size asked for.

    An SVG loaded straight into a QPixmap freezes at its own authored scale, so a
    20px button would stretch a 14px bitmap.  The reader re-renders the path at
    twice the target and the smooth downscale keeps the edges crisp.
    """
    reader = QImageReader(icon_path)
    reader.setScaledSize(QSize(size * 2, size * 2))
    image = reader.read()
    if image.isNull():
        return QPixmap()
    return scale_to(tint(QPixmap.fromImage(image), color), size)


def svg_icon(icon_path: str, color: str, size: int) -> QIcon:
    """The same, for a widget that shows the glyph through its QIcon."""
    return QIcon(svg_pixmap(icon_path, color, size))


def paint_svg_glyph(label: QWidget, icon_path: str, color: str, size: int) -> None:
    """Put a themed SVG on a label and re-tint it whenever the theme changes."""

    def repaint(target: QWidget) -> None:
        pixmap = svg_pixmap(icon_path, color, size)
        if not pixmap.isNull():
            target.setPixmap(pixmap)

    remember(label, repaint)
    repaint(label)


def paint_glyph_icon(button: QWidget, icon_path: str, color: str, size: int) -> None:
    """The same, for a widget that shows the glyph through its QIcon."""

    def repaint(target: QWidget) -> None:
        target.setIcon(tinted_icon(QPixmap(icon_path), color, size))

    remember(button, repaint)
    repaint(button)


def brand_colours(accent: str) -> dict[str, str]:
    """The mark's five authored violets, re-expressed in the active accent.

    The fold is the logo, so the asset keeps its two gradients and only changes hue:
    a flat tint would turn the ribbon into one blob and read as a different brand
    on every theme switch.
    """
    return {
        "#8a7bff": accent,
        "#4b3fd1": mix(accent, "#000000", 0.34),
        "#cfc7fd": mix(accent, "#FFFFFF", 0.62),
        "#9a8cfa": mix(accent, "#FFFFFF", 0.34),
        "#7c6cf8": mix(accent, "#FFFFFF", 0.34),
    }


def brand_svg(icon_path: str, color: str) -> str:
    """The logo's markup with its authored palette swapped for theme colours."""
    text = Path(icon_path).read_text(encoding="utf-8")
    for authored, replacement in brand_colours(resolve(color)).items():
        text = text.replace(authored, replacement)
    return text


def brand_pixmap(icon_path: str, size: int, color: str = "${accent}") -> QPixmap:
    """The logo at the theme's colour and its own proportions.

    The glyph helpers above render into a square, which would squash a 100x92 mark,
    and recolour everything to one role, which is what an icon wants and what a
    gradient must not become.
    """
    probe = QImageReader(icon_path)
    bounds = probe.size()
    if bounds.isEmpty():
        return QPixmap()
    width = max(1, round(size * bounds.width() / bounds.height()))
    buffer = QBuffer()
    buffer.setData(brand_svg(icon_path, color).encode("utf-8"))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, b"svg")
    reader.setScaledSize(QSize(width * 2, size * 2))
    image = reader.read()
    buffer.close()
    if image.isNull():
        return QPixmap()
    return QPixmap.fromImage(image).scaled(
        width, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
    )


def brand_icon(icon_path: str, color: str = "${accent}") -> QIcon:
    """The logo as an icon, rendered at every size Windows may ask for.

    A single 64px bitmap is what a minimized window gets shown with, and shrinking
    it to the taskbar's 16px turns the mark into a smudge; each size here comes
    straight from the vector instead.  The mark is 100x92, so it is centred on a
    square canvas -- the shell expects square icons and crops what it gets.
    """
    icon = QIcon()
    for edge in (16, 24, 32, 48, 64, 128, 256):
        pixmap = brand_pixmap(icon_path, edge, color)
        if pixmap.isNull():
            continue
        canvas = QPixmap(edge, edge)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.drawPixmap((edge - pixmap.width()) // 2, (edge - pixmap.height()) // 2, pixmap)
        painter.end()
        icon.addPixmap(canvas)
    return icon


def paint_brand(label: QWidget, icon_path: str, size: int, color: str = "${accent}") -> None:
    """Put the logo on a label and repaint it in the new accent when the theme moves."""

    def repaint(target: QWidget) -> None:
        pixmap = brand_pixmap(icon_path, size, color)
        if not pixmap.isNull():
            target.setPixmap(pixmap)

    remember(label, repaint)
    repaint(label)


PALETTE_ROLES: tuple[tuple[str, str], ...] = (
    ("Window", "bg"),
    ("Base", "input"),
    ("AlternateBase", "surface"),
    ("Text", "text"),
    ("WindowText", "text"),
    ("Button", "surface"),
    ("ButtonText", "text"),
    ("Highlight", "hover"),
    ("HighlightedText", "accent"),
    ("ToolTipBase", "surface"),
    ("ToolTipText", "text"),
    ("PlaceholderText", "muted"),
)


def build_palette(tokens: Tokens | None = None) -> QPalette:
    """Qt's own palette, so menus and file dialogs stop painting themselves white."""
    palette = QPalette()
    values = asdict(tokens or _ACTIVE)
    for role, token in PALETTE_ROLES:
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(values[token]))
    return palette


# The rules below are the app's whole stylesheet with every colour replaced by a
# token and every size drawn from the scales above, so a theme only has to
# answer for the token names it uses and a size only exists as a rung.
QSS_TEMPLATE = Template(
    """
QWidget { font-family: ${font_family}; }
QMainWindow, QWidget#root { background: ${bg}; color: ${text}; }
/* The canvas lets the GPU gradient show between the cards; only the window and
   its root keep an opaque coat as the fallback behind the shader. */
QStackedWidget, QScrollArea, QScrollArea > QWidget#qt_scrollarea_viewport { background: transparent; color: ${text}; }
/* Qt gives the scroll content a stale autoFill palette that would paint a solid block over the shader. */
QScrollArea > QWidget#qt_scrollarea_viewport > QWidget { background: transparent; }
#root { background: ${bg}; color: ${text}; }
#sidebar { background: ${surface_alpha}; border-right: 1px solid ${border}; }
#brand { color: ${text}; font-size: ${fs_heading}; font-weight: 700; letter-spacing: 0.01em; }
#sidebarMuted, #muted { color: ${muted}; }
#sidebarBrandHeader { border-radius: ${r_md}; padding: 4px 2px; }
#sidebarBrandHeader:hover { background: ${hover_neutral}; }
#sidebarNavLabel { color: ${muted}; font-size: ${fs_micro}; font-weight: 600; letter-spacing: 0.14em; padding: 0 12px 8px; }
#navButton { color: ${muted}; background: transparent; border: 1px solid transparent; border-radius: ${r_lg}; padding: 12px 12px; text-align: left; font-size: ${fs_body}; font-weight: 500; }
#navButton:hover { color: ${text}; background: ${nav_hover}; border-color: transparent; }
#navButton:checked { color: ${nav_pill_text}; background: ${nav_pill}; border-color: transparent; font-weight: 600; }
#sidebar[rail="true"] #navButton { padding: 12px 0; text-align: center; }
#sidebarCaption { color: ${muted}; font-size: ${fs_caption}; font-weight: 600; letter-spacing: 0.10em; text-transform: uppercase; }
#sidebarCard { background: ${panel_soft}; border: 0; border-radius: ${r_lg}; }
#sidebarStat { color: ${text}; font-size: ${fs_heading}; font-weight: 700; }
#sidebarStat small { color: ${muted}; font-size: ${fs_caption}; font-weight: 600; }
#sidebarProgressBar { min-height: 6px; max-height: 6px; border: none; border-radius: ${r_bar}; background: ${track}; }
#sidebarProgressBar::chunk { background: ${accent}; border-radius: ${r_bar}; }
#sidebar #statusBadge { color: ${success}; background: ${status_soft}; border: 0; border-radius: ${r_round}; padding: 8px 12px; font-weight: 600; }
#sidebar #statusBadgeInactive { color: ${muted}; background: ${panel_soft}; border: 0; border-radius: ${r_round}; padding: 8px 12px; }
#sidebarSettings { background: transparent; border: 0; border-radius: ${r_sm}; padding: 0; }
#sidebarSettings:hover { background: ${hover}; }
#sidebarSettings:checked { background: ${hover}; }
#pageTitle { color: ${text}; font-size: ${fs_title}; font-weight: 700; min-height: 44px; }
#card { background: ${bg_card_alpha}; border: 0; border-radius: ${r_lg}; padding: 8px; }
#cardHeading { color: ${muted}; font-size: ${fs_body}; font-weight: 600; letter-spacing: 1px; }
#metricValue { color: ${text}; font-size: ${fs_stat}; font-weight: 700; }
#scheduleRow { border-top: 1px solid ${border}; padding: 2px 0; }
#taskRow { background: ${bg_card}; border: 0; border-radius: ${r_lg}; }
#locationRow { background: ${bg_card}; border: 0; border-radius: ${r_md}; }
#taskContent { background: ${surface}; color: ${text}; }
#taskActions { background: ${surface}; }
#timeLabel { color: ${muted}; min-width: 112px; }
#chip { background: ${hover}; color: ${accent}; border-radius: ${r_md}; padding: 4px 8px; }
#warningChip { background: ${accent_deep_bg}; color: ${accent}; border-radius: ${r_md}; padding: 4px 8px; }
#sourceChip { background: ${success_deep_bg}; color: ${success}; border-radius: ${r_md}; padding: 4px 8px; }
#courseChip { background: ${hover}; color: ${accent}; border-radius: ${r_md}; padding: 4px 8px; }
#missingChip { background: ${accent_deep_bg}; color: ${accent}; border-radius: ${r_md}; padding: 4px 8px; }
#freeSlot { background: ${accent_deep_bg}; border-radius: ${r_md}; padding: 4px; color: ${accent}; }
#primary { background: ${accent}; color: ${ink}; border: 0; border-radius: ${r_md}; padding: 8px 14px; font-weight: 600; }
#secondary { background: ${surface}; color: ${accent}; border: 1px solid ${border_strong}; border-radius: ${r_md}; padding: 8px 12px; }
#danger { background: ${danger_deep_bg}; color: ${danger}; border: 0; border-radius: ${r_sm}; padding: 6px 10px; }
/* A card's action waits in the corner and only steps forward when asked. */
#ghostAction, #taskLinkBtn, #todayRefreshBtn, #todaySecondaryBtn { background: transparent; color: ${muted}; border: 0; border-radius: ${r_md}; padding: 6px 12px; font-size: ${fs_small}; font-weight: 600; }
#ghostAction:hover, #taskLinkBtn:hover, #todayRefreshBtn:hover, #todaySecondaryBtn:hover { background: ${accent_deep_bg}; color: ${accent}; }
#ghostAction:pressed, #taskLinkBtn:pressed, #todayRefreshBtn:pressed, #todaySecondaryBtn:pressed { background: ${emphasis_bg}; color: ${accent}; }
#ghostAction:disabled, #taskLinkBtn:disabled, #todayRefreshBtn:disabled, #todaySecondaryBtn:disabled { color: ${disabled}; background: transparent; }
#pageActionBtn { background: ${surface}; color: ${accent}; border: 1px solid ${border_strong}; border-radius: ${r_md}; padding: 0; }
#pageActionBtn:hover { background: ${hover}; border-color: ${accent}; }
#pageActionBtnPrimary { background: ${accent}; color: ${ink}; border: 0; border-radius: ${r_md}; padding: 0; font-weight: 600; }
#pageActionBtnPrimary:hover { background: ${accent_hover}; }
/* A QPushButton has no alignment property to set through qproperty, and the
   glyph inside each one is already centred by the stretches around it. */

/* === Settings Tabs === */
#settingsTabs { background: transparent; border: 0; }
/* The bar and the pages sit straight on the GPU background: any coat here reads
   as a black slab behind the tabs and cards once the gradient shows elsewhere.
   The pane's own coat is cleared in _settings_page via WA_StyledBackground. */
#settingsTabs QTabBar { background: transparent; border: 0; }
#settingsTabPage { background: transparent; }
/* Overlapping borders keep one crisp divider; a positive gap let the tabs'
   antialiased edges fill the space between them with a dark wedge. */
#settingsTabs QTabBar::tab { background: ${surface}; color: ${muted}; border: 1px solid ${border}; border-bottom: 0; border-top-left-radius: ${r_lg}; border-top-right-radius: ${r_lg}; padding: 10px 18px; margin-right: -1px; font-size: ${fs_body}; font-weight: 500; }
#settingsTabs QTabBar::tab:selected { background: ${surface_deep}; color: ${accent}; border-bottom: 0; font-weight: 600; }
#settingsTabs QTabBar::tab:hover { background: ${hover}; color: ${text}; }
#settingsTabs QTabBar::tab:!selected { background: ${surface}; }
#settingsTabs QTabBar::tab:first { margin-left: 0; }
#settingsTabs QTabBar::tab:last { margin-right: 0; }
#settingsTabs QTabBar::tab:selected { border-color: ${accent}; border-bottom-color: transparent; }
#settingsTabs QTabBar::tab:!selected { margin-top: 2px; }

/* === Theme Picker === */
#themeChoice { background: transparent; border: 0; padding: 0; }
#themeName { color: ${text}; font-size: ${fs_body}; font-weight: 600; }

/* === Settings Section Cards === */
#sectionCard { background: ${bg_card_alpha}; border: 0; border-radius: ${r_lg}; padding: 16px; }
#sectionIcon { color: ${accent}; font-size: 20px; background: ${hover}; border-radius: ${r_md}; qproperty-alignment: AlignCenter; }
#sectionTitle { color: ${text}; font-size: ${fs_subheading}; font-weight: 700; }
#sectionCard[dimmed="true"] { background: ${input}; border-color: ${surface}; }
#sectionCard[dimmed="true"] #sectionTitle { color: ${disabled}; }
#sectionDivider { background: ${border}; }

/* === Setting Items === */
#settingItem { padding: 12px 0; border-bottom: 1px solid ${border}; }
#settingItem:last-child { border-bottom: 0; }
#settingLabel { color: ${text}; font-size: ${fs_body}; font-weight: 600; }
#settingDesc { color: ${muted}; font-size: ${fs_caption}; }
#settingValue { color: ${accent}; font-size: ${fs_body}; font-weight: 600; }

/* === Status Badges === */
#statusBadge { color: ${success}; font-size: ${fs_small}; font-weight: 600; background: ${success_deep_bg}; border-radius: ${r_sm}; padding: 6px 10px; }
#statusBadgeInactive { color: ${muted}; font-size: ${fs_small}; font-weight: 500; background: ${surface}; border-radius: ${r_sm}; padding: 6px 10px; }
#statusBadge #statusBadgeText { color: ${success}; font-size: ${fs_small}; font-weight: 600; background: transparent; border: 0; }
#statusBadgeInactive #statusBadgeText { color: ${muted}; font-size: ${fs_small}; font-weight: 500; background: transparent; border: 0; }

/* === Quota Bar === */
#quotaBar { background: ${border}; border: 0; border-radius: ${r_md}; text-align: center; }
#quotaBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 ${accent}, stop:1 ${info_soft}); border-radius: ${r_md}; }
#quotaLabel { color: ${muted}; font-size: ${fs_caption}; font-weight: 600; min-width: 50px; }

/* === API Key Input === */
#apiKeyInput { background: ${input}; color: ${text}; border: 1px solid ${border}; border-radius: ${r_md}; padding: 10px 12px; font-size: ${fs_body}; }
#apiKeyInput:focus { border: 2px solid ${accent}; padding: 9px 11px; }
#apiKeyInput:hover { border-color: ${accent}; }
#taskToggle { color: ${accent}; background: ${hover}; border: 0; border-radius: ${r_round}; min-width: 28px; min-height: 28px; }
#completedTaskToggle { color: ${ink}; background: ${success}; border: 0; border-radius: ${r_round}; min-width: 28px; min-height: 28px; font-weight: 700; }
#completedTask { color: ${success}; text-decoration: line-through; }
#taskDescription { color: ${muted}; font-size: ${fs_small}; }
#dueSoon { color: ${accent}; font-size: ${fs_small}; }
#overdue { color: ${danger}; font-size: ${fs_small}; font-weight: 600; }
#completedSource { color: ${success}; font-size: ${fs_small}; font-weight: 600; }
#completedTaskStatus { color: ${success}; font-size: ${fs_small}; font-weight: 600; }
#cancelledSource { color: ${muted}; font-size: ${fs_small}; }
#progressLabel { color: ${text}; font-weight: 600; }
#dialogTitle { color: ${text}; font-size: ${fs_heading}; font-weight: 700; }
#dialogInput { background: ${input}; color: ${text}; border: 1px solid ${border}; border-radius: ${r_md}; padding: 8px; }
#dialogError { color: ${danger}; font-size: ${fs_small}; min-height: 18px; }
#formStatus { color: ${muted}; font-size: ${fs_small}; padding-top: 2px; }
#formStatus[error="true"] { color: ${danger}; }
#formStatus[error="false"] { color: ${success}; }
#syncStatus[error="true"] { color: ${danger}; }
#syncStatus[error="false"] { color: ${success}; }
#progressTrack { min-height: 8px; max-height: 8px; border: 0; border-radius: ${r_bar}; background: ${border}; }
#progressTrack::chunk { background: ${success}; border-radius: ${r_bar}; }
QLineEdit, QTextEdit, QComboBox, QTableWidget, QListWidget { background: ${input}; color: ${text}; border: 1px solid ${border}; border-radius: ${r_md}; padding: 8px; }
QComboBox, QDateTimeEdit, QTimeEdit, QSpinBox, QDoubleSpinBox { background: ${input}; color: ${text}; border: 1px solid ${border}; border-radius: ${r_md}; padding: 8px 10px; min-height: 20px; }
QComboBox:hover, QDateTimeEdit:hover, QTimeEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover { border-color: ${accent}; }
QComboBox:focus, QDateTimeEdit:focus, QTimeEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border: 2px solid ${accent}; padding: 7px 9px; }
QComboBox:disabled, QDateTimeEdit:disabled, QTimeEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled { background: ${bg}; color: ${disabled}; border-color: ${border}; }
QComboBox::drop-down { width: 30px; border: 0; border-left: 1px solid ${border}; background: ${surface}; border-top-right-radius: ${r_md}; border-bottom-right-radius: ${r_md}; }
QComboBox::down-arrow { image: none; width: 0; height: 0; border-left: 5px solid transparent; border-right: 5px solid transparent; border-top: 6px solid ${muted}; }
QComboBox QAbstractItemView { background: ${surface}; color: ${text}; border: 1px solid ${border}; selection-background-color: ${hover}; selection-color: ${accent}; padding: 4px; outline: 0; }
QComboBox QAbstractItemView::item { min-height: 28px; padding: 6px 8px; }
QComboBox QAbstractItemView::item:hover { background: ${hover}; color: ${accent}; }
QDateTimeEdit::up-button, QDateTimeEdit::down-button, QTimeEdit::up-button, QTimeEdit::down-button, QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button { width: 20px; background: ${surface}; border: 0; }
QDateTimeEdit::up-button:hover, QDateTimeEdit::down-button:hover, QTimeEdit::up-button:hover, QTimeEdit::down-button:hover, QSpinBox::up-button:hover, QSpinBox::down-button:hover { background: ${hover}; }
QCheckBox { color: ${text}; spacing: 8px; padding: 4px; }
QCheckBox:disabled { color: ${disabled}; }
QCheckBox::indicator { width: 18px; height: 18px; border: 1px solid ${border}; border-radius: ${r_sm}; background: ${input}; }
QCheckBox::indicator:hover { border-color: ${accent}; }
QCheckBox::indicator:checked { background: ${accent}; border-color: ${accent}; }
QCheckBox::indicator:disabled { background: ${bg}; border-color: ${border}; }
QCalendarWidget { background: ${surface}; color: ${text}; border: 1px solid ${border}; }
QCalendarWidget QWidget { background: ${surface}; color: ${text}; }
QCalendarWidget QToolButton { background: ${surface}; color: ${text}; border: 0; padding: 6px; }
QCalendarWidget QToolButton:hover { background: ${hover}; color: ${accent}; }
QCalendarWidget QMenu { background: ${surface}; color: ${text}; }
QCalendarWidget QSpinBox { background: ${surface}; color: ${text}; border: 0; }
QCalendarWidget QAbstractItemView { background: ${surface}; color: ${text}; selection-background-color: ${accent}; selection-color: ${ink}; }
QTableWidget { background: ${surface}; color: ${text}; border: 0; gridline-color: ${border}; }
QHeaderView::section { background: ${surface}; color: ${muted}; border: 0; border-bottom: 1px solid ${border}; padding: 8px; }
QListWidget { border: 0; }
QScrollArea { border: 0; }
#taskScrollArea { background: ${bg}; border: 0; border-radius: ${r_lg}; }
#taskList { background: transparent; border: 0; padding: 6px; }
QScrollBar:vertical { background: ${bg}; width: 12px; margin: 2px; border-radius: ${r_sm}; }
QScrollBar::handle:vertical { background: ${border_strong}; min-height: 32px; border-radius: ${r_sm}; }
QScrollBar::handle:vertical:hover { background: ${accent}; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: ${bg}; height: 12px; margin: 2px; border-radius: ${r_sm}; }
QScrollBar::handle:horizontal { background: ${border_strong}; min-width: 32px; border-radius: ${r_sm}; }
QScrollBar::handle:horizontal:hover { background: ${accent}; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }
QSlider::groove:horizontal { background: ${border}; height: 6px; border-radius: ${r_bar}; }
QSlider::handle:horizontal { background: ${accent}; width: 16px; margin: -5px 0; border-radius: ${r_md}; }
#chatOverlay { background: transparent; border: 0; }
#chatResizeHandle { background: transparent; border: 0; }
#chatResizeHandle:hover { background: rgba(255, 255, 255, 0.05); }
#chatPanel { background: transparent; border: 0; }
#chatRule { background: ${border_soft}; border: 0; }
#chatTitle { color: ${text}; font-size: ${fs_subheading}; font-weight: 700; background: transparent; }
#chatSubtitle { color: ${muted}; font-size: ${fs_micro}; background: transparent; }
#chatDemo { color: ${success}; font-size: ${fs_caption}; background: rgba(0, 0, 0, 0.22); border: 1px solid rgba(255, 255, 255, 0.05); border-radius: ${r_sm}; padding: ${s_inline}; }
#chatClose { background: transparent; color: ${muted}; border: 0; border-radius: ${r_sm}; font-size: 14px; font-weight: 700; }
#chatClose:hover { background: ${surface}; color: ${danger}; }
#chatScroll { background: transparent; border: 0; }
#chatScroll QScrollBar:vertical { background: transparent; width: 8px; }
#chatScroll QScrollBar::handle:vertical { background: ${border_strong}; border-radius: ${r_sm}; min-height: 20px; }
#chatScroll QScrollBar::handle:vertical:hover { background: ${accent}; }
#chatScroll QScrollBar::add-line, #chatScroll QScrollBar::sub-line { height: 0; }
#chatContent { background: transparent; border: 0; }
#chatBubbleAi { background: ${bg_card_alpha}; border: 1px solid ${border_soft}; border-radius: ${r_lg}; }
#chatBubbleUser { background: ${accent_deep_bg}; border: 1px solid ${border_accent}; border-radius: ${r_lg}; }
#chatSender { color: ${accent}; font-size: ${fs_micro}; font-weight: 700; background: transparent; }
#chatTimestamp { color: ${disabled}; font-size: ${fs_micro}; background: transparent; }
#chatMessage { color: ${text}; font-size: ${fs_small}; background: transparent; }
#chatAvatar { font-size: 16px; }
#chatCopyButton { background: transparent; color: ${muted}; border: 0; border-radius: ${r_sm}; padding: 4px 8px; font-size: ${fs_caption}; }
#chatCopyButton:hover { background: ${surface}; color: ${accent}; }
#typingIndicator { background: ${bg_card_alpha}; border: 1px solid ${border_soft}; border-radius: ${r_lg}; }
#typingLabel { color: ${muted}; font-size: ${fs_small}; font-style: italic; background: transparent; }
#quickPromptsCard { background: rgba(0, 0, 0, 0.22); border: 1px solid rgba(255, 255, 255, 0.05); border-radius: ${r_md}; }
#quickPromptsLabel { color: ${muted}; font-size: ${fs_micro}; font-weight: 700; letter-spacing: 0.08em; padding: 0 ${s_inline}; background: transparent; }
#chatQuickPrompt { background: rgba(255, 255, 255, 0.04); color: ${text}; border: 1px solid rgba(255, 255, 255, 0.08); border-radius: ${r_sm}; padding: 2px ${s_inline}; font-size: ${fs_micro}; }
#chatQuickPrompt:hover { background: rgba(255, 255, 255, 0.08); border-color: ${border_accent}; color: ${accent}; }
#inputCard { background: rgba(0, 0, 0, 0.28); border: 1px solid rgba(255, 255, 255, 0.08); border-radius: ${r_lg}; }
#chatInput { background: transparent; color: ${text}; border: 0; border-radius: ${r_sm}; padding: ${s_inline}; font-size: ${fs_small}; }
#chatInput:focus { background: rgba(255, 255, 255, 0.03); }
#chatInput QScrollBar:vertical, #chatInput QScrollBar:horizontal { width: 0px; height: 0px; }
#chatSendButton { background-color: ${accent}; color: ${ink}; border: 0; border-radius: ${r_circle}; min-width: 36px; max-width: 36px; min-height: 36px; max-height: 36px; padding: 0; }
#chatSendButton:hover { background-color: ${accent_hover}; }
#chatSendButton:disabled { background-color: ${border}; color: ${disabled}; }
#chatClearButton { background: transparent; color: ${muted}; border: 0; border-radius: ${r_sm}; padding: 2px ${s_inline}; font-size: ${fs_micro}; }
#chatClearButton:hover { background: ${danger_deep_bg}; color: ${danger}; }
#dialogInput { background: ${input}; color: ${text}; }

/* === Task page v2 styles — modern & polished === */
#taskSubtitle { color: ${muted}; font-size: ${fs_body}; }
/* Stat card variants — each card carries its own accent colour for visual interest. */
#taskStatCard { background: ${bg_card_alpha}; border: 1px solid ${border_soft}; border-radius: ${r_lg}; }
#taskStatCardWarn { background: ${bg_card_alpha}; border: 1px solid ${border_soft}; border-radius: ${r_lg}; border-top: 3px solid ${warn}; }
#taskStatCardInfo { background: ${bg_card_alpha}; border: 1px solid ${border_soft}; border-radius: ${r_lg}; border-top: 3px solid ${info}; }
#taskStatLabel { color: ${muted}; font-size: ${fs_caption}; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; }
#taskStatValue { color: ${text}; font-size: ${fs_stat}; font-weight: 700; }
#taskStatValue small { font-size: ${fs_body}; color: ${muted}; font-weight: 500; }
#taskStatSub { color: ${muted}; font-size: ${fs_caption}; margin-top: 2px; }
#taskStatBar { height: 8px; background: ${border}; border-radius: ${r_bar}; border: none; text-align: center; }
#taskStatBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 ${success}, stop:1 ${success_soft}); border-radius: ${r_bar}; }
/* Toolbar card — groups search+filters into one cohesive band. */
#taskToolbar { background: ${bg_card_alpha}; border: 1px solid ${border_soft}; border-radius: ${r_lg}; }
#taskToolbarSep { background: ${border}; }
#taskSearch { background: ${input}; color: ${text}; border: 1px solid ${border}; border-radius: ${r_md}; padding: 8px 14px; font-size: ${fs_body}; }
#taskSearch:focus { border: 2px solid ${accent}; padding: 7px 13px; }
#taskFilterSeg { background: ${surface}; border: 1px solid ${border}; border-radius: ${r_lg}; }
#taskFilterBtn { background: transparent; color: ${muted}; border: 0; padding: 6px 14px; font-size: ${fs_small}; border-radius: ${r_md}; }
#taskFilterBtn[active="true"] { background: ${accent}; color: ${ink}; font-weight: 600; }
#taskFilterBtn:hover { background: ${hover}; }
#taskSourceSelect, #taskSortSelect { background: ${input}; color: ${text}; border: 1px solid ${border}; border-radius: ${r_md}; padding: 6px 10px; min-height: 28px; font-size: ${fs_small}; }
#taskScrollArea { background: transparent; border: 0; }
/* Group headers — label + count + thin rule line. */
#taskGroupFrame { margin-top: 4px; }
#taskGroupLabel { color: ${text}; font-size: ${fs_subheading}; font-weight: 700; }
#taskGroupLabelLate { color: ${danger}; font-size: ${fs_subheading}; font-weight: 700; }
#taskCountChip { background: ${accent_deep_bg}; border: 0; border-radius: ${r_round}; padding: 2px 10px; font-size: ${fs_small}; color: ${accent}; font-weight: 600; }
#taskGroupLine { background: ${border_soft}; }
/* Task cards — elevated look with subtle border on hover. */
#taskCard { background: ${bg_card_alpha}; border: 1px solid transparent; border-radius: ${r_lg}; }
#taskCard:hover { background: ${row_hover}; border: 1px solid ${border_accent}; }
#taskCardLate { background: ${bg_card_alpha}; border: 1px solid transparent; border-radius: ${r_lg}; border-left: 4px solid ${danger}; }
#taskCardLate:hover { background: ${row_hover}; border-color: ${danger}; }
#taskCardWarning { background: ${bg_card_alpha}; border: 1px solid transparent; border-radius: ${r_lg}; border-left: 4px solid ${accent}; }
#taskCardWarning:hover { background: ${row_hover}; border-color: ${accent}; }
#taskCardDone { background: ${bg_card_alpha}; border: 1px solid transparent; border-radius: ${r_lg}; }
#taskCardDone:hover { background: ${row_hover}; }
/* Checkbox — squircle rounded square */
#taskCheck { background: ${input}; border: 2px solid ${border_strong}; border-radius: ${r_sm}; padding: 0; }
#taskCheck:hover { border-color: ${accent}; background: ${accent_deep_bg}; }
#taskCheckDone { background: ${success}; border: 2px solid ${success}; border-radius: ${r_sm}; padding: 0; }
#taskCheck QLabel, #taskCheckDone QLabel { color: ${ink}; font-size: ${fs_small}; font-weight: 700; }
/* Card content */
#taskCardTitle { color: ${text}; font-size: ${fs_subheading}; font-weight: 700; }
#taskCardTitleDone { color: ${muted}; font-size: ${fs_subheading}; font-weight: 600; text-decoration: line-through; }
#taskMeta { color: ${muted}; font-size: ${fs_small}; }
#taskCardDesc { color: ${muted}; font-size: ${fs_small}; margin-top: 2px; line-height: 1.3; }
/* Chip pills — rounded capsule shape with consistent padding. */
#taskCardChip { background: ${surface}; border: 1px solid ${border_soft}; border-radius: ${r_round}; padding: 2px 10px; font-size: ${fs_small}; color: ${muted}; }
#taskCardChipOlu { background: ${success_deep_bg}; border: 1px solid ${success_border}; border-radius: ${r_round}; padding: 2px 10px; font-size: ${fs_small}; color: ${success}; font-weight: 500; }
#taskCardChipHigh { background: ${accent_deep_bg}; border: 1px solid ${border_accent}; border-radius: ${r_round}; padding: 2px 10px; font-size: ${fs_small}; color: ${accent}; font-weight: 600; }
#taskCardChipMed { background: ${hover}; border: 1px solid ${border_soft}; border-radius: ${r_round}; padding: 2px 10px; font-size: ${fs_small}; color: ${accent}; }
#taskCardChipLate { background: ${danger_deep_bg}; border: 1px solid ${danger_border}; border-radius: ${r_round}; padding: 2px 10px; font-size: ${fs_small}; color: ${danger}; font-weight: 600; }
/* Action buttons — text-only, subtle until hover. */
#taskDelBtn { background: transparent; border: 0; border-radius: ${r_md}; padding: 6px 12px; font-size: ${fs_small}; color: ${muted}; }
#taskDelBtn:hover { background: ${danger_deep_bg}; color: ${danger}; }
#taskEmpty { color: ${muted}; font-size: ${fs_subheading}; padding: 48px 0; border: 1px dashed ${border}; border-radius: ${r_lg}; }

/* === Today page v2 styles === */
#todayCard { background: ${bg_card_alpha}; border: 0; border-radius: ${r_round}; }
#todayDate { color: ${text}; font-size: ${fs_subheading}; font-weight: 500; }
#todayLabel { color: ${muted}; font-size: ${fs_caption}; font-weight: 700; }
#todayBigValue { color: ${accent}; font-size: ${fs_hero}; font-weight: 700; }
#todayPill { background: ${emphasis_bg}; color: ${accent}; border-radius: ${r_md}; padding: 8px 14px; font-size: ${fs_body}; font-weight: 600; }
#todayInfo { color: ${muted}; font-size: ${fs_small}; }
#todayTimelineName { color: ${text}; font-size: ${fs_small}; font-weight: 600; }
#todayTimelineDur { color: ${muted}; font-size: ${fs_small}; }
#todaySeg { background: ${surface_deep}; border: 1px solid ${border}; border-radius: ${r_round}; }
#todaySegBtn { background: transparent; color: ${muted}; border: 1px solid transparent; padding: 6px 12px; font-size: ${fs_body}; border-radius: ${r_md}; }
#todaySegBtn:checked { background: ${bg_card}; color: ${accent}; font-weight: 700; border-color: ${border}; }
#todaySegBtn:hover { background: ${hover}; }
#todayDivider { background: ${border}; }
#todayToggle { background: ${border}; border: 1px solid ${border}; border-radius: ${r_lg}; }
#todayToggle[checked="true"] { background: ${accent}; border-color: ${accent}; }
#todayToggleThumb { background: ${bg}; border-radius: ${r_md}; }
#todayToggleThumb[checked="true"] { background: ${bg}; }
#todayToggleText { color: ${text}; font-size: ${fs_body}; }
#todayToggleTime { color: ${accent}; font-size: ${fs_body}; font-weight: 700; }
#todayRefreshText { color: ${accent}; font-size: ${fs_body}; font-weight: 600; }
/* The label lives inside the button, so :disabled has to reach through the button. */
QPushButton:disabled #todayRefreshText { color: ${disabled}; }
/* The rows read as separate cards now, so the hairline that used to divide them
   is gone and the hover fill carries the grouping instead. A Waktu senggang row is
   styled as an ordinary row: the accent belongs to whatever the clock has reached,
   and a permanently lit gap box reads as "now" even when it is 07:00. */
#todaySchedRow, #todayFreeSlot { background: transparent; border: 1px solid transparent; border-radius: ${r_md}; }
#todaySchedRow:hover, #todayFreeSlot:hover { background: ${hover_neutral}; border-color: ${border_soft}; }
#todaySchedRow[active="true"], #todayFreeSlot[active="true"] { background: ${accent_deep_bg}; border-color: ${border_accent}; }
#todayRowBar { background: transparent; border-radius: ${r_sm}; }
#todayRowBar[active="true"] { background: ${accent}; }
#todaySchedTime { color: ${muted}; font-size: ${fs_body}; min-width: 52px; }
#todaySchedTime[active="true"] { color: ${accent}; font-weight: 600; }
#todaySchedTitle { color: ${text}; font-size: ${fs_heading}; font-weight: 600; }
#todayChip { background: transparent; border: 1px solid ${border}; border-radius: ${r_sm}; }
#todayChipText { color: ${muted}; font-size: ${fs_micro}; font-weight: 700; }
#todayChipActive { background: ${accent_deep_bg}; border: 1px solid ${border_accent}; border-radius: ${r_sm}; }
#todaySugItem { background: ${bg}; border: 1px solid ${border}; border-radius: ${r_md}; }
#todaySugItem:hover { background: ${row_hover}; border-color: ${border_accent}; }
#todaySugTitle { color: ${text}; font-size: ${fs_subheading}; font-weight: 600; }
/* The skeleton borrows the suggestion row's box but not its hover: nothing in it
   is clickable yet. */
#todaySugSkeleton { background: ${bg}; border: 1px solid ${border}; border-radius: ${r_md}; }
#skeletonBar { background: ${border_soft}; border: 0; border-radius: ${r_sm}; }
#skeletonBar[lit="true"] { background: ${border}; }
#todayBarTrack { height: 6px; background: ${border}; border-radius: ${r_bar}; }
#todayBarFill { background: ${success}; border-radius: ${r_bar}; }
#todayTaskCheck { background: ${input}; border: 2px solid ${border}; border-radius: ${r_sm}; }
#todayTaskCheck:hover { border-color: ${accent}; background: ${hover}; }
#todayTaskCheckDone { background: ${success}; border: 2px solid ${success}; border-radius: ${r_sm}; }
#todayTaskCheck QLabel, #todayTaskCheckDone QLabel { color: ${ink}; font-size: ${fs_small}; font-weight: 700; }
#todayTaskTitle { color: ${text}; font-size: ${fs_subheading}; font-weight: 600; }
#todayTaskTitleDone { color: ${muted}; font-size: ${fs_subheading}; font-weight: 500; text-decoration: line-through; }
#todayTaskDue { background: ${danger_deep_bg}; color: ${danger}; border-radius: ${r_sm}; padding: 3px 8px; font-size: ${fs_small}; font-weight: 700; }
#todayLink { background: transparent; color: ${muted}; border: 0; border-radius: ${r_md}; padding: 8px; font-size: ${fs_small}; font-weight: 700; text-align: center; }
#todayLink:hover { background: ${hover_neutral}; color: ${text}; }
#todoCount { color: ${muted}; font-size: ${fs_caption}; font-weight: 700; background: transparent; }
#todoAddBtn { background: ${input}; border: 1px solid ${border}; border-radius: ${r_sm}; }
#todoAddBtn:hover { border-color: ${accent}; }
#todoAddBtn:disabled { border-color: ${border_soft}; }
#sugAddBtn { background: ${input}; border: 1px solid ${border}; border-radius: ${r_sm}; }
#sugAddBtn:hover { border-color: ${accent}; }
#sugAddBtn:disabled { background: ${surface}; border-color: ${border_soft}; }
#todoInlineRow { background: transparent; border: 0; }
#todoInput { background: ${input}; border: 1px solid ${border_accent}; border-radius: ${r_sm}; color: ${text}; font-size: ${fs_body}; padding: 6px 8px; }
#todoInputCancel { background: transparent; color: ${muted}; border: 0; font-size: ${fs_body}; font-weight: 700; }
#todoInputCancel:hover { color: ${danger}; }
#todoRemove { background: transparent; color: ${muted}; border: 0; border-radius: ${r_sm}; font-size: ${fs_small}; font-weight: 700; }
#todoRemove:hover { color: ${danger}; background: ${danger_deep_bg}; }

/* === Alat PDF page === */
/* One card per column and nothing framed inside it: what sits in a card is a
   borderless tray, so the rail reads as one surface instead of three boxes. */
#pdfCard { background: ${bg_card_alpha}; border: 1px solid ${border_soft}; border-radius: ${r_round}; }
#pdfQueueCard { background: transparent; border: 0; }
#pdfHeading { color: ${muted}; font-size: ${fs_caption}; font-weight: 700; letter-spacing: 1px; background: transparent; }
/* The drop band is a row that invites a drop, not a stage to drop onto: a 2px
   dashed frame would out-shout the queue it belongs to. */
#pdfDropzone { background: ${surface_deep}; border: 1px dashed ${border_strong}; border-radius: ${r_lg}; }
#pdfDropzone:hover { border-color: ${accent}; background: ${panel_soft}; }
#pdfDropBadge { background: ${bg_card}; border: 1px solid ${border}; border-radius: ${r_md}; }
#pdfDropTitle { color: ${text}; font-size: ${fs_subheading}; font-weight: 700; background: transparent; }
#pdfDropHint { color: ${muted}; font-size: ${fs_small}; background: transparent; }
#pdfNotice {
    color: ${danger}; font-size: ${fs_caption}; background: ${danger_deep_bg};
    border-left: 2px solid ${danger}; border-radius: ${r_sm}; padding: ${s_inline};
}
/* Rows are the cards here, so the list itself has to disappear into the page. */
#pdfQueue { background: transparent; border: 0; padding: 0; margin: 0; }
#pdfQueue::item, #pdfQueue::item:selected, #pdfQueue::item:active {
    background: transparent; border: 0; color: ${text}; outline: none;
}
#pdfFileRow { background: ${bg_card_alpha}; border: 1px solid ${border_soft}; border-radius: ${r_md}; }
#pdfFileRow:hover { background: ${panel_soft}; border-color: ${border_strong}; }
#pdfTypeTile { background: ${bg_inset}; border: 1px solid ${border_soft}; border-radius: ${r_sm}; }
#pdfTypePdf { color: ${danger}; font-size: ${fs_micro}; font-weight: 700; background: transparent; }
#pdfTypeOffice { color: ${accent}; font-size: ${fs_micro}; font-weight: 700; background: transparent; }
#pdfTypeImage { color: ${success}; font-size: ${fs_micro}; font-weight: 700; background: transparent; }
#pdfFileName { color: ${text}; font-size: ${fs_body}; font-weight: 600; background: transparent; }
#pdfFileMeta { color: ${muted}; font-size: ${fs_caption}; background: transparent; }
/* The conversion promise is a chip on the row, not a sentence after the size. */
#pdfFileTodo {
    color: ${accent}; font-size: ${fs_micro}; font-weight: 700; background: ${accent_deep_bg};
    border: 1px solid ${border_accent}; border-radius: ${r_sm}; padding: 1px ${s_inline};
}
#pdfFileRemove { background: transparent; border: 0; border-radius: ${r_sm}; color: ${muted}; font-size: ${fs_small}; }
#pdfFileRemove:hover { background: ${danger_deep_bg}; color: ${danger}; }
/* A second dashed band under the first one reads as a second drop target, so
   the empty queue is only a quiet line: the band above already is the target. */
#pdfQueueEmpty { color: ${muted}; font-size: ${fs_body}; padding: ${s_gap} 0; background: transparent; }
#pdfModeBox, #pdfModeRow { background: transparent; border: 0; }
#pdfModeRing { background: transparent; border: 2px solid ${muted}; border-radius: ${r_lg}; }
#pdfModeRing:hover, #pdfModeRing[checked="true"] { border-color: ${accent}; }
#pdfModeDot { background: transparent; border: 0; border-radius: ${r_sm}; }
#pdfModeDot[checked="true"] { background: ${accent}; }
#pdfModeTitle { color: ${text}; font-size: ${fs_body}; font-weight: 700; background: transparent; }
/* The description lives in the row's tooltip now, so the ring alone has to say
   which mode is on: the chosen title steps forward, the other steps back. */
#pdfModeRow[checked="false"] #pdfModeTitle { color: ${muted}; }
#pdfModeDesc { color: ${muted}; font-size: ${fs_small}; background: transparent; }
/* A pseudo-state only reads the widget it is written on, so the grey is set on
   the labels themselves: disabling the box reaches them one by one. */
#pdfModeTitle:disabled, #pdfModeDesc:disabled { color: ${disabled}; }
#pdfModeRing:disabled { border-color: ${disabled}; }
#pdfTargetBox { background: ${bg_inset}; border: 0; border-radius: ${r_lg}; }
#pdfTargetLabel { color: ${text}; font-size: ${fs_body}; font-weight: 700; background: transparent; }
#pdfTargetValue {
    background: ${accent_deep_bg}; color: ${accent}; border: 1px solid ${border_accent};
    border-radius: ${r_sm}; padding: 3px ${s_inline}; font-size: ${fs_small}; font-weight: 700;
}
#pdfTargetEnds { color: ${muted}; font-size: ${fs_micro}; font-weight: 700; letter-spacing: 1px; background: transparent; }
#pdfRunText { color: ${ink}; font-size: ${fs_body}; font-weight: 700; background: transparent; }
QPushButton:disabled #pdfRunText { color: ${disabled}; }

/* === Catatan Kilat page === */
/* One sheet per column, and the only lines on it are the two hairlines that
   divide the editor into title, page and actions. */
#scratchEditor { background: ${bg_card_alpha}; border: 1px solid ${border_soft}; border-radius: ${r_round}; }
#scratchTitle { background: transparent; border: 0; color: ${text}; font-size: ${fs_heading}; font-weight: 700; padding: 0; }
#scratchBody { background: transparent; border: 0; color: ${text}; font-size: ${fs_subheading}; }
/* The toolbar is a strip above the page rather than a pill floating over the
   actions, so it shares the text's left edge instead of inventing its own. */
#scratchFormatBar { background: ${surface}; border: 0; border-bottom: 1px solid ${border_soft}; }
#scratchFormatBar QPushButton { background: transparent; border: 0; color: ${muted}; font-size: ${fs_body}; font-weight: 700; padding: ${s_inline} ${s_inner}; border-radius: ${r_sm}; }
#scratchFormatBar QPushButton:hover { color: ${text}; background: ${hover}; }
#scratchFormatBar QPushButton:checked { color: ${accent}; background: ${hover}; }
#scratchFormatRule { background: ${border_strong}; border: 0; }
#scratchActionBar {
    background: ${surface}; border: 0; border-top: 1px solid ${border_soft};
    border-bottom-left-radius: ${r_round}; border-bottom-right-radius: ${r_round};
}
#scratchClear { background: transparent; border: 0; color: ${muted}; font-size: ${fs_small}; font-weight: 700; padding: ${s_inline} ${s_inner}; border-radius: ${r_sm}; }
#scratchClear:hover { color: ${text}; background: ${hover}; }
#scratchSave { background: ${accent}; border: 0; border-radius: ${r_md}; color: ${ink}; font-size: ${fs_body}; font-weight: 700; padding: 0 ${s_block}; }
#scratchSave:hover { background: ${accent_hover}; }
#scratchHeading { color: ${muted}; font-size: ${fs_caption}; font-weight: 700; letter-spacing: 1px; background: transparent; }
#scratchDrawer, #scratchDrawerContent { background: transparent; border: 0; padding: 0; margin: 0; }
#scratchDrawerEmpty { color: ${muted}; font-size: ${fs_body}; padding: ${s_gap} 0; background: transparent; }
/* The side indicator is the card's own left border so it follows the rounded
   corner; a child strip would poke out of the radius as a square tab. */
#scratchNote { background: ${bg_card_alpha}; border: 1px solid ${border_soft}; border-left: 3px solid transparent; border-radius: ${r_lg}; }
#scratchNote[hovered="true"] { border: 1px solid ${border_accent}; border-left: 3px solid ${accent}; background: ${panel_soft}; }
#scratchNoteTitle { color: ${text}; font-size: ${fs_body}; font-weight: 700; background: transparent; }
#scratchNoteTitle[empty="true"] { color: ${muted}; font-style: italic; }
#scratchNotePreview { color: ${muted}; font-size: ${fs_caption}; background: transparent; }
#scratchNoteRule { background: ${border_soft}; border: 0; }
#scratchNoteTime { color: ${disabled}; font-size: ${fs_micro}; background: transparent; }
#scratchNoteActions { background: transparent; border: 0; }
#scratchPromote { background: transparent; border: 0; padding: 0; color: ${accent}; font-size: ${fs_micro}; font-weight: 700; }
#scratchDelete { background: transparent; border: 0; padding: 0; color: ${danger}; font-size: ${fs_micro}; font-weight: 700; }

/* === Travel settings redesigned === */
#travelSectionLabel { color: ${muted}; font-size: ${fs_caption}; font-weight: 600; letter-spacing: 0.08em; }
#travelModeCard { background: ${surface_deep}; border: 1px solid ${border}; border-radius: ${r_lg}; }
#travelModeCard:hover { border-color: ${accent}; background: ${hover}; }
#travelModeCardSelected { background: ${hover}; border: 1px solid ${accent}; border-radius: ${r_lg}; }
#travelModeLabel { color: ${text}; font-size: ${fs_subheading}; font-weight: 600; }
#travelModeExample { color: ${muted}; font-size: ${fs_body}; }
#travelSliderLabel { color: ${text}; font-size: ${fs_subheading}; font-weight: 600; }
#travelSliderDesc { color: ${muted}; font-size: ${fs_body}; }
#travelSliderValue { color: ${accent}; font-size: ${fs_heading}; font-weight: 700; }
#travelSliderRange { color: ${muted}; font-size: ${fs_small}; }
#travelSliderBtn { background: ${surface_deep}; color: ${accent}; border: 1px solid ${border}; border-radius: ${r_md}; font-size: ${fs_heading}; font-weight: 600; }
#travelSliderBtn:hover { background: ${hover}; border-color: ${accent}; }
QSlider#travelSlider::groove:horizontal { height: 6px; background: ${border}; border-radius: ${r_bar}; margin: 8px 0; }
QSlider#travelSlider::handle:horizontal { width: 22px; height: 22px; margin: -9px 0; background: ${accent}; border-radius: ${r_md}; }
QSlider#travelSlider::handle:horizontal:hover { background: ${accent_hover}; }
QSlider#travelSlider::sub-page:horizontal { background: ${accent}; border-radius: ${r_bar}; }

/* === Weekly schedule page styles === */
/* Two levels of surface: the page, and a bordered card per day (or per calendar
   column). Inside a card the only box is a soft inset tray for detail items, so
   nothing stacks a card inside a card. */
#weeklySegGroup { background: ${surface_deep}; border: 1px solid ${border}; border-radius: ${r_lg}; padding: 2px; }
#weeklySeg { background: transparent; color: ${muted}; border: 1px solid transparent; padding: 4px 14px; font-size: ${fs_body}; font-weight: 500; border-radius: ${r_md}; }
#weeklySeg:checked { background: ${bg_card}; color: ${text}; font-weight: 700; border-color: ${border}; }
#weeklySeg:hover:!checked { background: ${hover}; color: ${text}; }
#weeklyInfoBar { background: transparent; border: 0; padding: 0; }
#weeklyInfo { color: ${muted}; font-size: ${fs_small}; }
#weeklyLink { background: transparent; border: 0; color: ${accent}; font-size: ${fs_small}; text-decoration: underline; padding: 0; font-weight: 600; }
#weeklyLink:hover { color: ${text}; }
#weeklyStatCard { background: ${bg_card_alpha}; border: 0; border-radius: ${r_lg}; }
#weeklyStatLabel { color: ${info}; font-size: ${fs_micro}; font-weight: 700; letter-spacing: 0.08em; }
#weeklyStatValue { color: ${text}; font-size: ${fs_stat}; font-weight: 700; line-height: 1.1; }
#weeklyStatSub { color: ${muted}; font-size: ${fs_small}; }
#weeklySummaryWrap { background: transparent; border: 0; }
#weeklyCardHeading { color: ${muted}; font-size: ${fs_caption}; font-weight: 600; letter-spacing: 0.08em; }
#weeklyTableHeader { border-bottom: 1px solid ${border_soft}; padding-bottom: ${s_inline}px; }
#weeklyColHeader { color: ${info}; font-size: ${fs_caption}; font-weight: 700; letter-spacing: 0.05em; }
#weeklyScroll { background: transparent; border: 0; }
/* The GPU background repaints beneath the viewport every frame, so a transparent
   coat erases collapsed rows without hiding the gradient. */
#weeklyScroll > QWidget#qt_scrollarea_viewport { background: transparent; }
/* The calendar's columns are the cards, so its scroll runs straight on the page. */
#weeklyCalScroll { background: transparent; border: 0; }
#weeklyCalScroll > QWidget#qt_scrollarea_viewport { background: transparent; }
#weeklyTableRow { background: ${bg_card_alpha}; border: 1px solid ${border_soft}; border-radius: ${r_md}; }
#weeklyTableRow:hover { background: ${row_hover}; border: 1px solid ${border_accent}; }
#weeklyTableRowExpanded { background: ${bg_card_alpha}; border: 1px solid ${border_accent}; border-radius: ${r_md}; }
#weeklyRowInner { background: transparent; border: 0; }
#weeklyDayName { color: ${text}; font-size: ${fs_subheading}; font-weight: 700; }
#weeklyCalDayNameToday { color: ${accent}; font-size: ${fs_subheading}; font-weight: 700; }
#weeklyDayDate { color: ${info}; font-size: ${fs_small}; }
#weeklyTodayChip { background: ${emphasis_bg}; color: ${accent}; border: 0; border-radius: ${r_sm}; padding: 1px 6px; font-size: ${fs_micro}; font-weight: 700; }
#weeklyEvent { color: ${text}; font-size: ${fs_body}; font-weight: 600; }
#weeklyEventEmpty { color: ${info}; font-size: ${fs_body}; font-style: italic; }
#weeklyLoc { color: ${info}; font-size: ${fs_caption}; }
#weeklyCountChip { background: ${row_hover}; color: ${accent}; border: 0; border-radius: ${r_sm}; padding: 1px 8px; font-size: ${fs_micro}; font-weight: 600; }
#weeklyTime { color: ${muted}; font-size: ${fs_body}; font-family: monospace; font-weight: 500; }
#weeklyTimeBold { color: ${text}; font-size: ${fs_body}; font-family: monospace; font-weight: 700; }
#weeklyTravel { color: ${muted}; font-size: ${fs_small}; }
#weeklyStatusSafe { background: ${success_status_bg}; color: ${success_bright}; border: 0; border-radius: ${r_md}; padding: 2px 12px; font-size: ${fs_caption}; font-weight: 600; }
#weeklyStatusWarning { background: ${warn_deep_bg}; color: ${warn}; border: 0; border-radius: ${r_md}; padding: 2px 12px; font-size: ${fs_caption}; font-weight: 600; }
#weeklyStatusDanger { background: ${danger_status_bg}; color: ${danger_bright}; border: 0; border-radius: ${r_md}; padding: 2px 12px; font-size: ${fs_caption}; font-weight: 600; }
#weeklyStatusMuted { background: ${info_deep_bg}; color: ${info_bright}; border: 0; border-radius: ${r_md}; padding: 2px 12px; font-size: ${fs_caption}; font-weight: 600; }
#weeklyArrow { color: ${accent}; font-size: 16px; font-weight: 700; }
#weeklyDetailRow { background: transparent; border: 0; border-top: 1px solid ${border_soft}; }
#weeklyDetailTitle { color: ${text}; font-size: ${fs_body}; font-weight: 700; }
#weeklyDetailAdd { background: ${row_hover}; color: ${accent}; border: 0; border-radius: ${r_sm}; padding: 4px 10px; font-size: ${fs_caption}; font-weight: 600; }
#weeklyDetailAdd:hover { background: ${row_active}; }
#weeklyDetailEvent { background: ${bg_inset}; border: 0; border-left: 2px solid ${accent}; border-radius: 0 ${r_sm} ${r_sm} 0; }
#weeklyDetailTime { color: ${accent}; font-size: ${fs_body}; font-weight: 700; font-family: monospace; }
#weeklyDetailName { color: ${text}; font-size: ${fs_body}; font-weight: 600; }
#weeklyDetailLoc { color: ${info}; font-size: ${fs_caption}; }
#weeklyDetailKind { background: ${row_hover}; color: ${muted}; border: 0; border-radius: ${r_sm}; padding: 2px 8px; font-size: ${fs_caption}; }
#weeklyDetailEdit { background: transparent; color: ${accent}; border: 0; border-radius: ${r_sm}; padding: 4px 8px; font-size: ${fs_caption}; }
#weeklyDetailEdit:hover { background: ${row_hover}; }
#weeklyDetailDel { background: transparent; color: ${danger_bright}; border: 0; border-radius: ${r_sm}; padding: 4px 8px; font-size: ${fs_caption}; }
#weeklyDetailDel:hover { background: ${danger_deep_bg}; }
#weeklyBackplanTitle { color: ${muted}; font-size: ${fs_small}; font-weight: 600; }
#weeklyBackplanBar { min-height: 26px; border-radius: ${r_sm}; }
#weeklyBackplanLabel { color: ${text}; font-size: ${fs_caption}; font-weight: 600; }
#weeklyChain { color: ${text}; font-size: ${fs_small}; }
#weeklyLegendRow { background: transparent; border: 0; }
#weeklyLegendDot { border: 0; border-radius: ${r_sm}; min-width: 12px; max-width: 12px; min-height: 12px; max-height: 12px; }
#weeklyLegendAcara { background: ${accent}; }
#weeklyLegendSlot { background: ${border_strong}; }
#weeklyLegendToday { background: ${emphasis_bg}; border: 1px solid ${accent}; }
#weeklyLegendText { color: ${muted}; font-size: ${fs_small}; }
#weeklyCalDayCard { background: ${bg_card_alpha}; border: 1px solid ${border_soft}; border-radius: ${r_lg}; }
#weeklyCalDayCardToday { background: ${bg_card_alpha}; border: 1px solid ${border_accent}; border-radius: ${r_lg}; }
#weeklyCalDayName { color: ${muted}; font-size: ${fs_small}; font-weight: 700; letter-spacing: 0.08em; }
#weeklyCalDayNameToday { color: ${accent}; font-size: ${fs_small}; font-weight: 700; letter-spacing: 0.08em; }
#weeklyCalDayDate { color: ${text}; font-size: ${fs_heading}; font-weight: 700; }
#weeklyCalRoutine { background: ${bg_inset}; border: 0; border-radius: ${r_md}; }
#weeklyCalWake { color: ${info_bright}; font-size: ${fs_caption}; }
#weeklyCalLeave { color: ${accent}; font-size: ${fs_caption}; }
#weeklyCalEvent { background: ${row_hover}; border: 0; border-left: 3px solid ${accent}; border-radius: ${r_md}; }
#weeklyCalEvent:hover { background: ${accent_deep_bg}; }
#weeklyCalEventTime { color: ${accent}; font-size: ${fs_caption}; font-weight: 700; letter-spacing: 0.02em; }
#weeklyCalEventTitle { color: ${text}; font-size: ${fs_body}; font-weight: 600; }
#weeklyCalEventLoc { color: ${muted}; font-size: ${fs_caption}; }
#weeklyCalGap { color: ${muted}; font-size: ${fs_micro}; padding: 2px 0; }
#weeklyCalEmpty { color: ${disabled}; font-size: ${fs_small}; }
#weeklyCalAdd { background: transparent; color: ${muted}; border: 1px dashed ${border}; border-radius: ${r_md}; padding: ${s_inline}px; font-size: ${fs_caption}; font-weight: 600; }
#weeklyCalAdd:hover { background: ${row_hover}; color: ${accent}; border-color: ${border_accent}; }
"""
)
