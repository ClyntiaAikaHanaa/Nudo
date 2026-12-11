"""Main SmartPlaner desktop window."""

from collections.abc import Callable

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import re
import sys
import uuid

from PyQt6.QtCore import (
    QDateTime,
    QEasingCurve,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRectF,
    QThread,
    QTimer,
    QUrl,
    Qt,
    QSize,
    pyqtSignal,
    QEvent,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QDesktopServices,
    QFontMetrics,
    QIcon,
    QPalette,
    QClipboard,
    QPixmap,
    QPainter,
    QPainterPath,
    QLinearGradient,
    QRadialGradient,
    QImage,
    QSurfaceFormat,
)
from PyQt6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QBoxLayout,
    QButtonGroup,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFrame,
    QFormLayout,
    QGraphicsBlurEffect,
    QGraphicsScene,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QStyleFactory,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabBar,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QCheckBox,
)

from app.ai.context import AppContextBuilder, context_prompt
from app.ai.gemini import GeminiProvider, GeminiProviderError
from app.ai.recommendations import (
    ActivityRecommendation,
    RECOMMENDATION_JSON_SCHEMA,
    RECOMMENDATION_SYSTEM_PROMPT,
    fallback_recommendations,
    legacy_recommendation_context_key,
    parse_recommendations,
    recommendation_context_key,
    recommendation_prompt,
)
from app.ai.ollama import (
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OLLAMA_URL,
    OllamaProvider,
    OllamaProviderError,
)
from app.ai.ollama_service import (
    DEFAULT_IDLE_MINUTES,
    FOREIGN_SERVER_MESSAGE,
    OllamaServer,
    ServerStartupError,
)
from app.pdf_tools import service
from app.ui import message_dialog, theme
from app.ui.gradient_ascii_bg import GradientAsciiBackground
from app.ui.page_reveal import PageRevealStack
from app.ui.pdf_tools_page import PdfToolsPanel
from app.ui.scratchpad_page import ScratchpadPanel
from app.ui.smooth_scroll import SmoothScrollArea
from app.ui.todo_card import MAX_ITEMS, TodoCard
from app.config import (
    ARRIVAL_BUFFER_KEY,
    BACKGROUND_EFFECT_KEY,
    env_flag,
    env_float,
    env_minutes,
    FEED_ENV_KEY,
    GEMINI_KEY,
    HERE_KEY,
    LAST_TRAVEL_REFRESH_KEY,
    LOCAL_LLM_KEY,
    mask_secret,
    mask_url,
    normalize_secret,
    OLLAMA_IDLE_KEY,
    OLLAMA_MODEL_KEY,
    OLLAMA_URL_KEY,
    PDF_MODE_KEY,
    PDF_TARGET_KEY,
    PREP_MINUTES_KEY,
    SYNC_INTERVAL_KEY,
    SYNC_WINDOW_KEY,
    THEME_KEY,
    THEME_MODE_KEY,
    TRAVEL_BUFFER_KEY,
    TRAVEL_MODE_KEY,
    update_env_value,
    validate_ical_url,
)
from app.models.location import (
    Location,
    LocationType,
    MAX_CUSTOM_LOCATIONS,
    LOCATION_TYPE_LABELS,
)
from app.models.task import Task, normalize_source_status
from app.repositories.location_repository import LocationRepository
from app.repositories.scratchpad_repository import ScratchpadRepository
from app.repositories.todo_repository import TodoRepository
from app.services.task_service import TaskService
from app.sync.models import SyncResult
from app.sync.service import SyncService
from app.travel.planner import DayPlan, PlannerConfig, PlannerService
from app.travel.provider import (
    AuthError,
    GeocodeResult,
    HereProvider,
    MockProvider,
    ProviderError,
    MODE_LABELS,
)
from zoneinfo import ZoneInfo


@dataclass(frozen=True, slots=True)
class ScheduleEntry:
    """Schedule entry with course, times, location, and optional ID."""

    day: str
    title: str
    start: int
    end: int
    location: str
    kind: str = "Kuliah"
    id: str = ""


class ClickableRowFrame(QFrame):
    """A clickable row frame for weekly schedule items."""

    def __init__(self, on_click, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_click = on_click
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._on_click()
        super().mousePressEvent(event)


class ElidedLabel(QLabel):
    """A single-line label that trades the tail of its text for an ellipsis.

    A schedule column is only a few hundred pixels wide, and one full campus
    address would otherwise decide the height of every event block around it.
    The whole string stays in the tooltip, so nothing is lost -- only deferred.
    """

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._full_text = text
        self.setWordWrap(False)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        elided = QFontMetrics(self.font()).elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, self.width()
        )
        self.setText(elided)
        self.setToolTip(self._full_text)


class ClampedLabel(QLabel):
    """A wrapped label that shows at most ``max_lines`` lines and pays the rest in an ellipsis.

    QSS has no line-clamp, and a label that simply stops at a fixed height cuts the
    sentence off mid-word. This one measures its own text once its width settles and
    keeps the last whole word that still fits; the full reason stays in the tooltip,
    the way ElidedLabel defers a long address.
    """

    def __init__(self, text: str, max_lines: int = 3, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._full_text = text
        self._max_lines = max_lines
        self._measured_width = -1
        self._clamping = False
        self.setWordWrap(True)
        self.setToolTip(text)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        width = self.width()
        # Rewriting the text asks the layout for a new height, which can bounce a
        # resize straight back at us, so one measuring pass per width.
        if self._clamping or width == self._measured_width:
            return
        self._measured_width = width
        text = self._clamped(width)
        if text == self.text():
            return
        self._clamping = True
        try:
            self.setText(text)
        finally:
            self._clamping = False

    def _clamped(self, width: int) -> str:
        metrics = QFontMetrics(self.font())
        budget = metrics.lineSpacing() * self._max_lines
        if width <= 0 or not self._full_text:
            return self._full_text
        if self._height_for(metrics, width, self._full_text) <= budget:
            return self._full_text
        words = self._full_text.split()
        low, high, best = 1, len(words), ""
        while low <= high:
            middle = (low + high) // 2
            candidate = " ".join(words[:middle]) + "…"
            if self._height_for(metrics, width, candidate) <= budget:
                best = candidate
                low = middle + 1
            else:
                high = middle - 1
        return best or "…"

    @staticmethod
    def _height_for(metrics: QFontMetrics, width: int, text: str) -> int:
        return metrics.boundingRect(
            0, 0, width, 10_000, Qt.TextFlag.TextWordWrap, text
        ).height()


class _TodayCardHolder(QWidget):
    """Scroll content whose height follows the rows at the card's real width.

    A plain QWidget reports its minimum height from the wrapping labels measured at
    their 1px minimum width -- one word per line -- so the scroll area stretches the
    holder far past the rows and the reader can scroll clean into empty space. Asking
    the layout for its height at the holder's actual width keeps the scroll range equal
    to the real overflow, and re-measuring on every layout change shrinks it again when
    rows are removed.
    """

    def minimumSizeHint(self) -> QSize:
        layout = self.layout()
        if layout is None:
            return super().minimumSizeHint()
        return QSize(layout.minimumSize().width(), self._content_height(self.width()))

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.LayoutRequest:
            self._fit_to_viewport()
        return super().event(event)

    def _content_height(self, width: int) -> int:
        layout = self.layout()
        if layout is None:
            return self.sizeHint().height()
        if layout.hasHeightForWidth():
            return layout.totalHeightForWidth(width)
        return layout.sizeHint().height()

    def _fit_to_viewport(self) -> None:
        viewport = self.parentWidget()
        if viewport is None or viewport.width() <= 0:
            return
        self.resize(viewport.width(), max(viewport.height(), self._content_height(viewport.width())))


STATUS_GLYPH = "circle.svg"
STATUS_DOT_SIZE = 10


class StatusBadge(QFrame):
    """A pill that names a service's state: a glyph for the state, words for the reason.

    The dot used to be a bullet character welded onto the text, which meant it
    could not be re-tinted when the theme moved and the two halves could not be
    coloured apart.  Splitting them lets the circle join the icon pipeline.
    """

    def __init__(self, text: str, active: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self._dot = QLabel()
        self._dot.setFixedSize(STATUS_DOT_SIZE, STATUS_DOT_SIZE)
        self._text = QLabel(text)
        self._text.setObjectName("statusBadgeText")
        row.addWidget(self._dot, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._text, 1, Qt.AlignmentFlag.AlignVCenter)
        self._active = active
        theme.remember(self, StatusBadge._repaint)
        self.set_active(active)

    @property
    def is_active(self) -> bool:
        return self._active

    def set_active(self, active: bool) -> None:
        self._active = active
        self.setObjectName("statusBadge" if active else "statusBadgeInactive")
        self._repaint(self)
        self.style().unpolish(self)
        self.style().polish(self)

    def text(self) -> str:
        return self._text.text()

    def setText(self, text: str) -> None:
        self._text.setText(text)

    @staticmethod
    def _repaint(badge: "StatusBadge") -> None:
        path = str(Path(__file__).resolve().parents[2] / "assets" / STATUS_GLYPH)
        colour = "${success}" if badge.is_active else "${muted}"
        badge._dot.setPixmap(
            theme.svg_pixmap(path, colour, STATUS_DOT_SIZE)
        )


class PlanPill(QFrame):
    """The plan's one-line verdict: a pulsing-position dot and the sentence beside it.

    Written as a widget rather than a QLabel so the dot is a themed glyph; the page
    still reads and writes it through ``text()``/``setText()`` like the label it
    replaced.
    """

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("todayPill")
        # The badge is a verdict, not a band: it stops where its sentence stops.
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self._dot = _svg_glyph(STATUS_GLYPH, "${accent}", STATUS_DOT_SIZE)
        self._text = QLabel(text)
        row.addWidget(self._dot, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._text, 1, Qt.AlignmentFlag.AlignVCenter)

    def text(self) -> str:
        return self._text.text()

    def setText(self, text: str) -> None:
        self._text.setText(text)


SCHEDULE = (
    ScheduleEntry("Senin", "Basis Data", 480, 580, "Gedung B, R. 204"),
    ScheduleEntry("Senin", "Pemrograman Lanjut", 600, 700, "Lab Komputer 2"),
    ScheduleEntry("Senin", "Jaringan Komputer", 810, 910, "Gedung A, R. 101"),
    ScheduleEntry("Selasa", "Algoritma", 600, 700, "Gedung C, R. 302"),
    ScheduleEntry("Rabu", "Basis Data", 480, 580, "Gedung B, R. 204"),
    ScheduleEntry("Kamis", "Jaringan Komputer", 810, 910, "Gedung A, R. 101"),
    ScheduleEntry("Jumat", "Pemrograman Lanjut", 450, 550, "Lab Komputer 2"),
)

TRAVEL_MINUTES = {"Motor": 45, "Mobil": 40, "Transportasi umum": 70, "Jalan kaki": 150}
# The summary table's columns share each row by ratio instead of fixed pixels:
# a fixed grid leaves a desert between the event title and the time columns on a
# wide window, while ratios keep every header above its own data at any width.
# Each entry is (header label, stretch, minimum width); the chevron column that
# follows is fixed at 36px on both the header and the rows.
WEEKLY_COLUMNS = (
    ("HARI & TANGGAL", 4, 120),
    ("ACARA PERTAMA", 8, 160),
    ("MULAI", 2, 60),
    ("BANGUN", 2, 60),
    ("BERANGKAT", 2, 70),
    ("PERJALANAN", 4, 100),
    ("STATUS", 3, 90),
)
# One header geometry for all five pages.  The corner buttons are the same 38px
# square everywhere, so the only things that can make them look misplaced from
# page to page are the gap between them and the height of the row they sit in;
# both come from here rather than from whichever page is being written.
CORNER_SPACING = theme.SPACING["s_inline"]
PAGE_MARGINS = (
    theme.SPACING["s_gap"],
    theme.SPACING["s_block"],
    theme.SPACING["s_gap"],
    theme.SPACING["s_block"],
)
# The air inside a card: the widest rung, so a card reads as a container rather
# than a stack of rows that happens to have a border.
CARD_MARGINS = (theme.SPACING["s_gap"],) * 4
# A break shorter than this is the time it takes to walk out of a class, not a slot
# worth a row of its own on the Hari ini card.
FREE_SLOT_MINUTES = 30
# Used when today has no gap at all, so the suggestion card still plans against
# a break instead of a zero-length window.
DEFAULT_SUGGESTION_SLOT_MINUTES = 110
# A local model answers in seconds, not milliseconds, so the wait gets a pulse.
SKELETON_PULSE_MS = 600
TRAVEL_KEY_BY_ALIAS = {
    "motor": "Motor",
    "mobil": "Mobil",
    "jalan kaki": "Jalan kaki",
    "kaki": "Jalan kaki",
    "transportasi umum": "Transportasi umum",
    "transit": "Transportasi umum",
    **{key.lower(): key for key in TRAVEL_MINUTES},
    **{key: key for key in TRAVEL_MINUTES},
}
PLANNER_MODE_BY_TRAVEL_KEY = {
    "Motor": "motor",
    "Mobil": "mobil",
    "Jalan kaki": "jalan kaki",
    "Transportasi umum": "transportasi umum",
}
REMINDER_LEAD_MINUTES = 15
# Local inference needs more headroom than a cloud call before the UI gives up.
LOCAL_CHAT_REQUEST_TIMEOUT_MS = 190_000
# Shown when a queued worker finds the user already switched back to Gemini.
LOCAL_MODE_STOPPED_MESSAGE = "Mode LLM lokal dimatikan sebelum permintaannya dikirim."
JAKARTA = ZoneInfo("Asia/Jakarta")
INDONESIAN_DAYS = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
DAYS = INDONESIAN_DAYS
INDONESIAN_MONTHS = (
    "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
)


def format_time(minutes: int) -> str:
    """Format minutes after midnight as HH:MM."""
    minutes %= 24 * 60
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def format_week_range(week_start: datetime, week_end: datetime) -> str:
    """Label a week span, naming the month only once when it does not change."""
    start_month = INDONESIAN_MONTHS[week_start.month - 1]
    end_month = INDONESIAN_MONTHS[week_end.month - 1]
    if (week_start.year, week_start.month) == (week_end.year, week_end.month):
        return f"Pekan {week_start.day} – {week_end.day} {end_month} {week_end.year}"
    if week_start.year == week_end.year:
        return f"Pekan {week_start.day} {start_month} – {week_end.day} {end_month} {week_end.year}"
    return (
        f"Pekan {week_start.day} {start_month} {week_start.year} "
        f"– {week_end.day} {end_month} {week_end.year}"
    )


def canonical_travel_key(mode: str | None) -> str:
    """Normalize UI, env, and API mode names to TRAVEL_MINUTES keys."""
    if not mode:
        return "Motor"
    return TRAVEL_KEY_BY_ALIAS.get(mode, TRAVEL_KEY_BY_ALIAS.get(mode.lower(), "Motor"))


def planner_mode_key(mode: str | None) -> str:
    """Normalize a mode name to the planner/HERE mode key."""
    return PLANNER_MODE_BY_TRAVEL_KEY.get(canonical_travel_key(mode), "motor")


def format_due(due_at: datetime | None, now: datetime | None = None) -> tuple[str, str]:
    """Return a readable WIB deadline and relative status."""
    if due_at is None:
        return "Deadline belum tersedia", ""
    local = due_at.astimezone(JAKARTA) if due_at.tzinfo else due_at.replace(tzinfo=JAKARTA)
    current = now or datetime.now(JAKARTA)
    date_text = (
        f"{INDONESIAN_DAYS[local.weekday()]}, {local.day} "
        f"{INDONESIAN_MONTHS[local.month - 1]} {local.year}, {local:%H:%M} WIB"
    )
    delta = local - current
    if delta.total_seconds() < 0:
        return date_text, "Terlambat"
    if delta <= timedelta(days=1):
        hours = max(1, int(delta.total_seconds() // 3600))
        return date_text, f"{hours} jam lagi"
    return date_text, f"{delta.days} hari lagi"


def _day_index(dt: datetime) -> int:
    """Return a day index that treats midnight deadlines as end-of-previous-day."""
    return int(dt.timestamp()) // 86400


def _group_key(task: Task, now: datetime) -> str:
    """Classify a task into a grouping bucket based on its due date."""
    if task.is_completed or task.due_at is None:
        return "done" if task.is_completed else "none"
    due = task.due_at.astimezone(JAKARTA) if task.due_at.tzinfo else task.due_at.replace(tzinfo=JAKARTA)
    ms = due.timestamp() - now.timestamp()
    if ms < 0:
        return "late"
    today_idx = _day_index(now)
    due_idx = _day_index(due - timedelta(minutes=1))  # midnight = end of previous day
    diff = due_idx - today_idx
    if diff == 0:
        return "today"
    if diff == 1:
        return "tmr"
    if diff <= 7:
        return "week"
    return "later"


def _auto_priority(task: Task, now: datetime) -> str:
    """Compute automatic priority based on due date proximity."""
    if task.priority_source != "auto":
        return ("Tinggi", "Sedang", "Rendah")[max(0, min(2, task.priority - 1))]
    if task.due_at is None:
        return "Rendah"
    due = task.due_at.astimezone(JAKARTA) if task.due_at.tzinfo else task.due_at.replace(tzinfo=JAKARTA)
    hours = (due - now).total_seconds() / 3600
    if hours <= 48:
        return "Tinggi"
    if hours <= 120:
        return "Sedang"
    return "Rendah"


def _duration_text(task: Task, now: datetime) -> str:
    """Return a human-readable remaining duration string."""
    if task.is_completed or task.due_at is None:
        return ""
    due = task.due_at.astimezone(JAKARTA) if task.due_at.tzinfo else task.due_at.replace(tzinfo=JAKARTA)
    ms = due.timestamp() - now.timestamp()
    if ms < 0:
        hours = abs(ms) / 3600
        return f"Terlambat {max(1, int(hours // 24))} hari" if hours >= 24 else f"Terlambat {max(1, int(hours))} jam"
    hours = ms / 3600
    return f"{max(1, int(hours // 24))} hari lagi" if hours >= 24 else f"{max(1, int(hours))} jam lagi"


def _format_due_short(dt: datetime) -> str:
    """Format a datetime as a short Indonesian date string."""
    local = dt.astimezone(JAKARTA) if dt.tzinfo else dt.replace(tzinfo=JAKARTA)
    return f"{INDONESIAN_DAYS[local.weekday()]}, {local.day} {INDONESIAN_MONTHS[local.month - 1]} {local:%H:%M} WIB"


def clean_task_description(value: str) -> str:
    """Make Moodle escaped line breaks readable in a compact task row."""
    normalized = re.sub(r"\\+n", " ", value, flags=re.IGNORECASE)
    normalized = re.sub(r"\\+r", " ", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r"\[[0-9]+\]\s*", " ", normalized)
    normalized = re.sub(r"[-=_]{3,}", " ", normalized)
    normalized = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1", normalized)
    normalized = re.sub(r"https?://\S+", " ", normalized)
    normalized = normalized.replace("\\", " ")
    return re.sub(r"\s+", " ", normalized).strip()


def _svg_button(icon_name: str, color: str, size: int = 20, primary: bool = False) -> QPushButton:
    """Create a fixed-size icon button whose glyph is an SVG asset tinted by the theme."""
    btn = QPushButton()
    btn.setObjectName("pageActionBtnPrimary" if primary else "pageActionBtn")
    btn.setFixedSize(38, 38)
    layout = QHBoxLayout(btn)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addStretch(1)
    icon_label = QLabel()
    icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    path = Path(__file__).resolve().parents[2] / "assets" / icon_name
    theme.paint_svg_glyph(icon_label, str(path), color, size)
    layout.addWidget(icon_label)
    layout.addStretch(1)
    return btn


def _svg_glyph(icon_name: str, color: str, size: int = 16) -> QLabel:
    """A bare themed SVG glyph, sized for the inline slots in card headers."""
    label = QLabel()
    label.setFixedSize(size, size)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    path = Path(__file__).resolve().parents[2] / "assets" / icon_name
    theme.paint_svg_glyph(label, str(path), color, size)
    return label


def _svg_glyph_button(icon_name: str, color: str, size: int, object_name: str) -> QPushButton:
    """A themed SVG drawn through the button's own icon role, sized to the button."""
    button = QPushButton()
    button.setObjectName(object_name)
    button.setFixedSize(32, 32)
    path = str(Path(__file__).resolve().parents[2] / "assets" / icon_name)

    def repaint(target: QWidget) -> None:
        target.setIcon(theme.svg_icon(path, color, size))
        target.setIconSize(QSize(size, size))

    theme.remember(button, repaint)
    repaint(button)
    return button


def _svg_leading_icon(edit: QLineEdit, icon_name: str, color: str, size: int = 16) -> None:
    """Put a themed SVG asset inside a line edit, at its leading edge."""
    action = edit.addAction(QIcon(), QLineEdit.ActionPosition.LeadingPosition)

    def repaint(target: QWidget) -> None:
        path = Path(__file__).resolve().parents[2] / "assets" / icon_name
        action.setIcon(theme.svg_icon(str(path), color, size))

    theme.remember(edit, repaint)
    repaint(edit)


# The sidebar's five pages, each with the glyph that names it.
NAV_GLYPHS = ("nav-today.png", "calendar.svg", "nav-tasks.png", "new-sticky-note.svg", "multiple-file-2.svg", "nav-settings.png")
SIDEBAR_WIDTH = 230
SIDEBAR_RAIL_WIDTH = 72
SIDEBAR_RAIL_PROPERTY = "rail"
NAV_ICON_SIZE = 18
NAV_ICON_GAP = 8
# The Today page needs both its columns side by side (~1150px) plus the
# sidebar, so the window simply refuses to be dragged any narrower; stacking
# stays as the fallback for small screens and the chat dock's 320px.
WINDOW_MIN_WIDTH = 1480
CHAT_SLIDE_MS = 240
CHAT_REST_WIDTH = 320
CHAT_MAX_WIDTH = 560
# The Today columns un-stack only with room to spare, so a viewport riding
# the threshold cannot flip the page back and forth on every animated frame.
TODAY_STACK_MARGIN = 24
# Each detail card wraps its titles, so it can shrink to this floor; three of
# them plus gaps must fit the window floor for the row to stay side by side.
TODAY_COL_MIN_WIDTH = 340
# Breathing room either side of the Today cards, like the reference mock; it
# shrinks toward zero as the viewport approaches the three-column floor.
TODAY_SIDE_INSET_MAX = 140
# The card drop shadow (blur 26, offset 4) reaches past the card edge; the page
# content keeps this much clear space so the scroll viewport never cuts it off.
TODAY_SHADOW_ROOM = 30


class ChatProxyWidget(QWidget):
    """Lightweight snapshot proxy widget used during slide animations.

    Instead of painting the entire widget tree (scroll area, bubbles, text editors)
    on every frame of the slide transition, this proxy displays a cached pixmap
    snapshot, keeping animation at 60+ FPS without CPU text reflow bottlenecks.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._pixmap = QPixmap()
        self.hide()

    def set_pixmap(self, pixmap: QPixmap) -> None:
        self._pixmap = pixmap
        self.update()

    def paintEvent(self, event) -> None:
        if not self._pixmap.isNull():
            painter = QPainter(self)
            painter.drawPixmap(0, 0, self._pixmap)
            painter.end()


class ChatPanel(QFrame):
    """The chat body with a frosted-glass background.

    Qt has no backdrop blur, so the window hands this panel a blurred snapshot
    of the page behind it. The tint coat and edge are painted here because a
    QFrame that pre-draws in paintEvent loses its stylesheet background.
    """

    _TINT_DARK = QColor(24, 26, 23, 158)
    _EDGE_DARK = QColor(255, 255, 255, 20)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._backdrop = QPixmap()

    def set_backdrop(self, pixmap: QPixmap) -> None:
        self._backdrop = pixmap
        self.update()

    def paintEvent(self, event) -> None:
        tokens = theme.active()
        if QColor(tokens.bg).lightness() < 128:
            tint, edge = self._TINT_DARK, self._EDGE_DARK
        else:
            tint = QColor(tokens.surface)
            tint.setAlpha(170)
            edge = QColor(0, 0, 0, 20)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if not self._backdrop.isNull():
            painter.drawPixmap(self.rect(), self._backdrop)
        painter.fillRect(self.rect(), tint)
        painter.fillRect(QRect(0, 0, 1, self.height()), edge)
        painter.end()
        super().paintEvent(event)


class ChatResizeHandle(QFrame):
    """Thin drag handle on the left edge of the floating chat overlay.

    Dragging it left or right changes the overlay width without touching
    the main layout behind it.
    """

    _DRAG_WIDTH = 6  # px — the clickable strip on the left edge

    def __init__(
        self,
        overlay: QWidget,
        get_width: "Callable[[], int]",
        set_width: "Callable[[int], None]",
    ) -> None:
        super().__init__(overlay)
        self.setObjectName("chatResizeHandle")
        self.setFixedWidth(self._DRAG_WIDTH)
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self._get_width = get_width
        self._set_width = set_width
        self._drag_start_x: int | None = None
        self._drag_start_w: int = 0

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_x = int(event.globalPosition().x())
            self._drag_start_w = self._get_width()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_start_x is not None:
            delta = self._drag_start_x - int(event.globalPosition().x())
            self._set_width(self._drag_start_w + delta)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_start_x = None
        super().mouseReleaseEvent(event)


class ClickableSidebarHeader(QWidget):
    """Brand header that toggles the sidebar when clicked."""

    clicked = pyqtSignal()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


def _glyph_icon(icon_name: str, color: str, size: int, gap: int = 0) -> QIcon:
    """A themed asset glyph as a QIcon, for widgets that paint through their icon role.

    ``gap`` pads the canvas to the right of the glyph.  A push button puts a
    fixed four pixels between its icon and its label, and a sidebar row wants
    more air than that, so the air has to be drawn into the icon itself.
    """
    path = str(Path(__file__).resolve().parents[2] / "assets" / icon_name)
    if icon_name.endswith(".svg"):
        pixmap = theme.svg_pixmap(path, color, size)
    else:
        pixmap = theme.scale_to(theme.tint(QPixmap(path), color), size)
    if gap:
        canvas = QPixmap(pixmap.width() + gap, pixmap.height())
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.drawPixmap(0, 0, pixmap)
        painter.end()
        pixmap = canvas
    return QIcon(pixmap)


def _paint_nav_icons(sidebar: QWidget) -> None:
    """The checked page carries an accent glyph, the rest stay muted.

    The rail centres every glyph, so it wants none of the label gap at all.
    """
    gap = 0 if sidebar.property(SIDEBAR_RAIL_PROPERTY) else NAV_ICON_GAP
    for button in sidebar.findChildren(QPushButton, "navButton"):
        glyph = str(button.property("glyph") or "")
        if glyph:
            button.setIcon(
                _glyph_icon(
                    glyph,
                    "${nav_pill_text}" if button.isChecked() else "${muted}",
                    NAV_ICON_SIZE,
                    gap,
                )
            )
            button.setIconSize(QSize(NAV_ICON_SIZE + gap, NAV_ICON_SIZE))


def _paint_settings_icon(button: QPushButton) -> None:
    """The chip's gear: accent while Pengaturan is the open page, muted otherwise."""
    button.setIcon(
        _glyph_icon(NAV_GLYPHS[-1], "${accent}" if button.isChecked() else "${muted}", NAV_ICON_SIZE)
    )


def _header_row(title: str) -> QHBoxLayout:
    """The corner row of a page header: title left, controls right, one gap between them."""
    row = QHBoxLayout()
    row.setSpacing(CORNER_SPACING)
    heading = QLabel(title)
    heading.setObjectName("pageTitle")
    row.addWidget(heading, 0, Qt.AlignmentFlag.AlignVCenter)
    row.addStretch()
    return row


def _header_band(title: str) -> tuple[QVBoxLayout, QHBoxLayout]:
    """A page header: the corner row plus room for a subtitle line underneath it.

    The subtitle belongs to the band, not to the title's column.  A column makes
    the header row as tall as title plus subtitle, so a control centred inside it
    lands at a different height on every page; hanging the subtitle below the band
    keeps the row exactly as tall as the title, which is what pins the corner
    buttons to one identical spot on all five pages.
    """
    band = QVBoxLayout()
    band.setContentsMargins(0, 0, 0, 0)
    band.setSpacing(0)
    row = _header_row(title)
    band.addLayout(row)
    return band, row


def _add_corner(row: QHBoxLayout, widget: QWidget) -> None:
    """Park a corner control against the title line instead of the whole header band."""
    row.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)


def _chat_copy_icon(color: str, size: int = 14) -> QIcon:
    """The copy glyph, tinted to whatever the chat stylesheet asks for."""
    path = Path(__file__).resolve().parents[2] / "assets" / "copy.png"
    return theme.tinted_icon(QPixmap(str(path)), color, size)


class ThemeChoice(QPushButton):
    """One palette in the settings grid, drawn as a miniature of the app it would give you.

    Five chips say which colours are in a palette; a miniature says what the whole
    application would look like, which is the question the card is being asked.
    """

    def __init__(self, palette: theme.Palette) -> None:
        super().__init__()
        self.palette_id = palette.id
        self.preview_mode = theme.MODE_DARK
        self.is_selected = False
        self.setObjectName("themeChoice")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # A button asks its style for a height and ignores the layout inside it.
        self.setMinimumHeight(132)
        self.setToolTip(f"Pakai tema {palette.label}")
        self.setAccessibleName(palette.label)

        body = QVBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)

        self.preview = QFrame()
        self.preview.setObjectName("themePreview")
        self.preview.setFixedHeight(104)
        strip = QVBoxLayout(self.preview)
        strip.setContentsMargins(12, 12, 12, 12)
        strip.setSpacing(7)

        crown = QHBoxLayout()
        crown.setSpacing(6)
        self.accent_bar = QFrame()
        self.accent_bar.setFixedSize(58, 8)
        self.radio = QFrame()
        self.radio.setObjectName("themePreviewRadio")
        self.radio.setFixedSize(18, 18)
        ring = QHBoxLayout(self.radio)
        ring.setContentsMargins(6, 6, 6, 6)
        self.hole = QFrame()
        ring.addWidget(self.hole)
        crown.addWidget(self.accent_bar, 0, Qt.AlignmentFlag.AlignVCenter)
        crown.addStretch(1)
        crown.addWidget(self.radio, 0, Qt.AlignmentFlag.AlignVCenter)
        strip.addLayout(crown)

        self.lines = []
        for edge in (44, 66):
            line = QFrame()
            line.setFixedSize(edge, 6)
            strip.addWidget(line, 0, Qt.AlignmentFlag.AlignLeft)
            self.lines.append(line)

        self.panel = QFrame()
        self.panel.setObjectName("themePreviewPanel")
        panel_layout = QVBoxLayout(self.panel)
        panel_layout.setContentsMargins(10, 8, 10, 8)
        panel_layout.setSpacing(6)
        for edge in (72, 48):
            line = QFrame()
            line.setFixedSize(edge, 6)
            panel_layout.addWidget(line, 0, Qt.AlignmentFlag.AlignLeft)
            self.lines.append(line)
        strip.addWidget(self.panel, 0, Qt.AlignmentFlag.AlignLeft)

        name = QLabel(palette.label)
        name.setObjectName("themeName")
        name.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        body.addWidget(self.preview)
        body.addWidget(name)
        self._repaint_preview()

    def set_mode(self, mode: str) -> None:
        """The miniature is drawn in the mode the app is actually using."""
        if mode != self.preview_mode:
            self.preview_mode = mode
            self._repaint_preview()

    def setSelected(self, selected: bool) -> None:
        self.setChecked(selected)
        if selected != self.is_selected:
            self.is_selected = selected
            self._repaint_preview()

    def _repaint_preview(self) -> None:
        """Every colour here comes from this card's own palette, never the active one."""
        tokens = theme.tokens_for(self.palette_id, self.preview_mode)
        edge = f"2px solid {tokens.accent}" if self.is_selected else f"1px solid {tokens.border}"
        self.preview.setStyleSheet(
            f"background: {tokens.bg}; border: {edge}; border-radius: {theme.RADIUS['r_lg']};"
        )
        self.accent_bar.setStyleSheet(
            f"background: {tokens.accent}; border-radius: {theme.RADIUS['r_bar']};"
        )
        self.panel.setStyleSheet(
            f"background: {tokens.surface}; border: 1px solid {tokens.border_soft};"
            f" border-radius: {theme.RADIUS['r_md']};"
        )
        quiet = tokens.border_strong
        for line, colour in zip(self.lines, (tokens.muted, quiet, quiet, quiet)):
            line.setStyleSheet(f"background: {colour}; border-radius: {theme.RADIUS['r_bar']};")
        chosen = tokens.accent if self.is_selected else "transparent"
        ring = tokens.accent if self.is_selected else quiet
        self.radio.setStyleSheet(
            f"background: {chosen}; border: 1px solid {ring};"
            f" border-radius: {self.radio.width() // 2}px;"
        )
        self.hole.setVisible(self.is_selected)
        self.hole.setStyleSheet(
            f"background: {tokens.bg}; border-radius: {theme.RADIUS['r_bar']};"
        )


class _EffectSilhouette(QWidget):
    """A tiny painted stand-in for one GPU background shape, tinted by the active theme.

    It only suggests the silhouette (horizon arch, pinch band, rise dome); the real
    gradient lives in the shader. Keeping it a plain painted widget means the card
    costs nothing until it is on screen.
    """

    def __init__(self, shape_key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.shape_key = shape_key
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def paintEvent(self, event) -> None:
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        tokens = theme.active()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = QColor(tokens.accent)

        def glow(alpha: int) -> QColor:
            c = QColor(accent)
            c.setAlpha(alpha)
            return c

        if self.shape_key == "horizon":
            path = QPainterPath()
            path.moveTo(0, h)
            path.cubicTo(w * 0.22, h * 0.62, w * 0.32, h * 0.30, w * 0.5, h * 0.30)
            path.cubicTo(w * 0.68, h * 0.30, w * 0.78, h * 0.62, w, h)
            path.closeSubpath()
            grad = QLinearGradient(0, h, 0, h * 0.3)
            grad.setColorAt(0.0, glow(210))
            grad.setColorAt(1.0, glow(40))
            painter.fillPath(path, grad)
        elif self.shape_key == "pinch":
            path = QPainterPath()
            mid = h * 0.5
            band = h * 0.24
            path.moveTo(0, mid - band * 0.4)
            path.cubicTo(w * 0.3, mid - band, w * 0.7, mid + band, w, mid - band * 0.4)
            path.lineTo(w, mid + band * 0.4)
            path.cubicTo(w * 0.7, mid + band, w * 0.3, mid - band, 0, mid + band * 0.4)
            path.closeSubpath()
            grad = QLinearGradient(0, mid - band, 0, mid + band)
            grad.setColorAt(0.0, glow(20))
            grad.setColorAt(0.5, glow(220))
            grad.setColorAt(1.0, glow(20))
            painter.fillPath(path, grad)
        else:  # rise
            grad = QRadialGradient(w * 0.5, h * 1.25, h * 1.5)
            grad.setColorAt(0.0, glow(220))
            grad.setColorAt(0.5, glow(100))
            grad.setColorAt(1.0, glow(0))
            painter.fillRect(0, 0, w, h, grad)
        painter.end()


class BackgroundEffectChoice(QPushButton):
    """One background shape in the settings row, styled exactly like a ThemeChoice card.

    The preview is a painted silhouette of the shape instead of a miniature app, but
    the rounded border, top-right radio and accent-when-selected behaviour are shared
    with the palette grid so the two rows read as one family.
    """

    def __init__(self, shape_key: str, label: str) -> None:
        super().__init__()
        self.shape_key = shape_key
        self.is_selected = False
        self.setObjectName("themeChoice")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(132)
        self.setToolTip(f"Pakai efek background {label}")
        self.setAccessibleName(label)

        body = QVBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)

        self.preview = QFrame()
        self.preview.setObjectName("themePreview")
        self.preview.setFixedHeight(104)
        strip = QVBoxLayout(self.preview)
        strip.setContentsMargins(10, 10, 10, 10)
        strip.setSpacing(6)

        crown = QHBoxLayout()
        crown.addStretch(1)
        self.radio = QFrame()
        self.radio.setObjectName("themePreviewRadio")
        self.radio.setFixedSize(18, 18)
        ring = QHBoxLayout(self.radio)
        ring.setContentsMargins(6, 6, 6, 6)
        self.hole = QFrame()
        ring.addWidget(self.hole)
        crown.addWidget(self.radio, 0, Qt.AlignmentFlag.AlignVCenter)
        strip.addLayout(crown)

        self.silhouette = _EffectSilhouette(shape_key)
        strip.addWidget(self.silhouette, 1)

        name = QLabel(label)
        name.setObjectName("themeName")
        name.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        body.addWidget(self.preview)
        body.addWidget(name)
        self.refresh()

    def setSelected(self, selected: bool) -> None:
        self.setChecked(selected)
        if selected != self.is_selected:
            self.is_selected = selected
            self.refresh()

    def refresh(self) -> None:
        """Border, radio and silhouette all follow the currently active theme."""
        tokens = theme.active()
        edge = f"2px solid {tokens.accent}" if self.is_selected else f"1px solid {tokens.border}"
        self.preview.setStyleSheet(
            f"background: {tokens.bg}; border: {edge}; border-radius: {theme.RADIUS['r_lg']};"
        )
        quiet = tokens.border_strong
        chosen = tokens.accent if self.is_selected else "transparent"
        ring = tokens.accent if self.is_selected else quiet
        self.radio.setStyleSheet(
            f"background: {chosen}; border: 1px solid {ring};"
            f" border-radius: {self.radio.width() // 2}px;"
        )
        self.hole.setVisible(self.is_selected)
        self.hole.setStyleSheet(
            f"background: {tokens.bg}; border-radius: {theme.RADIUS['r_bar']};"
        )
        self.silhouette.update()


class ChatCopyButton(QPushButton):
    """'Salin' whose glyph is tinted like the stylesheet tints its text."""

    RESTING_COLOR = "${muted}"
    HOVER_COLOR = "${accent}"

    def __init__(self) -> None:
        super().__init__("Salin")
        self.setObjectName("chatCopyButton")
        self.setIconSize(QSize(14, 14))
        self.setToolTip("Salin teks jawaban ke clipboard")
        theme.remember(self, lambda button: button.setIcon(_chat_copy_icon(button.RESTING_COLOR)))
        self.setIcon(_chat_copy_icon(self.RESTING_COLOR))

    def enterEvent(self, event) -> None:
        self.setIcon(_chat_copy_icon(self.HOVER_COLOR))
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.setIcon(_chat_copy_icon(self.RESTING_COLOR))
        super().leaveEvent(event)


class ChatInput(QTextEdit):
    """Compact multi-line chat editor with Ctrl+Enter submit shortcut."""

    submit_requested = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumWidth(80)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAcceptRichText(False)
        self.setTabChangesFocus(True)
        self.textChanged.connect(self._adjust_height)
        self._adjust_height()

    def sizeHint(self) -> QSize:
        return QSize(160, 36)

    def minimumSizeHint(self) -> QSize:
        return QSize(80, 36)

    def _adjust_height(self) -> None:
        margins = self.contentsMargins()
        doc_height = int(self.document().size().height())
        height = max(36, min(96, doc_height + margins.top() + margins.bottom() + 8))
        self.setFixedHeight(height)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.submit_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class ChatBubble(QFrame):
    """Wrapped message bubble used in the chat history with avatar, timestamp, and copy button."""

    @staticmethod
    def _markdown_to_html(text: str) -> str:
        """Convert basic markdown to HTML for QLabel rich text display."""
        import re

        html = text

        # Code blocks (```...```)
        html = re.sub(
            r"```(\w*)\n(.*?)```",
            r'<pre style="background:${input};color:${text};padding:6px;border-radius: ${r_sm};font-size: ${fs_small};border:1px solid ${border};"><code>\2</code></pre>',
            html,
            flags=re.DOTALL,
        )

        # Inline code (`...`)
        html = re.sub(
            r"`([^`]+)`",
            r'<code style="background:${input};color:${text};padding:1px 4px;border-radius:2px;font-size: ${fs_small};">\1</code>',
            html,
        )

        # Headings
        html = re.sub(r"^### (.+)$", r'<h4 style="margin:4px 0 2px 0;">\1</h4>', html, flags=re.MULTILINE)
        html = re.sub(r"^## (.+)$", r'<h3 style="margin:6px 0 3px 0;">\1</h3>', html, flags=re.MULTILINE)
        html = re.sub(r"^# (.+)$", r'<h2 style="margin:8px 0 4px 0;">\1</h2>', html, flags=re.MULTILINE)

        # Bold (**text** or __text__)
        html = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", html)
        html = re.sub(r"__(.+?)__", r"<strong>\1</strong>", html)

        # Italic (*text* or _text_)
        html = re.sub(r"\*(.+?)\*", r"<em>\1</em>", html)
        html = re.sub(r"(?<!\w)_(.+?)_(?!\w)", r"<em>\1</em>", html)

        # Strikethrough (~~text~~)
        html = re.sub(r"~~(.+?)~~", r"<s>\1</s>", html)

        # Horizontal rule (--- or *** on their own line)
        html = re.sub(
            r"^(---|\*\*\*|___)$",
            r'<hr style="border:none;border-top:1px solid ${border};margin:8px 0;">',
            html,
            flags=re.MULTILINE,
        )

        # Unordered list items (-, *, +)
        html = re.sub(r"^[\*\-\+] (.+)$", r'<li>\1</li>', html, flags=re.MULTILINE)
        # Wrap consecutive <li> tags in <ul>
        html = re.sub(r"((?:<li>.*?</li>\s*)+)", r"<ul style=" + '"margin:4px 0;padding-left:20px;">' + r'\1</ul>', html, flags=re.DOTALL)

        # Numbered list items (1. text)
        html = re.sub(r"^\d+\. (.+)$", r'<li>\1</li>', html, flags=re.MULTILINE)
        # Wrap consecutive <li> tags that are not already in <ul> in <ol>
        html = re.sub(
            r"(?<!</ul>)(<li>.*?</li>(?:\s*<li>.*?</li>)*)",
            r'<ol style="margin:4px 0;padding-left:20px;">\1</ol>',
            html,
            flags=re.DOTALL,
        )

        # Line breaks (empty lines become <br><br>)
        html = re.sub(r"\n\n+", "<br><br>", html)
        # Single newlines become <br>
        html = re.sub(r"\n", "<br>", html)

        return f'<div style="color:${text};">{html}</div>'

    def __init__(self, sender: str, message: str, timestamp: datetime | None = None) -> None:
        super().__init__()
        self.setObjectName("chatBubbleUser" if sender == "Anda" else "chatBubbleAi")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.message_text = message  # Store raw message for copy
        self.sender_name = sender
        
        # Main layout with avatar and content
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(8, 8, 8, 8)
        main_layout.setSpacing(8)
        
        # Avatar icon - positioned at top-left
        avatar = QLabel()
        avatar.setObjectName("chatAvatar")
        avatar.setFixedSize(24, 24)
        avatar.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        avatar.setScaledContents(True)
        assets_dir = Path(__file__).resolve().parents[2] / "assets"
        glyph = str(assets_dir / ("person.png" if sender == "Anda" else "bot.png"))
        if QPixmap(glyph).isNull():
            avatar.setText("●" if sender == "Anda" else "◆")
        else:
            theme.remember(
                avatar, lambda label: theme.paint_glyph(label, glyph, "${accent}", 24)
            )
            theme.paint_glyph(avatar, glyph, "${accent}", 24)
        main_layout.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)
        
        # Content layout (sender, message, timestamp, copy button)
        content_layout = QVBoxLayout()
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(1)
        
        # Header row with sender and timestamp
        header_row = QHBoxLayout()
        header_row.setSpacing(4)
        sender_label = QLabel(sender)
        sender_label.setObjectName("chatSender")
        header_row.addWidget(sender_label)
        header_row.addStretch()
        
        # Timestamp
        if timestamp is None:
            timestamp = datetime.now()
        time_str = timestamp.strftime("%H:%M")
        timestamp_label = QLabel(time_str)
        timestamp_label.setObjectName("chatTimestamp")
        header_row.addWidget(timestamp_label)
        content_layout.addLayout(header_row)
        
        # Message body
        body = QLabel()
        body.setObjectName("chatMessage")
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        body.setMinimumHeight(16)
        body.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        if sender == "Anda":
            body.setTextFormat(Qt.TextFormat.PlainText)
            body.setText(message)
        else:
            try:
                body.setTextFormat(Qt.TextFormat.RichText)
                theme.paint_rich_text(body, self._markdown_to_html(message))
            except Exception:
                body.setTextFormat(Qt.TextFormat.PlainText)
                body.setText(message)
        content_layout.addWidget(body)
        self.body_label = body
        
        # Copy button (only for AI messages)
        if sender != "Anda":
            copy_row = QHBoxLayout()
            copy_row.addStretch()
            copy_button = ChatCopyButton()
            copy_button.clicked.connect(self._copy_to_clipboard)
            copy_row.addWidget(copy_button)
            content_layout.addLayout(copy_row)
        
        main_layout.addLayout(content_layout, 1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setMinimumHeight(48)
    
    def _copy_to_clipboard(self) -> None:
        """Copy message text to clipboard."""
        clipboard = QApplication.clipboard()
        clipboard.setText(self.message_text)


class TypingIndicator(QFrame):
    """Animated typing indicator showing three bouncing dots."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("typingIndicator")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(4)
        
        label = QLabel("AI sedang mengetik")
        label.setObjectName("typingLabel")
        layout.addWidget(label)
        
        self.dots = []
        for _ in range(3):
            dot = QLabel("●")
            dot.setObjectName("typingDot")
            dot.setFixedSize(8, 8)
            self.dots.append(dot)
            layout.addWidget(dot)
        
        layout.addStretch()
        
        # Animation timer
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._animate)
        self.timer.start(500)
        self._phase = 0
    
    def _animate(self) -> None:
        """Animate the bouncing dots."""
        self._phase = (self._phase + 1) % 3
        for i, dot in enumerate(self.dots):
            if i == self._phase:
                theme.paint(dot, "color: ${accent}; font-size: ${fs_micro};")
            else:
                theme.paint(dot, "color: ${disabled}; font-size: 8px;")


class SkeletonBar(QFrame):
    """A grey block standing in for text that has not been written yet."""

    def __init__(self, height: int, width: int, fixed: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("skeletonBar")
        self.setFrameShape(QFrame.Shape.Box)
        self.setFixedHeight(height)
        if fixed:
            # An Expanding widget with no content of its own gets zero width, so
            # the duration chip is the one bar that has to be pinned.
            self.setFixedWidth(width)
        else:
            self.setMaximumWidth(width)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)


class _SuggestionItem(QFrame):
    """Suggestion sub-card whose hover reveals a small add-to-To-Do button.

    The button overlays the top-right corner instead of joining the layout, so
    revealing it never shifts the title or the reason; both labels keep a right
    margin wide enough that their text never runs under the button.
    """

    def __init__(
        self,
        duration: str,
        title: str,
        reason: str,
        add_state=None,
        on_add=None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("todaySugItem")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._title = title.strip()
        self._add_state = add_state
        self._on_add = on_add
        layout = QHBoxLayout(self)
        layout.setContentsMargins(*(theme.SPACING["s_block"],) * 4)
        layout.setSpacing(theme.SPACING["s_inner"])
        chip_frame = QFrame()
        chip_frame.setObjectName("todayChipActive")
        chip_frame.setFrameShape(QFrame.Shape.Box)
        chip_layout = QHBoxLayout(chip_frame)
        chip_layout.setContentsMargins(10, 4, 10, 4)
        chip_lbl = QLabel(f"{duration} mnt")
        chip_lbl.setObjectName("todayChipText")
        chip_layout.addWidget(chip_lbl)
        layout.addWidget(chip_frame, 0, Qt.AlignmentFlag.AlignTop)
        content = QVBoxLayout()
        content.setSpacing(2)
        title_lbl = QLabel(title)
        title_lbl.setObjectName("todaySugTitle")
        title_lbl.setWordWrap(True)
        title_lbl.setMinimumWidth(1)
        title_lbl.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Minimum,
        )
        title_lbl.setContentsMargins(0, 0, 28, 0)
        content.addWidget(title_lbl)
        reason_lbl = ClampedLabel(reason)
        reason_lbl.setObjectName("todayInfo")
        reason_lbl.setMinimumWidth(1)
        reason_lbl.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Minimum,
        )
        reason_lbl.setContentsMargins(0, 0, 28, 0)
        content.addWidget(reason_lbl)
        layout.addLayout(content, 1)

        self.btn_add = QPushButton(self)
        self.btn_add.setObjectName("sugAddBtn")
        self.btn_add.setFixedSize(24, 24)
        self.btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self._glyph = QLabel()
        self._glyph.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        glyph_layout = QHBoxLayout(self.btn_add)
        glyph_layout.setContentsMargins(0, 0, 0, 0)
        glyph_layout.addWidget(self._glyph, 0, Qt.AlignmentFlag.AlignCenter)
        self.btn_add.hide()
        self.btn_add.clicked.connect(self._add_clicked)
        self._sync_add_state()
        theme.remember(self, lambda item: item._sync_add_state())

    def _paint_glyph(self, icon: str, color: str) -> None:
        path = Path(__file__).resolve().parents[2] / "assets" / icon
        theme.paint_svg_glyph(self._glyph, str(path), color, 14)

    def _sync_add_state(self) -> None:
        state = self._add_state(self._title) if self._add_state is not None else "add"
        if state == "exists":
            self.btn_add.setEnabled(False)
            self.btn_add.setToolTip("Sudah ada di To Do List")
            self._paint_glyph("check.svg", "${muted}")
        elif state == "full":
            self.btn_add.setEnabled(False)
            self.btn_add.setToolTip("Slot To Do List penuh (maks. 5)")
            self._paint_glyph("add.svg", "${muted}")
        else:
            self.btn_add.setEnabled(True)
            self.btn_add.setToolTip("Tambahkan ke To Do List")
            self._paint_glyph("add.svg", "${text}")

    def _add_clicked(self) -> None:
        if self._on_add is not None:
            self._on_add(self._title)
        self._sync_add_state()

    def resizeEvent(self, event) -> None:
        self.btn_add.move(self.width() - 34, 10)
        super().resizeEvent(event)

    def enterEvent(self, event) -> None:
        if self._on_add is not None:
            self._sync_add_state()
            self.btn_add.show()
            self.btn_add.raise_()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.btn_add.hide()
        super().leaveEvent(event)


class PillToggle(QFrame):
    """The rounded on/off switch from the Hari ini page, as a real control."""

    toggled = pyqtSignal(bool)

    PILL_WIDTH = 44
    PILL_HEIGHT = 24
    # Qt squares off a corner once its radius passes half the widget, so the knob
    # is 16px in a 24px track: the radius rungs then give a true capsule and a
    # true circle instead of two rounded rectangles pretending to be one.
    THUMB_SIZE = 16
    EDGE = 4

    def __init__(self, checked: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("todayToggle")
        self.setFrameShape(QFrame.Shape.Box)
        self.setFixedSize(self.PILL_WIDTH, self.PILL_HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.thumb = QFrame(self)
        self.thumb.setObjectName("todayToggleThumb")
        self.thumb.setFixedSize(self.THUMB_SIZE, self.THUMB_SIZE)
        self._checked: bool | None = None
        self._slide = QPropertyAnimation(self.thumb, b"pos", self)
        self._slide.setDuration(120)
        self._slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.setChecked(checked)

    def isChecked(self) -> bool:
        return bool(self._checked)

    def setChecked(self, checked: bool) -> None:
        checked = bool(checked)
        if self._checked == checked:
            return
        first = self._checked is None
        self._checked = checked
        for widget in (self, self.thumb):
            widget.setProperty("checked", checked)
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        target = QPoint(
            self.PILL_WIDTH - self.EDGE - self.THUMB_SIZE if checked else self.EDGE,
            (self.PILL_HEIGHT - self.THUMB_SIZE) // 2,
        )
        if first:
            self.thumb.move(target)
            return
        self._slide.stop()
        self._slide.setStartValue(self.thumb.pos())
        self._slide.setEndValue(target)
        self._slide.start()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setChecked(not self._checked)
            self.toggled.emit(self._checked)
        super().mousePressEvent(event)


class _UniformTabBar(QTabBar):
    """Every tab takes the widest tab's width, so the row reads as one control."""

    def tabSizeHint(self, index: int) -> QSize:
        hint = QTabBar.tabSizeHint(self, index)
        widest = max(QTabBar.tabSizeHint(self, i).width() for i in range(self.count()))
        return QSize(widest, hint.height())


class SyncWorker(QThread):
    """Run sync outside the Qt UI thread."""

    finished_result = pyqtSignal(object)

    def __init__(self, service: SyncService) -> None:
        super().__init__()
        self.service = service

    def run(self) -> None:
        self.finished_result.emit(self.service.sync())


class LLMWorker(QThread):
    """Run one chat request (Gemini or local Ollama) away from the UI thread."""

    finished_response = pyqtSignal(str, bool)

    def __init__(
        self,
        provider,
        prompt: str,
        provider_name: str = "AI",
        parent=None,
        server: OllamaServer | None = None,
        local_still_wanted: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self.provider = provider
        self.prompt = prompt
        self.provider_name = provider_name
        self.server = server
        self.local_still_wanted = local_still_wanted

    def run(self) -> None:
        try:
            if self.server is not None:
                if not _local_mode_still_wanted(self.local_still_wanted):
                    self.finished_response.emit(LOCAL_MODE_STOPPED_MESSAGE, False)
                    return
                self.server.ensure_running()
            text = self.provider.generate(self.prompt)
            self.finished_response.emit(text, True)
        except (GeminiProviderError, OllamaProviderError, ServerStartupError) as error:
            self.finished_response.emit(str(error), False)
        except Exception:
            self.finished_response.emit(
                f"{self.provider_name} gagal dihubungi. Periksa pengaturan penyedia AI.",
                False,
            )


class RecommendationWorker(QThread):
    """Generate and validate slot recommendations away from the UI thread."""

    finished_recommendations = pyqtSignal(object, str, str)

    def __init__(
        self,
        provider,
        prompt: str,
        task_titles: set[str],
        slot_minutes: int,
        provider_name: str,
        server: OllamaServer | None = None,
        local_still_wanted: Callable[[], bool] | None = None,
        temperature: float = 0.2,
        system: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.provider = provider
        self.prompt = prompt
        self.system = system
        self.task_titles = task_titles
        self.slot_minutes = slot_minutes
        self.provider_name = provider_name
        self.server = server
        self.local_still_wanted = local_still_wanted
        # The default keeps the first suggestion set dependable; a rotation asks
        # for a hotter sample so the model is allowed to pick a different combo.
        self.temperature = temperature

    def run(self) -> None:
        try:
            if self.server is not None:
                if not _local_mode_still_wanted(self.local_still_wanted):
                    self.finished_recommendations.emit([], LOCAL_MODE_STOPPED_MESSAGE, self.provider_name)
                    return
                self.server.ensure_running()
            validation_error: ValueError | None = None
            for attempt in range(2):
                prompt = self.prompt
                if attempt:
                    prompt += (
                        "\n\nPERBAIKI RESPONS SEBELUMNYA: keluarkan tepat 3 item valid "
                        "sebagai satu JSON array saja. Gunakan hanya judul tugas dari konteks "
                        "atau aktivitas umum yang diminta. Jangan beri penjelasan di luar JSON."
                    )
                try:
                    generate_json = getattr(self.provider, "generate_json", None)
                    raw = (
                        generate_json(
                            prompt,
                            schema=RECOMMENDATION_JSON_SCHEMA,
                            temperature=self.temperature,
                            system=self.system,
                        )
                        if self.provider_name == "Ollama" and callable(generate_json)
                        else self.provider.generate(prompt, system=self.system)
                    )
                    items = parse_recommendations(raw, self.slot_minutes, self.task_titles)
                    self.finished_recommendations.emit(items, "", self.provider_name)
                    return
                except ValueError as error:
                    validation_error = error
            raise ValueError(str(validation_error or "Respons AI tidak valid."))
        except (GeminiProviderError, OllamaProviderError, ServerStartupError) as error:
            primary_error = str(error)
        except ValueError as error:
            primary_error = f"AI_RESPONSE_INVALID: {error}"
        except Exception as error:
            primary_error = f"{type(error).__name__}: AI gagal membuat rekomendasi."

        self.finished_recommendations.emit([], primary_error, self.provider_name)


def _local_mode_still_wanted(check: Callable[[], bool] | None) -> bool:
    """A queued worker must not wake the server after the user switched it off."""
    return check is None or bool(check())


class OllamaModelsWorker(QThread):
    """Ask the Ollama server which models it can load, without blocking the UI."""

    finished_models = pyqtSignal(list, str)

    def __init__(
        self,
        provider: OllamaProvider,
        parent=None,
        server: OllamaServer | None = None,
        local_still_wanted: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self.provider = provider
        self.server = server
        self.local_still_wanted = local_still_wanted

    def run(self) -> None:
        try:
            if self.server is not None:
                if not _local_mode_still_wanted(self.local_still_wanted):
                    self.finished_models.emit([], LOCAL_MODE_STOPPED_MESSAGE)
                    return
                self.server.ensure_running()
            self.finished_models.emit(self.provider.list_models(), "")
        except (OllamaProviderError, ServerStartupError) as error:
            self.finished_models.emit([], str(error))
        except Exception:
            self.finished_models.emit([], "Server Ollama tidak dapat dihubungi.")


class GeocodeWorker(QThread):
    """Run HERE geocoding away from the UI thread."""

    finished = pyqtSignal(object)

    def __init__(self, provider: HereProvider, address: str) -> None:
        super().__init__()
        self.provider = provider
        self.address = address

    def run(self) -> None:
        try:
            result = self.provider.geocode(self.address)
            self.finished.emit(result)
        except Exception as exc:
            self.finished.emit(exc)


class PlanWorker(QThread):
    """Run PlannerService away from the UI thread."""

    finished = pyqtSignal(list)

    def __init__(
        self,
        service: PlannerService,
        schedule: tuple,
        config: PlannerConfig,
        force_refresh: bool = False,
        live_today: bool = False,
        generation: int = 0,
    ) -> None:
        super().__init__()
        self.service = service
        self.schedule = schedule
        self.config = config
        self.force_refresh = force_refresh
        self.live_today = live_today
        self.generation = generation

    def run(self) -> None:
        try:
            plans = self.service.compute_weekly(
                self.schedule,
                self.config,
                force_refresh=self.force_refresh,
                live_today=self.live_today,
            )
            self.finished.emit(plans)
        except Exception:
            self.finished.emit([])


class LocationDialog(QDialog):
    """Modal form to add or edit a saved location."""

    geocode_requested = pyqtSignal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        location: Location | None = None,
        fixed_type: LocationType | None = None,
    ) -> None:
        super().__init__(parent)
        self._location = location
        self._fixed_type = fixed_type
        self._lat: float | None = location.lat if location else None
        self._lng: float | None = location.lng if location else None
        editing = location is not None
        title = "Edit lokasi" if editing else "Tambah lokasi kustom"
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(480)
        self.setPalette(_themed_palette())
        theme.paint(self, """
            QDialog { background: ${bg}; color: ${text}; }
            QLabel { color: ${text}; }
            QComboBox { background: ${input}; color: ${text}; border: 1px solid ${border}; border-radius: ${r_md}; padding: 8px 10px; }
            QComboBox QAbstractItemView { background: ${surface}; color: ${text}; selection-background-color: ${hover}; }
            """)
        self._build_ui()
        if location:
            self.name_input.setText(location.name)
            self.address_input.setText(location.address)
            if location.has_coords:
                self._set_coord_status(location.lat, location.lng, "")

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(12)
        heading = QLabel("Edit lokasi" if self._location else "Tambah lokasi kustom")
        heading.setObjectName("dialogTitle")
        layout.addWidget(heading)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)

        self.name_input = QLineEdit()
        self.name_input.setObjectName("dialogInput")
        self.name_input.setPlaceholderText("Contoh: Kantor, Rumah Nenek")
        if self._fixed_type is not None:
            self.name_input.setEnabled(False)
        form.addRow("Nama lokasi *", self.name_input)

        self.address_input = QLineEdit()
        self.address_input.setObjectName("dialogInput")
        self.address_input.setPlaceholderText("Contoh: Jl. Sudirman No. 1, Jakarta")
        form.addRow("Alamat *", self.address_input)

        layout.addLayout(form)

        action_buttons_row = QHBoxLayout()
        action_buttons_row.setSpacing(10)

        self.pin_map_button = QPushButton("◆ Pilih di Peta (Pin on Map)")
        self.pin_map_button.setObjectName("primary")
        self.pin_map_button.setToolTip("Buka peta interaktif dan geser pin tepat ke lokasi yang diinginkan")
        self.pin_map_button.clicked.connect(self._open_map_picker)

        self.geocode_button = QPushButton("◎ Cari via HERE")
        self.geocode_button.setObjectName("secondary")
        self.geocode_button.setToolTip("Cari koordinat otomatis berdasarkan teks alamat yang diketik")
        self.geocode_button.clicked.connect(self._request_geocode)

        action_buttons_row.addWidget(self.pin_map_button)
        action_buttons_row.addWidget(self.geocode_button)
        action_buttons_row.addStretch()
        layout.addLayout(action_buttons_row)

        self.coord_status = QLabel("Koordinat belum ditentukan.")
        self.coord_status.setObjectName("muted")
        self.coord_status.setWordWrap(True)
        layout.addWidget(self.coord_status)

        self.error_label = QLabel()
        self.error_label.setObjectName("dialogError")
        self.error_label.setWordWrap(True)
        layout.addWidget(self.error_label)

        buttons = QDialogButtonBox()
        self.cancel_button = buttons.addButton("Batal", QDialogButtonBox.ButtonRole.RejectRole)
        self.save_button = buttons.addButton("Simpan lokasi", QDialogButtonBox.ButtonRole.AcceptRole)
        self.save_button.setObjectName("primary")
        self.cancel_button.setObjectName("secondary")
        self.save_button.clicked.connect(self._validate_and_accept)
        self.cancel_button.clicked.connect(self.reject)
        layout.addWidget(buttons)

    def _open_map_picker(self) -> None:
        from app.ui.map_dialog import MapPickerDialog

        picker = MapPickerDialog(
            parent=self,
            initial_lat=self._lat,
            initial_lng=self._lng,
        )
        addr_text = self.address_input.text().strip()
        if addr_text and not self._lat:
            picker.search_input.setText(addr_text)

        if picker.exec() == QDialog.DialogCode.Accepted:
            self._lat = picker.selected_lat
            self._lng = picker.selected_lng
            if picker.selected_address and (not self.address_input.text().strip() or "Titik Peta" in self.address_input.text()):
                self.address_input.setText(picker.selected_address[:140])
            self._set_coord_status(self._lat, self._lng, "Disetel dari Pin Peta")
            self.error_label.clear()

    def _request_geocode(self) -> None:
        address = self.address_input.text().strip()
        if not address:
            self.error_label.setText("Isi alamat terlebih dahulu.")
            return
        self.error_label.clear()
        self.geocode_button.setEnabled(False)
        self.coord_status.setText("Mencari koordinat di HERE...")
        self.geocode_requested.emit(address)

    def _set_coord_status(self, lat: float | None, lng: float | None, label: str) -> None:
        self._lat = lat
        self._lng = lng
        if lat is not None and lng is not None:
            extra = f" ({label})" if label else ""
            self.coord_status.setText(f"◉ Koordinat: {lat:.5f}, {lng:.5f}{extra}")
        else:
            self.coord_status.setText("Koordinat belum ditentukan.")
        self.geocode_button.setEnabled(True)

    def set_geocode_error(self, message: str) -> None:
        self.coord_status.setText(f"✕ {message}")
        self.geocode_button.setEnabled(True)

    def _validate_and_accept(self) -> None:
        if not self.name_input.text().strip():
            self.error_label.setText("Nama lokasi wajib diisi.")
            return
        if not self.address_input.text().strip():
            if self._lat is not None and self._lng is not None:
                self.address_input.setText(f"Titik Peta ({self._lat:.5f}, {self._lng:.5f})")
            else:
                self.error_label.setText("Alamat wajib diisi atau tentukan titik via Pin di Peta.")
                return
        self.accept()

    def values(self) -> Location:
        loc_type = self._fixed_type or (self._location.type if self._location else LocationType.CUSTOM)
        return Location(
            id=self._location.id if self._location else None,
            name=self.name_input.text().strip(),
            address=self.address_input.text().strip(),
            lat=self._lat,
            lng=self._lng,
            type=loc_type,
        )


class TaskDialog(QDialog):
    """Modal form for creating a manual task."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Tambah tugas")
        self.setModal(True)
        self.setMinimumWidth(460)
        self.setPalette(_themed_palette())
        theme.paint(self, """
            QDialog { background: ${bg}; color: ${text}; }
            QLabel { color: ${text}; }
            QComboBox, QDateTimeEdit { background: ${input}; color: ${text}; border: 1px solid ${border}; border-radius: ${r_md}; padding: 8px 10px; }
            QComboBox QAbstractItemView { background: ${surface}; color: ${text}; selection-background-color: ${hover}; selection-color: ${accent}; border: 1px solid ${border}; }
            QDateTimeEdit:disabled { background: ${bg}; color: ${disabled}; border-color: ${border}; }
            QCheckBox { color: ${text}; }
            QCheckBox::indicator { width: 18px; height: 18px; border: 1px solid ${border}; border-radius: ${r_sm}; background: ${input}; }
            QCheckBox::indicator:checked { background: ${accent}; border-color: ${accent}; }
            """)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(12)
        heading = QLabel("Tambah tugas")
        heading.setObjectName("dialogTitle")
        subtitle = QLabel("Simpan tugas manual ke daftar Nudo.")
        subtitle.setObjectName("muted")
        layout.addWidget(heading)
        layout.addWidget(subtitle)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        self.title_input = QLineEdit()
        self.title_input.setObjectName("dialogInput")
        self.title_input.setPlaceholderText("Contoh: Selesaikan laporan")
        form.addRow("Judul tugas *", self.title_input)
        self.description_input = QTextEdit()
        self.description_input.setObjectName("dialogInput")
        self.description_input.setPlaceholderText("Deskripsi atau catatan (opsional)")
        self.description_input.setFixedHeight(90)
        form.addRow("Deskripsi tugas", self.description_input)
        self.priority_input = QComboBox()
        self.priority_input.addItems(("Prioritas tinggi", "Prioritas sedang", "Prioritas rendah"))
        form.addRow("Prioritas", self.priority_input)
        self.no_due_input = QCheckBox("Tanpa tenggat")
        self.no_due_input.setChecked(True)
        form.addRow("Tenggat waktu", self.no_due_input)
        self.due_input = QDateTimeEdit()
        self.due_input.setCalendarPopup(True)
        self.due_input.setDisplayFormat("dd MMMM yyyy, HH:mm")
        self.due_input.setDateTime(QDateTime.currentDateTime())
        self.due_input.setEnabled(False)
        self.no_due_input.toggled.connect(lambda value: self.due_input.setEnabled(not value))
        form.addRow("", self.due_input)
        layout.addLayout(form)
        self.error_label = QLabel()
        self.error_label.setObjectName("dialogError")
        self.error_label.setWordWrap(True)
        layout.addWidget(self.error_label)
        buttons = QDialogButtonBox()
        self.cancel_button = buttons.addButton("Batal", QDialogButtonBox.ButtonRole.RejectRole)
        self.save_button = buttons.addButton("Simpan tugas", QDialogButtonBox.ButtonRole.AcceptRole)
        self.save_button.setObjectName("primary")
        self.cancel_button.setObjectName("secondary")
        self.save_button.clicked.connect(self._validate_and_accept)
        self.cancel_button.clicked.connect(self.reject)
        self.title_input.textChanged.connect(lambda: self.error_label.clear())
        layout.addWidget(buttons)

    def _validate_and_accept(self) -> None:
        if not self.title_input.text().strip():
            self.error_label.setText("Judul tugas wajib diisi.")
            self.title_input.setFocus()
            return
        self.accept()

    def values(self) -> tuple[str, str, int, datetime | None]:
        due_at = None
        if not self.no_due_input.isChecked():
            due_at = self.due_input.dateTime().toPyDateTime().replace(tzinfo=JAKARTA)
        return (
            self.title_input.text().strip(),
            self.description_input.toPlainText().strip(),
            self.priority_input.currentIndex() + 1,
            due_at,
        )


def _get_refresh_window(hour: int) -> str:
    """
    Klasifikasi jam ke dalam refresh window.
    - Pagi: 04:00 - 09:59 (membutuhkan data lalu lintas pagi)
    - Sore: 15:00 - 21:59 (membutuhkan data lalu lintas sore)
    - Malam: 22:00 - 03:59 (lalu lintas sepi, tidak butuh refresh)
    """
    if 4 <= hour <= 9:
        return "morning"
    elif 15 <= hour <= 21:
        return "afternoon"
    else:
        return "night"


class MainWindow(QMainWindow):
    """Application dashboard, schedule shell, task list, and settings."""

    def __init__(
        self,
        task_service: TaskService,
        sync_service: SyncService | None = None,
        location_repo: LocationRepository | None = None,
    ) -> None:
        super().__init__()
        self.task_service = task_service
        database_path = Path(
            getattr(task_service.repository, "database_path", "data/smartplaner.sqlite3")
        ).resolve()
        self.location_repo = location_repo or LocationRepository(database_path)
        self._schedule_file = database_path.parent / "schedule.json"
        self._schedule_load_warning = ""
        from app.repositories.recommendation_repository import RecommendationRepository

        self.recommendation_repository = RecommendationRepository(database_path)
        self.scratchpad_repository = ScratchpadRepository(database_path)
        self.todo_repository = TodoRepository(database_path)
        # Load travel settings from environment variables (loaded from .env by main.py)
        self.transport_mode = canonical_travel_key(os.getenv(TRAVEL_MODE_KEY, "Motor"))
        self.prep_minutes = int(os.getenv(PREP_MINUTES_KEY, "60"))
        self.travel_buffer = int(os.getenv(TRAVEL_BUFFER_KEY, "15"))
        self.arrival_buffer = int(os.getenv(ARRIVAL_BUFFER_KEY, "10"))
        self._estimated_travel_by_mode: dict[str, int] = {}
        self._travel_provider_by_mode: dict[str, str] = {}
        self._travel_provider_tag = ""
        self._plan_worker_mode = ""
        self._plan_generation = 0
        self._plan_worker_generation = 0
        self._pending_plan_refresh: tuple[bool, bool] | None = None
        self._current_plans: list[DayPlan] = []
        self.sync_service = sync_service
        self.sync_worker: SyncWorker | None = None
        self.gemini_provider = GeminiProvider(os.getenv(GEMINI_KEY, ""))
        self.ollama_provider = OllamaProvider(
            os.getenv(OLLAMA_URL_KEY, DEFAULT_OLLAMA_URL),
            os.getenv(OLLAMA_MODEL_KEY, DEFAULT_OLLAMA_MODEL),
        )
        # Exactly one provider serves the chat at a time; the local one wins.
        self.local_llm_enabled = env_flag(os.getenv(LOCAL_LLM_KEY), default=False)
        self.ollama_idle_minutes = env_minutes(
            os.getenv(OLLAMA_IDLE_KEY), default=DEFAULT_IDLE_MINUTES
        )
        self.ollama_server = OllamaServer(
            self.ollama_provider.base_url,
            log_path=Path(
                getattr(task_service.repository, "database_path", "data/smartplaner.sqlite3")
            ).parent
            / "ollama_server.log",
        )
        self._ollama_status_text = "Menunggu pemakaian pertama"
        self._ollama_status_active = False
        self.chat_worker: LLMWorker | None = None
        self.recommendation_worker: RecommendationWorker | None = None
        self.ollama_models_worker: OllamaModelsWorker | None = None
        self._chat_awaiting_response = False
        self._chat_request_timer = QTimer(self)
        self._chat_request_timer.setSingleShot(True)
        self._chat_request_timer.timeout.connect(self._chat_request_timed_out)
        # Stops the server we started once the AI features have been idle.
        self._local_idle_timer = QTimer(self)
        self._local_idle_timer.setSingleShot(True)
        self._local_idle_timer.timeout.connect(self._local_idle_elapsed)
        self.schedule: list[ScheduleEntry] = self._load_schedule()
        self.context_builder = AppContextBuilder(
            self.task_service, tuple(self.schedule), travel=self._resolve_travel_minutes
        )
        self.task_form_status = QLabel()

        here_key = os.getenv(HERE_KEY, "").strip()
        try:
            db_path = getattr(task_service.repository, "database_path", "data/smartplaner.sqlite3")
            self._here_provider: HereProvider | None = (
                HereProvider(here_key, database_path=db_path) if here_key else None
            )
        except Exception:
            self._here_provider = None

        travel_provider = self._here_provider if self._here_provider else MockProvider()
        self.planner_service = PlannerService(travel_provider, self.location_repo)
        self.plan_worker: PlanWorker | None = None
        self.geocode_worker: GeocodeWorker | None = None
        self._active_location_dialog: LocationDialog | None = None

        self.sync_timer = QTimer(self)
        self.sync_timer.setInterval(3 * 60 * 60 * 1000)
        self.sync_timer.timeout.connect(self._start_sync)

        # Scheduled travel refresh timer - checks every minute for 5 AM and 5 PM
        self._travel_refresh_timer = QTimer(self)
        self._travel_refresh_timer.setInterval(60 * 1000)  # Check every minute
        self._travel_refresh_timer.timeout.connect(self._scheduled_travel_refresh)
        self._travel_refresh_timer.start()

        # Keeps the Jadwal Hari Ini highlight on the row the clock has reached
        self._today_clock_timer = QTimer(self)
        self._today_clock_timer.setInterval(60 * 1000)
        self._today_clock_timer.timeout.connect(self._sync_active_row)
        self._today_clock_timer.start()

        self.setWindowTitle("Nudo")
        self.resize(1560, 900)
        self.setMinimumWidth(WINDOW_MIN_WIDTH)
        # Every widget below paints from these tokens, so they must be active first.
        self.theme_id, self.theme_mode = _theme_preference()
        self._theme_resolved = theme.resolve_mode(self.theme_mode)
        theme.set_active(self.theme_id, self.theme_mode)
        self.background_effect = _background_effect_preference()
        self._build_ui()
        self._refresh_tasks()
        self._refresh_location_list()
        self._restore_saved_recommendations()
        # Initialize task subtitle with last sync time
        self._update_task_subtitle()
        # Load cached travel data on startup instead of defaults
        self._load_cached_plan()
        QTimer.singleShot(0, self._show_schedule_load_warning)
        # Check if we need to force refresh on startup (last refresh too old)
        self._check_startup_refresh()
        if self.sync_service:
            self.sync_timer.start()
            QTimer.singleShot(1200, self._start_sync)

    def changeEvent(self, event) -> None:
        """Windows can flip light/dark while we are open; follow it when the user asked us to."""
        if (
            event.type() == QEvent.Type.WindowActivate
            and self.theme_mode == theme.MODE_SYSTEM
            and theme.resolve_mode(theme.MODE_SYSTEM) != self._theme_resolved
        ):
            self._repaint_theme()
        super().changeEvent(event)

    def closeEvent(self, event) -> None:
        """No QThread may outlive the window: destroying a running one aborts the process."""
        self._plan_generation += 1
        self._pending_plan_refresh = None
        self._chat_request_timer.stop()
        self._local_idle_timer.stop()
        self.sync_timer.stop()
        self._travel_refresh_timer.stop()
        self.bg_ascii.cleanup()
        workers = (
            self.chat_worker,
            self.ollama_models_worker,
            self.sync_worker,
            self.plan_worker,
            self.geocode_worker,
            self.recommendation_worker,
            self.pdf_panel.worker,
        )
        for worker in workers:
            if worker is None or not worker.isRunning():
                continue
            worker.requestInterruption()
            # A local model can hold the request for minutes, so give up rather than hang.
            if not worker.wait(3000):
                worker.terminate()
                worker.wait(2000)
        # Leaving the server running would keep the model in memory after we quit.
        self.ollama_server.stop()
        super().closeEvent(event)

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        self._chat_root = root  # overlay is parented here
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)

        page_definitions = (
            ("Hari ini", self._today_page()),
            ("Jadwal mingguan", self._weekly_page()),
            ("Tugas", self._tasks_page()),
            ("Catatan Kilat", self._scratchpad_page()),
            ("Alat PDF", self._pdf_page()),
            ("Pengaturan", self._settings_page()),
        )
        sidebar = self._build_sidebar(tuple(name for name, _ in page_definitions))
        self.pages = PageRevealStack()
        for index, (_name, page) in enumerate(page_definitions):
            if index < len(self.nav_buttons):
                self.nav_buttons[index].clicked.connect(
                    lambda checked=False, target=index: self._select_page(target)
                )
            self.pages.addWidget(page)
        _paint_nav_icons(sidebar)
        self._refresh_sidebar()
        layout.addWidget(sidebar)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.addWidget(self.pages, 1)
        layout.addWidget(content, 1)
        root.setAutoFillBackground(True)
        root.setPalette(self.palette())
        self.setCentralWidget(root)
        # The GPU gradient sits under every page, the sidebar and the chat overlay.
        self.bg_ascii = GradientAsciiBackground(root)
        self.bg_ascii.setGeometry(0, 0, root.width(), root.height())
        self.bg_ascii.lower()
        self._sync_background_palette()
        self.bg_ascii.set_shape(self.background_effect)
        self._select_page(0)
        self._apply_styles()
        self._build_chat_overlay()

    def _build_chat_overlay(self) -> None:
        """Build the Chat AI panel as a floating overlay above the content area.

        The overlay is a plain QWidget parented to the root content widget, so
        it draws on top of all pages without participating in any layout. Opening
        or closing it never reflows the sidebar or any page behind it.
        """
        # --- Overlay container (parented to root, not to the dock system) ---
        overlay = QWidget(self._chat_root)
        overlay.setObjectName("chatOverlay")
        overlay.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        overlay.hide()

        # Outer layout: resize handle on the left, panel body fills the rest
        outer = QHBoxLayout(overlay)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # --- Resize handle ---
        def _get_w() -> int:
            return self._chat_panel_width

        def _set_w(w: int) -> None:
            clamped = max(CHAT_REST_WIDTH, min(CHAT_MAX_WIDTH, w))
            if clamped == self._chat_panel_width:
                return
            self._chat_panel_width = clamped
            self._reposition_chat_overlay()

        self._resize_handle = ChatResizeHandle(overlay, _get_w, _set_w)
        outer.addWidget(self._resize_handle)

        # --- Panel body ---
        panel = ChatPanel()
        panel.setObjectName("chatPanel")
        panel_layout = QGridLayout(panel)
        panel_layout.setContentsMargins(
            theme.SPACING["s_inner"],
            theme.SPACING["s_inner"],
            theme.SPACING["s_inner"],
            theme.SPACING["s_inner"],
        )
        panel_layout.setSpacing(theme.SPACING["s_inline"])
        panel_layout.setColumnStretch(0, 1)
        outer.addWidget(panel, 1)

        row = 0

        # Header row - title at top-left, close button at top-right
        header_row = QHBoxLayout()
        header_row.setSpacing(8)
        title_column = QVBoxLayout()
        title_column.setSpacing(2)
        title = QLabel("Chat AI")
        title.setObjectName("chatTitle")
        subtitle = QLabel("Asisten Nudo")
        subtitle.setObjectName("chatSubtitle")
        title_column.addWidget(title, 0, Qt.AlignmentFlag.AlignLeft)
        title_column.addWidget(subtitle, 0, Qt.AlignmentFlag.AlignLeft)
        header_row.addLayout(title_column, 1)
        close_button = QPushButton("✕")
        close_button.setObjectName("chatClose")
        close_button.setFixedSize(28, 28)
        close_button.setToolTip("Tutup Chat AI")
        close_button.clicked.connect(lambda: self._slide_chat(False))
        header_row.addWidget(close_button)
        panel_layout.addLayout(header_row, row, 0)
        row += 1

        # The hairline that ends the header the way the editor card ends its title.
        chat_rule = QFrame()
        chat_rule.setObjectName("chatRule")
        chat_rule.setFixedHeight(1)
        panel_layout.addWidget(chat_rule, row, 0)
        row += 1

        self.chat_demo_note = QLabel(self._chat_note_text())
        self.chat_demo_note.setObjectName("chatDemo")
        self.chat_demo_note.setWordWrap(True)
        panel_layout.addWidget(self.chat_demo_note, row, 0)
        row += 1

        # Chat history container - QScrollArea with QVBoxLayout for proper widget height handling
        self.chat_scroll = SmoothScrollArea()
        self.chat_scroll.setObjectName("chatScroll")
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.chat_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.chat_scroll.setContentsMargins(0, 0, 0, 0)

        self.chat_content = QWidget()
        self.chat_content.setObjectName("chatContent")
        self.chat_content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.chat_layout = QVBoxLayout(self.chat_content)
        self.chat_layout.setContentsMargins(4, 4, 8, 8)
        self.chat_layout.setSpacing(8)
        self.chat_layout.addStretch(1)

        self.chat_scroll.setWidget(self.chat_content)
        # Row stretch = 1, so scroll area takes all available space
        panel_layout.addWidget(self.chat_scroll, row, 0, 1, 1)
        panel_layout.setRowStretch(row, 1)
        row += 1

        # Typing indicator (hidden by default)
        self.typing_indicator = TypingIndicator()
        self.typing_indicator.hide()
        panel_layout.addWidget(self.typing_indicator, row, 0)
        row += 1

        # Quick prompts section
        quick_prompts_card = QFrame()
        quick_prompts_card.setObjectName("quickPromptsCard")
        quick_prompts_layout = QVBoxLayout(quick_prompts_card)
        quick_prompts_layout.setContentsMargins(8, 6, 8, 6)
        quick_prompts_layout.setSpacing(4)

        # Label row with icon and text vertically aligned
        prompts_header = QHBoxLayout()
        prompts_header.setSpacing(4)
        assets_dir = Path(__file__).resolve().parents[2] / "assets"
        lightbulb_path = str(assets_dir / "lightbulb.png")
        lightbulb_icon = QLabel()
        lightbulb_icon.setFixedSize(14, 14)
        if QPixmap(lightbulb_path).isNull():
            lightbulb_icon.setText("✦")
            theme.paint(lightbulb_icon, "font-size: ${fs_small};")
        else:
            theme.remember(
                lightbulb_icon,
                lambda label: theme.paint_glyph(label, lightbulb_path, "${muted}", 14),
            )
            theme.paint_glyph(lightbulb_icon, lightbulb_path, "${muted}", 14)
        lightbulb_text = QLabel("Pertanyaan cepat")
        lightbulb_text.setObjectName("quickPromptsLabel")
        prompts_header.addWidget(lightbulb_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        prompts_header.addWidget(lightbulb_text, 0, Qt.AlignmentFlag.AlignVCenter)
        prompts_header.addStretch()
        quick_prompts_layout.addLayout(prompts_header)

        # Prompt buttons in a row
        prompts_buttons = QHBoxLayout()
        prompts_buttons.setSpacing(3)
        for prompt in ("Status tugas", "Jadwal hari ini", "Rencana pagi"):
            prompt_button = QPushButton(prompt)
            prompt_button.setObjectName("chatQuickPrompt")
            prompt_button.setFixedHeight(26)
            prompt_button.clicked.connect(lambda checked=False, text=prompt: self._use_chat_prompt(text))
            prompts_buttons.addWidget(prompt_button)
        quick_prompts_layout.addLayout(prompts_buttons)
        panel_layout.addWidget(quick_prompts_card, row, 0)
        row += 1

        # Input area - pinned to bottom row
        input_card = QFrame()
        input_card.setObjectName("inputCard")
        input_layout = QVBoxLayout(input_card)
        input_layout.setContentsMargins(4, 4, 4, 4)
        input_layout.setSpacing(0)

        # Input row with send button
        input_row = QHBoxLayout()
        input_row.setSpacing(6)

        self.chat_input = ChatInput()
        self.chat_input.setObjectName("chatInput")
        self.chat_input.setPlaceholderText("Tulis pertanyaan... (Ctrl+Enter untuk kirim)")
        self.chat_input.submit_requested.connect(self._send_chat_message)
        input_row.addWidget(self.chat_input, 1)

        self.chat_send_button = QPushButton()
        self.chat_send_button.setObjectName("chatSendButton")
        sent_path = str(assets_dir / "sent.png")
        if QPixmap(sent_path).isNull():
            self.chat_send_button.setText("Kirim")
        else:
            sent_icon = QLabel()
            theme.remember(
                sent_icon, lambda label: theme.paint_glyph(label, sent_path, "${ink}", 16)
            )
            theme.paint_glyph(sent_icon, sent_path, "${ink}", 16)
            sent_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            send_btn_layout = QHBoxLayout(self.chat_send_button)
            send_btn_layout.setContentsMargins(0, 0, 0, 0)
            send_btn_layout.addStretch(1)
            send_btn_layout.addWidget(sent_icon)
            send_btn_layout.addStretch(1)
        self.chat_send_button.setFixedSize(36, 36)
        self.chat_send_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.chat_send_button.setToolTip("Kirim pesan (Ctrl+Enter)")
        self.chat_send_button.setAccessibleName("Kirim pesan")
        self.chat_send_button.clicked.connect(self._send_chat_message)
        input_row.addWidget(self.chat_send_button, 0, Qt.AlignmentFlag.AlignVCenter)

        input_layout.addLayout(input_row)

        # Clear history button at bottom-right
        clear_row = QHBoxLayout()
        clear_row.addStretch()
        self.clear_chat_button = QPushButton("Hapus riwayat")
        self.clear_chat_button.setObjectName("chatClearButton")
        self.clear_chat_button.clicked.connect(self._clear_chat_history)
        clear_row.addWidget(self.clear_chat_button)
        input_layout.addLayout(clear_row)

        panel_layout.addWidget(input_card, row, 0)

        # Keep a reference to the overlay and initialize state
        self._chat_overlay = overlay
        self._chat_panel = panel
        self.chat_dock = overlay  # alias for backwards compatibility
        overlay.setMinimumWidth(CHAT_REST_WIDTH)
        overlay.setMaximumWidth(CHAT_MAX_WIDTH)
        self._chat_panel_width = CHAT_REST_WIDTH
        self._chat_visible = False
        self._chat_animations: list[QPropertyAnimation] = []
        self._chat_animating = False

        # Lightweight snapshot proxy for smooth 60+ FPS slide animation
        self._chat_proxy = ChatProxyWidget(overlay)

        # Keep the frosted backdrop in step with the page behind the panel.
        self._chat_backdrop_timer = QTimer(self)
        self._chat_backdrop_timer.setInterval(500)
        self._chat_backdrop_timer.timeout.connect(self._refresh_chat_backdrop)
        self._chat_backdrop_debounce = QTimer(self)
        self._chat_backdrop_debounce.setSingleShot(True)
        self._chat_backdrop_debounce.setInterval(120)
        self._chat_backdrop_debounce.timeout.connect(self._refresh_chat_backdrop)

        # Watch the panel for resize events (for bubble widths)
        panel.installEventFilter(self)
        self._load_chat_history()

    def resizeEvent(self, event) -> None:
        """Keep the floating chat overlay flush with the right edge on window resize."""
        super().resizeEvent(event)
        container = self.centralWidget()
        if container is not None and getattr(self, "bg_ascii", None) is not None:
            self.bg_ascii.setGeometry(0, 0, container.width(), container.height())
            self.bg_ascii.lower()
        if getattr(self, "_chat_overlay", None) is not None:
            self._reposition_chat_overlay()

    def _reposition_chat_overlay(self) -> None:
        """Set the overlay's geometry so it hugs the right edge of the content root."""
        overlay = self._chat_overlay
        root = self._chat_root
        if overlay is None or root is None:
            return
        root_h = root.height()
        root_w = root.width()
        w = self._chat_panel_width
        x = root_w - w
        overlay.setGeometry(x, 0, w, root_h)
        if hasattr(self, "_chat_proxy") and self._chat_proxy.isVisible():
            self._chat_proxy.setGeometry(0, 0, w, root_h)
        overlay.raise_()
        if getattr(self, "_chat_visible", False) and not self._chat_animating:
            self._chat_backdrop_debounce.start()

    def _refresh_chat_backdrop(self, force: bool = False) -> None:
        """Blur a snapshot of the page behind the chat panel into its background.

        The overlay is parked off-screen for the capture (moving it, not hiding
        it, so the input keeps focus) and the GPU gradient is grabbed separately
        because QWidget.grab() cannot see QOpenGLWidget contents.
        """
        if getattr(self, "_chat_animating", False) or (
            not force and not getattr(self, "_chat_visible", False)
        ):
            return
        overlay = getattr(self, "_chat_overlay", None)
        root = self._chat_root
        if overlay is None or root is None or root.width() <= 0 or root.height() <= 0:
            return
        w = self._chat_panel_width
        h = root.height()
        region = QRect(root.width() - w, 0, w, h)
        # Extra ring so the blur has real pixels to sample at the panel edges.
        expanded = region.adjusted(-32, -32, 32, 32).intersected(QRect(0, 0, root.width(), h))

        saved = overlay.geometry()
        overlay.setGeometry(root.width(), 0, w, h)
        bg = getattr(self, "bg_ascii", None)
        bg_was_visible = bg is not None and bg.isVisible()
        if bg_was_visible:
            bg.hide()
        try:
            content = root.grab(expanded)
        finally:
            if bg_was_visible:
                bg.show()
                bg.lower()
            overlay.setGeometry(saved)
            overlay.raise_()
        if content.width() != expanded.width() or content.height() != expanded.height():
            content = content.scaled(
                expanded.size(),
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )

        base = QImage(expanded.size(), QImage.Format.Format_ARGB32_Premultiplied)
        base.fill(QColor(theme.active().bg))
        painter = QPainter(base)
        if bg is not None:
            frame = bg.grabFramebuffer()
            if not frame.isNull():
                if frame.width() != root.width() or frame.height() != root.height():
                    frame = frame.scaled(
                        root.width(),
                        root.height(),
                        Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                painter.drawImage(0, 0, frame.copy(expanded))
        painter.drawPixmap(0, 0, content)
        painter.end()

        # Half resolution keeps the blur cheap; the smooth upscale adds frost.
        small = base.scaled(
            max(base.width() // 2, 1),
            max(base.height() // 2, 1),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        scene = QGraphicsScene()
        item = scene.addPixmap(QPixmap.fromImage(small))
        blur = QGraphicsBlurEffect()
        blur.setBlurRadius(14)
        blur.setBlurHints(QGraphicsBlurEffect.BlurHint.QualityHint)
        item.setGraphicsEffect(blur)
        blurred = QImage(small.size(), QImage.Format.Format_ARGB32_Premultiplied)
        blurred.fill(Qt.GlobalColor.transparent)
        painter = QPainter(blurred)
        scene.render(
            painter,
            QRectF(0, 0, small.width(), small.height()),
            QRectF(0, 0, small.width(), small.height()),
        )
        painter.end()

        crop = QRect(
            (region.x() - expanded.x()) // 2,
            (region.y() - expanded.y()) // 2,
            max(w // 2, 1),
            max(h // 2, 1),
        )
        self._chat_panel.set_backdrop(QPixmap.fromImage(blurred.copy(crop)))

    def eventFilter(self, obj, event) -> bool:
        """Chat bubbles follow their panel's width; the calendar week follows the wheel."""
        if obj is getattr(self, "_settings_pane", None) and event.type() in (
            QEvent.Type.Paint,
            QEvent.Type.Polish,
            QEvent.Type.StyleChange,
            QEvent.Type.PaletteChange,
            QEvent.Type.ApplicationPaletteChange,
        ):
            obj.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        if obj.objectName() == "chatPanel" and event.type() == QEvent.Type.Resize:
            try:
                self._update_chat_bubble_widths()
            except Exception:
                pass
        if obj is getattr(self, "weekly_cal_viewport", None) and event.type() == QEvent.Type.Resize:
            self._fit_weekly_columns()
        if obj in (getattr(self, "weekly_cal_viewport", None), getattr(self, "weekly_cal_container", None)):
            if event.type() == QEvent.Type.Wheel and self._scroll_weekly_calendar(event):
                return True
        if obj is getattr(self, "_today_viewport", None) and event.type() == QEvent.Type.Resize:
            self._fit_today_columns()
        return super().eventFilter(obj, event)

    def _scroll_weekly_calendar(self, event) -> bool:
        """Turn the wheel into sideways travel, because the week is wider than the page.

        The columns only ever overflow to the right, and a vertical wheel over a
        horizontal strip is the gesture people reach for without thinking.
        """
        bar = self.weekly_cal_scroll.horizontalScrollBar()
        if bar.maximum() == 0 or event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.MetaModifier
        ):
            return False
        pixels = event.pixelDelta().x() or event.pixelDelta().y()
        if not pixels:
            # One notch covers a third of a day column, so a flick lands the
            # reader on the next day rather than a few rows sideways.
            notches = (event.angleDelta().x() or event.angleDelta().y()) / 120
            pixels = notches * self._weekly_cal_share / 3
        if not pixels:
            return False
        self.weekly_cal_scroll.scroll_by(dx=-pixels)
        event.accept()
        return True

    def _fit_today_columns(self) -> None:
        """Stack the Today columns when the viewport is too narrow for the pair.

        Side by side the page needs the sum of both columns' minimum widths, and
        the chat dock takes exactly that much room away when it slides open;
        stacking keeps every card whole instead of scrolling it off the page.
        """
        cols = getattr(self, "_today_cols", None)
        viewport = getattr(self, "_today_viewport", None)
        content = getattr(self, "_today_content", None)
        if cols is None or viewport is None or content is None:
            return
        available = viewport.width()
        if available <= 0:
            return
        # Breathing room either side, like the reference mock, but never so much
        # that the three columns stop fitting; it collapses to zero when narrow.
        row_min = 3 * TODAY_COL_MIN_WIDTH + 2 * theme.SPACING["s_gap"] + 12
        inset = max(0, min(TODAY_SIDE_INSET_MAX, (available - row_min) // 2))
        side = max(inset, TODAY_SHADOW_ROOM)
        content.layout().setContentsMargins(side, TODAY_SHADOW_ROOM, side + 12, TODAY_SHADOW_ROOM)
        if self._today_stacked:
            if available > self._today_pair_width + TODAY_STACK_MARGIN:
                self._today_stacked = False
                cols.setDirection(QBoxLayout.Direction.LeftToRight)
        else:
            # The pair's own minimum, margins included, measured fresh because
            # longer task titles can raise it while nobody is resizing anything.
            self._today_pair_width = content.minimumSizeHint().width()
            if available < self._today_pair_width:
                self._today_stacked = True
                cols.setDirection(QBoxLayout.Direction.TopToBottom)

    def _fit_weekly_columns(self) -> None:
        """Four day columns share the viewport; the rest wait behind the side scroll.

        A week squeezed into seven thin columns is unreadable, and seven wide
        ones push the weekend off the page, so the column width is always a
        quarter of the viewport and the layout scrolls sideways for the rest.
        """
        layout = getattr(self, "weekly_cal_layout", None)
        viewport = getattr(self, "weekly_cal_viewport", None)
        if layout is None or viewport is None or layout.count() == 0:
            return
        width = viewport.width()
        if width <= 0:
            return
        gap = theme.SPACING["s_block"]
        share = max(200, (width - 3 * gap) // 4)
        self._weekly_cal_share = share
        for index in range(layout.count()):
            widget = layout.itemAt(index).widget()
            if widget is not None:
                widget.setMinimumWidth(share)

    def _update_chat_bubble_widths(self) -> None:
        new_width = self.chat_scroll.viewport().width() - 16
        if new_width <= 0:
            return
        for i in range(self.chat_layout.count()):
            item = self.chat_layout.itemAt(i)
            widget = item.widget() if item else None
            if widget is not None:
                widget.setMaximumWidth(new_width)
                widget.updateGeometry()

    def _toggle_chat(self) -> None:
        """Slide the floating chat overlay open or closed."""
        self._slide_chat(not self._chat_visible)

    def _slide_chat(self, opening: bool) -> None:
        """Slide the floating overlay in from (or out to) the right edge.

        The animation moves the overlay's X position; the main content is never
        touched so there is no reflow or jitter on the pages behind it.
        A second click mid-flight reverses from wherever the slide happens to be.
        """
        if hasattr(self, "pages") and self.pages is not None:
            self.pages.finish_reveal()

        is_mid_flight = self._chat_animating

        for anim in self._chat_animations:
            anim.stop()
        self._chat_animations.clear()

        overlay = self._chat_overlay
        root = self._chat_root
        root_w = root.width()
        root_h = root.height()
        panel_w = self._chat_panel_width

        if opening:
            # Position off-screen to the right, then show before animating in.
            if not self._chat_visible and not is_mid_flight:
                overlay.setGeometry(root_w, 0, panel_w, root_h)
            overlay.show()
            overlay.raise_()
            start_x = overlay.x()
            end_x = root_w - panel_w
        else:
            start_x = overlay.x()
            end_x = root_w  # slide fully off-screen

        # Snapshot caching: capture rendered overlay into proxy before animation begins
        if not is_mid_flight:
            self._chat_panel.show()
            self._resize_handle.show()
            if opening:
                self._refresh_chat_backdrop(force=True)
            snapshot = overlay.grab()
            self._chat_proxy.set_pixmap(snapshot)

        self._chat_proxy.setGeometry(0, 0, panel_w, root_h)
        self._chat_proxy.show()
        self._chat_proxy.raise_()
        self._chat_panel.hide()
        self._resize_handle.hide()

        self._chat_animating = True
        self._chat_visible = opening

        anim = QPropertyAnimation(overlay, b"pos", overlay)
        anim.setDuration(CHAT_SLIDE_MS)
        anim.setStartValue(QPoint(start_x, 0))
        anim.setEndValue(QPoint(end_x, 0))
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(self._chat_slide_opened if opening else self._chat_slide_closed)
        self._chat_animations.append(anim)
        anim.start()

        if opening:
            self.chat_input.setFocus()

    def _chat_slide_opened(self) -> None:
        self._chat_animations.clear()
        self._chat_animating = False
        self._chat_proxy.hide()
        self._chat_panel.show()
        self._resize_handle.show()
        self._chat_overlay.setMinimumWidth(CHAT_REST_WIDTH)
        self._chat_overlay.setMaximumWidth(CHAT_MAX_WIDTH)
        self.chat_input.setFocus()
        self._refresh_chat_backdrop()
        self._chat_backdrop_timer.start()

    def _chat_slide_closed(self) -> None:
        self._chat_animations.clear()
        self._chat_animating = False
        self._chat_backdrop_timer.stop()
        self._chat_backdrop_debounce.stop()
        self._chat_proxy.hide()
        self._chat_panel.show()
        self._resize_handle.show()
        self._chat_overlay.hide()
        self._chat_panel_width = CHAT_REST_WIDTH
        self._chat_overlay.setMinimumWidth(CHAT_REST_WIDTH)
        self._chat_overlay.setMaximumWidth(CHAT_MAX_WIDTH)

    def _add_chat_message(self, sender: str, message: str, timestamp: datetime | None = None) -> None:
        bubble = ChatBubble(sender, message, timestamp)
        max_width = self.chat_scroll.viewport().width() - 16
        if max_width > 0:
            bubble.setMaximumWidth(max_width)
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, bubble)
        try:
            self.task_service.repository.save_chat_message(sender, message)
        except Exception:
            pass
        QTimer.singleShot(50, lambda: self.chat_scroll.ensureWidgetVisible(bubble))

    def _load_chat_history(self) -> None:
        """Load chat history from database and display in the chat widget."""
        try:
            messages = self.task_service.repository.list_chat_history()
            max_width = max(self.chat_scroll.viewport().width() - 16, 160)
            for sender, message in messages:
                bubble = ChatBubble(sender, message)
                bubble.setMaximumWidth(max_width)
                self.chat_layout.insertWidget(self.chat_layout.count() - 1, bubble)
            QTimer.singleShot(50, self._scroll_chat_to_bottom)
        except Exception:
            pass
    
    def _scroll_chat_to_bottom(self) -> None:
        """Scroll chat to the bottom."""
        try:
            self.chat_scroll.stop_scrolling()
            self.chat_scroll.verticalScrollBar().setValue(
                self.chat_scroll.verticalScrollBar().maximum()
            )
        except Exception:
            pass

    def _clear_chat_history(self) -> None:
        """Clear all chat history from database and UI."""
        if message_dialog.confirm(
            self,
            "Hapus Riwayat Chat",
            "Apakah Anda yakin ingin menghapus semua riwayat chat?",
            yes="Ya, hapus",
            destructive=True,
        ):
            try:
                self.task_service.repository.clear_chat_history()
            except Exception:
                pass  # Silently fail if database is not writable
            # Clear UI - remove all widgets from layout
            while self.chat_layout.count() > 1:  # Keep the stretch at the end
                item = self.chat_layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            # Add welcome message
            self._add_chat_message(
                "AI",
                "Halo! Saya SmartPlanner Demo. Saya bisa menjawab pertanyaan sederhana tentang tugas, jadwal, dan status koneksi.",
            )

    def _use_chat_prompt(self, prompt: str) -> None:
        self.chat_input.setPlainText(prompt)
        self._send_chat_message()

    @property
    def ai_provider(self) -> GeminiProvider | OllamaProvider | None:
        """Provider serving the chat: Ollama while local LLM is on, else Gemini."""
        if self.local_llm_enabled:
            return self.ollama_provider
        return self.gemini_provider if self.gemini_provider.configured else None

    @property
    def ai_provider_name(self) -> str:
        if self.local_llm_enabled:
            return "Ollama"
        return "Gemini" if self.gemini_provider.configured else "AI"

    def _send_chat_message(self) -> None:
        question = self.chat_input.toPlainText().strip()
        if not question:
            return
        if self.chat_worker and self.chat_worker.isRunning():
            return
        self._add_chat_message("Anda", question)
        self.chat_input.clear()
        provider = self.ai_provider
        if provider is None:
            # Show typing indicator briefly for demo mode
            self.typing_indicator.show()
            self.chat_input.setEnabled(False)
            self.chat_send_button.setEnabled(False)
            QTimer.singleShot(800, lambda: self._show_demo_response(question))
            return
        # Show typing indicator while the provider thinks
        self.typing_indicator.show()
        self.chat_input.setEnabled(False)
        self.chat_send_button.setEnabled(False)
        prompt = context_prompt(question, self.context_builder)
        self._chat_awaiting_response = True
        self._local_idle_timer.stop()
        self.chat_worker = LLMWorker(
            provider,
            prompt,
            self.ai_provider_name,
            self,
            server=self.ollama_server if self.local_llm_enabled else None,
            local_still_wanted=lambda: self.local_llm_enabled,
        )
        self.chat_worker.finished_response.connect(
            self._chat_finished, Qt.ConnectionType.QueuedConnection
        )
        self.chat_worker.finished.connect(self._chat_thread_finished)
        self._chat_request_timer.start(
            LOCAL_CHAT_REQUEST_TIMEOUT_MS if self.local_llm_enabled else 45_000
        )
        self.chat_worker.start()

    def _end_local_activity(self) -> None:
        """Restart the idle countdown once an AI feature stops using the server."""
        if self.local_llm_enabled and self.ollama_server.owned:
            self._local_idle_timer.start(self.ollama_idle_minutes * 60_000)

    def _local_idle_elapsed(self) -> None:
        self.ollama_server.stop()
        self._ollama_status_text = "Server lokal dimatikan karena tidak dipakai"
        self._ollama_status_active = False
        self._apply_ai_provider_state()

    def _show_demo_response(self, question: str) -> None:
        """Show demo response after typing indicator animation."""
        self.typing_indicator.hide()
        self.chat_input.setEnabled(True)
        self.chat_send_button.setEnabled(True)
        self._add_chat_message("AI", self._demo_chat_response(question))

    def _chat_finished(self, response: str, success: bool) -> None:
        if not self._chat_awaiting_response:
            return
        self._chat_awaiting_response = False
        self._chat_request_timer.stop()
        self.typing_indicator.hide()
        self.chat_input.setEnabled(True)
        self.chat_send_button.setEnabled(True)
        if self.local_llm_enabled:
            if success:
                self._ollama_status_text = f"Server lokal aktif · {self.ollama_provider.model}"
                self._ollama_status_active = True
            else:
                self._ollama_status_text = (
                    "Server lain sedang jalan"
                    if response == FOREIGN_SERVER_MESSAGE
                    else "Server lokal tidak aktif"
                )
                self._ollama_status_active = False
                self.ollama_status_badge.setToolTip(response)
            self._apply_ai_provider_state()
            self._end_local_activity()
        self._add_chat_message(
            "AI",
            response if success else f"{self.ai_provider_name} gagal: {response}",
        )

    def _chat_request_timed_out(self) -> None:
        self._chat_finished(
            "waktu habis. Kirim ulang pertanyaanmu atau pilih model yang lebih ringan "
            "di Pengaturan." if self.local_llm_enabled else
            "waktu habis. Coba kirim ulang; periksa koneksi dan model Gemini.",
            False,
        )

    def _chat_thread_finished(self) -> None:
        worker = self.sender()
        if self.chat_worker is worker:
            self.chat_worker = None
            if self._chat_awaiting_response:
                self._chat_finished(
                    "koneksi terputus sebelum jawaban diterima.",
                    False,
                )
        if worker is not None:
            worker.deleteLater()

    def _demo_chat_response(self, question: str) -> str:
        """Answer common questions from the same local context used by Gemini."""
        normalized = question.lower()
        context = self.context_builder.build()
        tasks = self.task_service.list_tasks()
        if "status" in normalized and "tugas" in normalized:
            completed = sum(task.is_completed for task in tasks)
            return f"Mode demo: {completed} dari {len(tasks)} tugas selesai."
        if "terdekat" in normalized or "deadline" in normalized:
            due_tasks = [task for task in tasks if task.due_at and not task.is_completed]
            due_tasks.sort(key=lambda task: task.due_at)
            if not due_tasks:
                return "Mode demo: tidak ada tugas aktif dengan deadline yang tersedia."
            task = due_tasks[0]
            return f"Mode demo: tugas terdekat adalah '{task.title}' dengan deadline {format_due(task.due_at)[0]}."
        if "minggu" in normalized:
            entries = context["jadwal_mingguan"]
            return (
                "Mode demo: jadwal minggu ini: "
                + ", ".join(f"{entry['hari']} {entry['judul']} {entry['mulai']}" for entry in entries)
                if entries else "Mode demo: jadwal mingguan belum tersedia."
            )
        if "jadwal" in normalized or "hari ini" in normalized:
            entries = context["jadwal_hari_ini"]
            return (
                "Mode demo: hari ini " + ", ".join(
                    f"{entry['judul']} pukul {entry['mulai']}" for entry in entries
                )
                if entries else "Mode demo: jadwal hari ini belum tersedia."
            )
        if "tugas" in normalized:
            remaining = sum(not task.is_completed for task in tasks)
            return f"Mode demo: ada {remaining} tugas yang belum selesai dari {len(tasks)} total tugas."
        if "bangun" in normalized or "berangkat" in normalized:
            wake_label = self.wake_value.findChild(QLabel, 'metricValue')
            leave_label = self.leave_value.findChild(QLabel, 'metricValue')
            if not wake_label or not leave_label:
                return "Mode demo: rencana pagi belum tersedia. Buka halaman 'Hari ini' terlebih dahulu."
            return f"Mode demo: rencana pagi saat ini bangun {wake_label.text()} dan berangkat {leave_label.text()}."
        if "api" in normalized or "llm" in normalized or "terhubung" in normalized:
            return "Provider LLM belum terhubung. Respons ini berasal dari mode demo lokal, tanpa panggilan internet."
        return "Mode demo: coba tanyakan tentang tugas, jadwal hari ini, waktu bangun, atau status API."

    def _build_sidebar(self, page_names: tuple[str, ...]) -> QFrame:
        """The navigation column: brand, one glyph per page, today's summary, status."""
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(SIDEBAR_WIDTH)
        self._sidebar = sidebar
        self._sidebar_collapsed = False
        self._sidebar_animations: list[QPropertyAnimation] = []
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(14, 46, 14, 28)
        sidebar_layout.setSpacing(8)

        brand_header = ClickableSidebarHeader()
        brand_header.setObjectName("sidebarBrandHeader")
        brand_header.setCursor(Qt.CursorShape.PointingHandCursor)
        brand_header.setToolTip("Klik untuk menyembunyikan menu")
        brand_row = QHBoxLayout(brand_header)
        brand_row.setContentsMargins(2, 0, 2, 0)
        brand_row.setSpacing(11)
        mark = QLabel()
        mark.setFixedSize(36, 36)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        theme.paint_brand(mark, str(Path(__file__).resolve().parents[2] / "assets" / "nudo-mark.svg"), 30)
        brand_text_widget = QWidget()
        brand_text_widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        brand_text = QVBoxLayout(brand_text_widget)
        brand_text.setContentsMargins(0, 0, 0, 0)
        brand_text.setSpacing(0)
        brand = QLabel("Nudo")
        brand.setObjectName("brand")
        brand.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        tagline = QLabel("Get things done, smarter")
        tagline.setObjectName("sidebarMuted")
        tagline.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        brand_text.addWidget(brand)
        brand_text.addWidget(tagline)
        brand_row.addWidget(mark, 0, Qt.AlignmentFlag.AlignVCenter)
        brand_row.addWidget(brand_text_widget, 1)
        brand_header.clicked.connect(self._toggle_sidebar)
        self._brand_header = brand_header
        self._brand_layout = brand_row
        sidebar_layout.addWidget(brand_header)
        sidebar_layout.addSpacing(45)

        nav_label = QLabel("WORKSPACE")
        nav_label.setObjectName("sidebarNavLabel")
        sidebar_layout.addWidget(nav_label)

        self.nav_buttons: list[QPushButton] = []
        # Settings is not a working view: its button lives in the status chip's
        # right corner, so the rail only lists the pages one works in.
        for name, glyph in list(zip(page_names, NAV_GLYPHS))[:-1]:
            button = QPushButton(name)
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.setProperty("glyph", glyph)
            button.setProperty("pageName", name)
            button.setToolTip(name)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            sidebar_layout.addWidget(button)
            self.nav_buttons.append(button)
        theme.remember(sidebar, _paint_nav_icons)
        sidebar_layout.addSpacing(16)
        sidebar_layout.addStretch()

        # The footer sits a step inside the nav rail, which runs closer to the
        # panel's edge, so the two columns of information do not read as one.
        footer = QWidget()
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(7, 0, 7, 0)
        footer_layout.setSpacing(16)
        footer_layout.addWidget(self._sidebar_summary_card())
        footer_layout.addWidget(self._sidebar_status_chip())
        sidebar_layout.addWidget(footer)

        self._sidebar_rail_hidden = [brand_text_widget, nav_label, footer]
        return sidebar

    def _sidebar_summary_card(self) -> QFrame:
        """Today's completion rate: one ratio and the bar that matches it."""
        card = QFrame()
        card.setObjectName("sidebarCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 15, 14, 15)
        layout.setSpacing(8)
        caption = QLabel("Hari ini")
        caption.setObjectName("sidebarCaption")
        self.sidebar_stat = QLabel("– <small>tugas selesai</small>")
        self.sidebar_stat.setObjectName("sidebarStat")
        self.sidebar_stat.setTextFormat(Qt.TextFormat.RichText)
        self.sidebar_stat.setWordWrap(True)
        self.sidebar_progress = QProgressBar()
        self.sidebar_progress.setObjectName("sidebarProgressBar")
        self.sidebar_progress.setFixedHeight(6)
        self.sidebar_progress.setTextVisible(False)
        self.sidebar_progress.setRange(0, 100)
        self.sidebar_progress.setValue(0)
        layout.addWidget(caption)
        layout.addWidget(self.sidebar_stat)
        layout.addWidget(self.sidebar_progress)
        return card

    def _sidebar_status_chip(self) -> QWidget:
        """The provider state laid straight on the panel at its full width.

        A content-width pill left the column reading as three different widths,
        and the state is the one line here the user scans rather than reads.
        The settings gear rides in its right corner, icon only.
        """
        self.sidebar_status = self._status_badge("Mode demo", False)
        self.settings_button = QPushButton()
        self.settings_button.setObjectName("sidebarSettings")
        self.settings_button.setCheckable(True)
        self.settings_button.setFixedSize(24, 24)
        self.settings_button.setIconSize(QSize(NAV_ICON_SIZE, NAV_ICON_SIZE))
        self.settings_button.setToolTip("Pengaturan")
        self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_button.clicked.connect(lambda: self._select_page(len(self.nav_buttons)))
        theme.remember(self.settings_button, _paint_settings_icon)
        _paint_settings_icon(self.settings_button)
        self.sidebar_status.layout().addWidget(
            self.settings_button, 0, Qt.AlignmentFlag.AlignVCenter
        )
        return self.sidebar_status

    def _toggle_sidebar(self) -> None:
        self._set_sidebar_collapsed(not self._sidebar_collapsed)

    def _set_sidebar_collapsed(self, collapsed: bool) -> None:
        """Fold the column to an icon rail, or open it back to full width."""
        self._sidebar_collapsed = collapsed
        sidebar = self._sidebar
        target = SIDEBAR_RAIL_WIDTH if collapsed else SIDEBAR_WIDTH
        for widget in self._sidebar_rail_hidden:
            widget.setVisible(not collapsed)
        # The chip hides with the footer, so the gear moves to the rail's foot
        # instead of disappearing with it.
        if collapsed:
            sidebar.layout().addWidget(self.settings_button, 0, Qt.AlignmentFlag.AlignHCenter)
        else:
            self.sidebar_status.layout().addWidget(
                self.settings_button, 0, Qt.AlignmentFlag.AlignVCenter
            )
        for button in self.nav_buttons:
            button.setText("" if collapsed else str(button.property("pageName")))
        # The rail keeps the mark and gives its whole width to it.
        self._brand_layout.setAlignment(
            Qt.AlignmentFlag.AlignCenter
            if collapsed
            else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self._brand_header.setToolTip(
            "Klik untuk menampilkan menu" if collapsed else "Klik untuk menyembunyikan menu"
        )
        sidebar.setProperty(SIDEBAR_RAIL_PROPERTY, collapsed)
        _paint_nav_icons(sidebar)
        for widget in (sidebar, *self.nav_buttons):
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        self._animate_sidebar_width(sidebar.width(), target)

    def _animate_sidebar_width(self, start: int, target: int) -> None:
        """Qt honours both bounds, so a width animation has to drive them together."""
        self._sidebar_animations.clear()
        for bound in (b"minimumWidth", b"maximumWidth"):
            animation = QPropertyAnimation(self._sidebar, bound, self._sidebar)
            animation.setDuration(160)
            animation.setStartValue(start)
            animation.setEndValue(target)
            animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
            self._sidebar_animations.append(animation)
            animation.start()

    def _sidebar_status_text(self) -> tuple[str, bool]:
        """Which AI provider actually answers the chat, phrased for the sidebar chip."""
        if self.local_llm_enabled:
            return "Ollama lokal aktif", True
        if self.gemini_provider.configured:
            return "Gemini aktif", True
        return "Mode demo lokal", False

    def _last_sync_label(self) -> str:
        """How long ago the OLU feed last ran, for the sidebar note and the task subtitle."""
        if not self.sync_service:
            return "Belum dikonfigurasi"
        try:
            last_sync = self.task_service.repository.get_last_sync_time()
        except Exception:
            return "-"
        if not last_sync:
            return "Belum pernah"
        seconds = (datetime.now(JAKARTA) - last_sync).total_seconds()
        if seconds < 60:
            return "Baru saja"
        if seconds < 3600:
            return f"{int(seconds // 60)} menit yang lalu"
        if seconds < 86400:
            return f"{int(seconds // 3600)} jam yang lalu"
        return f"{int(seconds // 86400)} hari yang lalu"

    def _refresh_sidebar(self) -> None:
        """Today's numbers and the provider state, kept in step with whatever changed."""
        if not hasattr(self, "sidebar_stat"):
            return
        tasks = self.task_service.list_tasks()
        total = len(tasks)
        done = sum(1 for task in tasks if task.is_completed)
        self.sidebar_stat.setText(
            f"{done}/{total} <small>tugas selesai</small>"
            if total
            else "0 <small>tugas tersimpan</small>"
        )
        self.sidebar_progress.setValue(int(done / total * 100) if total else 0)
        status_text, status_active = self._sidebar_status_text()
        self._set_badge(self.sidebar_status, status_text, status_active)

    def _today_page(self) -> QWidget:
        self._today_date_label = QLabel(self._today_date_text())
        self._today_date_label.setObjectName("todayDate")
        page, layout = self._page_shell("Hari ini", self._today_date_label)

        # Plan card centred on its own row; the three detail cards share one row
        # below, laid out by direction so they can stack when narrow.
        top_row = QHBoxLayout()
        top_row.setSpacing(theme.SPACING["s_gap"])
        top_row.setContentsMargins(0, 0, 0, 0)

        cols = QHBoxLayout()
        self._today_cols = cols
        self._today_stacked = False
        # Measured while side by side, because task titles decide it at runtime.
        self._today_pair_width = 0
        cols.setSpacing(theme.SPACING["s_gap"])
        cols.setContentsMargins(0, 0, 0, 0)

        # --- Rencana Pagi Card ---
        morning_card = QFrame()
        morning_card.setObjectName("todayCard")
        theme.elevate(morning_card)
        morning_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        morning_layout = QVBoxLayout(morning_card)
        morning_layout.setContentsMargins(*CARD_MARGINS)
        morning_layout.setSpacing(theme.SPACING["s_inner"])

        heading, self.morning_plan_title = self._today_heading("RENCANA PAGI", "sun-cloud.svg")
        morning_layout.addLayout(heading)

        # Big metrics row
        big_row = QHBoxLayout()
        big_row.setSpacing(40)
        self.wake_value = self._big_metric("05:40", "Bangun")
        self.leave_value = self._big_metric("06:45", "Berangkat")
        self.start_value = self._big_metric("08:00", "Acara mulai")
        big_row.addWidget(self.wake_value)
        big_row.addWidget(self.leave_value)
        big_row.addWidget(self.start_value)
        big_row.addStretch()
        morning_layout.addLayout(big_row)

        # Status pill
        self.plan_pill = PlanPill("Bangun dalam 2 jam 15 menit")
        morning_layout.addWidget(self.plan_pill)

        # Timeline bars
        self.timeline_bars = self._timeline_bars()
        self.timeline_bars_layout = morning_layout
        morning_layout.addWidget(self.timeline_bars)

        # Moda transportasi segmented buttons
        moda_row = QHBoxLayout()
        moda_row.setSpacing(6)
        moda_info = QLabel("Moda:")
        moda_info.setObjectName("todayInfo")
        moda_row.addWidget(moda_info)
        moda_seg = QFrame()
        moda_seg.setObjectName("todaySeg")
        moda_seg_layout = QHBoxLayout(moda_seg)
        moda_seg_layout.setContentsMargins(3, 3, 3, 3)
        moda_seg_layout.setSpacing(0)
        self.moda_buttons = []
        for mode_key, mode_label in MODE_LABELS.items():
            btn = QPushButton(mode_label)
            btn.setObjectName("todaySegBtn")
            btn.setCheckable(True)
            btn.setAutoExclusive(True)
            btn.setChecked(mode_key == planner_mode_key(self.transport_mode))
            btn.clicked.connect(self._on_moda_changed)
            self.moda_buttons.append(btn)
            moda_seg_layout.addWidget(btn)
        moda_row.addWidget(moda_seg, 1)
        moda_row.addStretch()
        morning_layout.addLayout(moda_row)

        # Info text
        self.plan_info = QLabel("Total 105 menit dari bangun sampai acara · Moda Motor (via HERE) · Tiba 07:45 · Estimasi diperbarui 06:00 (terjadwal)")
        self.plan_info.setObjectName("todayInfo")
        self.plan_info.setWordWrap(True)
        morning_layout.addWidget(self.plan_info)

        # Divider line
        morning_layout.addSpacing(theme.SPACING["s_inner"])
        divider = QFrame()
        divider.setObjectName("todayDivider")
        divider.setFixedHeight(1)
        morning_layout.addWidget(divider)

        footer_inner = QHBoxLayout()
        footer_inner.setSpacing(theme.SPACING["s_block"])

        # Reminder switches
        self.reminder_wake = self._toggle_switch("Ingatkan bangun", "05:40")
        self.reminder_leave = self._toggle_switch("Ingatkan berangkat", "06:45")
        footer_inner.addWidget(self.reminder_wake)
        footer_inner.addWidget(self.reminder_leave)
        footer_inner.addStretch()

        # Refresh button
        self.refresh_travel_button = QPushButton()
        self.refresh_travel_button.setObjectName("todayRefreshBtn")
        self.refresh_travel_button.setMinimumWidth(160)
        refresh_icon_lbl = QLabel("⟳  Perbarui estimasi")
        refresh_icon_lbl.setObjectName("todayRefreshText")
        refresh_icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        refresh_layout = QHBoxLayout(self.refresh_travel_button)
        refresh_layout.setContentsMargins(0, 0, 0, 0)
        refresh_layout.addWidget(refresh_icon_lbl)
        # The button is the only widget on this row that grows to fit a message.
        self.refresh_text_label = refresh_icon_lbl
        self._refresh_default_text = refresh_icon_lbl.text()
        self.refresh_travel_button.setToolTip("Perbarui estimasi waktu perjalanan")
        self.refresh_travel_button.clicked.connect(self._manual_refresh)
        footer_inner.addWidget(self.refresh_travel_button)

        morning_layout.addLayout(footer_inner)
        top_row.addStretch(1)
        top_row.addWidget(morning_card, 4)
        top_row.addStretch(1)

        # --- Jadwal Hari Ini Card ---
        sched_card = QFrame()
        sched_card.setObjectName("todayCard")
        theme.elevate(sched_card)
        sched_card.setMinimumWidth(TODAY_COL_MIN_WIDTH)
        sched_layout = QVBoxLayout(sched_card)
        sched_layout.setContentsMargins(*CARD_MARGINS)
        sched_layout.setSpacing(theme.SPACING["s_inner"])

        sched_heading, _ = self._today_heading("JADWAL HARI INI")
        sched_layout.addLayout(sched_heading)

        # Schedule rows
        self.schedule_rows_container = QVBoxLayout()
        self.schedule_rows_container.setSpacing(theme.SPACING["s_inline"])
        self.schedule_rows_container.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._free_slot_minutes = 0
        # The row rebuild below needs a sane length before the card exists.
        self._suggestion_slot_minutes = DEFAULT_SUGGESTION_SLOT_MINUTES
        sched_holder = _TodayCardHolder()
        sched_holder.setLayout(self.schedule_rows_container)
        sched_scroll = self._today_card_scroll()
        sched_scroll.setWidget(sched_holder)
        sched_layout.addWidget(sched_scroll, 1)
        self._rebuild_today_schedule_rows()
        cols.addWidget(sched_card, 1)

        # --- Saran Aktivitas Card ---
        sug_card = QFrame()
        sug_card.setObjectName("todayCard")
        theme.elevate(sug_card)
        sug_card.setMinimumWidth(TODAY_COL_MIN_WIDTH)
        sug_layout = QVBoxLayout(sug_card)
        sug_layout.setContentsMargins(*CARD_MARGINS)
        sug_layout.setSpacing(theme.SPACING["s_inner"])

        sug_heading, _ = self._today_heading("SARAN AKTIVITAS", "magic-wand-2.svg")
        sug_layout.addLayout(sug_heading)

        # Suggestions list
        self.suggestions_container = QVBoxLayout()
        self.suggestions_container.setSpacing(theme.SPACING["s_inline"])
        self.suggestions_container.setContentsMargins(0, 0, 0, 0)
        self.suggestions_container.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._suggestion_items = []
        self._suggestion_fit_info = None
        self._suggestion_skeleton: QFrame | None = None
        self._skeleton_bars: list[QFrame] = []
        self._skeleton_timer: QTimer | None = None
        self._skeleton_lit = False
        self._suggestion_titles: set[str] = set()
        self._suggestion_other_button = None
        initial_recommendations = fallback_recommendations(
            self.task_service.list_tasks(), self._suggestion_slot_minutes
        )
        self._render_suggestions(initial_recommendations, "Saran adaptif dari tugas dan waktu luang")
        sug_holder = _TodayCardHolder()
        sug_holder.setLayout(self.suggestions_container)
        sug_scroll = self._today_card_scroll()
        sug_scroll.setWidget(sug_holder)
        sug_layout.addWidget(sug_scroll, 1)

        # Fit info
        fit_row = QHBoxLayout()
        fit_row.setSpacing(8)
        fit_info = QLabel()
        fit_info.setObjectName("todayInfo")
        fit_info.setWordWrap(True)
        self._suggestion_fit_info = fit_info
        total_initial = sum(item.duration_minutes for item in initial_recommendations)
        fit_info.setText(f"Total {total_initial} menit · Saran adaptif dari tugas dan waktu luang")
        fit_row.addWidget(fit_info)
        fit_row.addStretch()
        sug_layout.addLayout(fit_row)

        # Progress bar
        sug_bar = QFrame()
        sug_bar.setObjectName("todayBarTrack")
        sug_bar_layout = QHBoxLayout(sug_bar)
        sug_bar_layout.setContentsMargins(0, 0, 0, 0)
        sug_fill = QFrame()
        sug_fill.setObjectName("todayBarFill")
        sug_bar_layout.addWidget(sug_fill)
        sug_layout.addWidget(sug_bar)

        # A hairline keeps the actions from reading as one more suggestion.
        sug_divider = QFrame()
        sug_divider.setObjectName("todayDivider")
        sug_divider.setFixedHeight(1)
        sug_layout.addWidget(sug_divider)

        # Action buttons
        sug_btn_row = QHBoxLayout()
        sug_btn_row.setSpacing(theme.SPACING["s_block"])
        other_btn = QPushButton()
        other_btn.setObjectName("todayRefreshBtn")
        other_layout = QHBoxLayout(other_btn)
        other_layout.setContentsMargins(0, 0, 0, 0)
        other_layout.setSpacing(theme.SPACING["s_inline"])
        # A button sizes itself to its own text, and its text is empty: without
        # this the glyph and label it carries get cut at that width.
        other_layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        other_layout.addWidget(
            _svg_glyph("arrow-reload-horizontal-2.svg", "${accent}", 14),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        other_icon = QLabel("Saran lain")
        other_icon.setObjectName("todayRefreshText")
        other_layout.addWidget(other_icon)
        sug_btn_row.addWidget(other_btn)
        # clicked(bool) would land on the first parameter, so the rotation flag is
        # bound here instead of relying on that.
        other_btn.clicked.connect(lambda: self._request_ai_recommendations(rotate=True))
        self._suggestion_other_button = other_btn
        sug_btn_row.addStretch()
        sug_layout.addLayout(sug_btn_row)
        cols.addWidget(sug_card, 1)

        # --- TO DO LIST card ---
        self.todo_card = TodoCard(
            self.task_service,
            self.todo_repository,
            make_scroll=self._today_card_scroll,
            holder_class=_TodayCardHolder,
            min_width=TODAY_COL_MIN_WIDTH,
            on_toggle_task=self._toggle_task,
            on_open_tasks=lambda: self._select_page(2),
        )
        cols.addWidget(self.todo_card, 1)

        # Plan centred on top, the three detail cards fill the row below.
        layout.addLayout(top_row)
        layout.addLayout(cols, 1)

        # The columns stack when the viewport cannot hold the pair side by
        # side -- the chat dock takes exactly that much room away.
        scroll = page.findChild(QScrollArea)
        self._today_viewport = scroll.viewport() if scroll else None
        self._today_content = scroll.widget() if scroll else None
        if self._today_viewport is not None:
            self._today_viewport.installEventFilter(self)
        self._fit_today_columns()
        return page

    def _load_schedule(self) -> list[ScheduleEntry]:
        """Load the schedule beside the active database, not beside the launch directory."""
        if self._schedule_file.exists():
            try:
                with self._schedule_file.open("r", encoding="utf-8") as file:
                    data = json.load(file)
                if not isinstance(data, list):
                    raise ValueError("Isi file bukan daftar acara.")
                return [
                    ScheduleEntry(
                        day=item.get("day", "Senin"),
                        title=item.get("title", ""),
                        start=int(item.get("start", 480)),
                        end=int(item.get("end", 580)),
                        location=item.get("location", ""),
                        kind=item.get("kind", "Kuliah"),
                        id=item.get("id", f"{item.get('day')}_{item.get('start')}_{item.get('title')}"),
                    )
                    for item in data
                ]
            except Exception as exc:
                self._schedule_load_warning = (
                    f"Jadwal tersimpan tidak dapat dibaca: {exc}\n"
                    "Aplikasi sementara menampilkan jadwal bawaan; file asli tidak ditimpa."
                )
        return [
            ScheduleEntry(e.day, e.title, e.start, e.end, e.location, e.kind, id=f"{e.day}_{e.start}_{e.title}")
            for e in SCHEDULE
        ]

    def _save_schedule(self) -> None:
        """Write the complete schedule atomically beside the active database."""
        data = [
            {
                "day": e.day,
                "title": e.title,
                "start": e.start,
                "end": e.end,
                "location": e.location,
                "kind": e.kind,
                "id": getattr(e, "id", f"{e.day}_{e.start}_{e.title}"),
            }
            for e in self.schedule
        ]
        self._schedule_file.parent.mkdir(parents=True, exist_ok=True)
        temporary_file = self._schedule_file.with_name(self._schedule_file.name + ".tmp")
        try:
            temporary_file.write_text(
                json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            temporary_file.replace(self._schedule_file)
        except OSError:
            try:
                temporary_file.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def _show_schedule_load_warning(self) -> None:
        if self._schedule_load_warning:
            message_dialog.warn(self, "Jadwal tidak dapat dibaca", self._schedule_load_warning)

    def _on_schedule_changed(self) -> None:
        """Persist and recalculate every view from the same schedule snapshot."""
        try:
            self._save_schedule()
        except OSError as exc:
            message_dialog.warn(
                self,
                "Jadwal belum tersimpan",
                f"Perubahan hanya tersimpan selama aplikasi ini terbuka.\n{exc}",
            )
        self._plan_generation += 1
        self._current_plans = []
        self.context_builder = AppContextBuilder(
            self.task_service, tuple(self.schedule), travel=self._resolve_travel_minutes
        )
        self._load_cached_plan()
        self._refresh_plan()

    def _check_event_conflicts(self, day: str, start: int, end: int, exclude_id: str = "") -> list[ScheduleEntry]:
        """Return list of existing events that overlap with the specified day & time range."""
        conflicts = []
        for e in self.schedule:
            if exclude_id and getattr(e, "id", "") == exclude_id:
                continue
            if e.day == day:
                # Overlap condition: max(start, e.start) < min(end, e.end)
                if max(start, e.start) < min(end, e.end):
                    conflicts.append(e)
        return conflicts

    def _open_add_event_dialog(self, default_day: str = "Senin") -> None:
        """Open modal dialog to add a new schedule event."""
        from app.ui.schedule_dialog import ScheduleEventDialog
        dialog = ScheduleEventDialog(
            parent=self,
            default_day=default_day,
            conflict_checker=self._check_event_conflicts,
            location_repo=getattr(self, "location_repo", None),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.get_data()
            new_id = f"{data['day']}_{data['start']}_{data['title']}_{uuid.uuid4().hex[:4]}"
            entry = ScheduleEntry(
                day=data["day"],
                title=data["title"],
                start=data["start"],
                end=data["end"],
                location=data["location"],
                kind=data["kind"],
                id=new_id,
            )
            self.schedule.append(entry)
            self._on_schedule_changed()

    def _open_edit_event_dialog(self, entry: ScheduleEntry) -> None:
        """Open modal dialog to edit an existing schedule event."""
        from app.ui.schedule_dialog import ScheduleEventDialog
        dialog = ScheduleEventDialog(
            parent=self,
            event=entry,
            default_day=entry.day,
            conflict_checker=self._check_event_conflicts,
            location_repo=getattr(self, "location_repo", None),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if dialog.deleted:
                self._delete_schedule_event(entry)
            else:
                data = dialog.get_data()
                updated = ScheduleEntry(
                    day=data["day"],
                    title=data["title"],
                    start=data["start"],
                    end=data["end"],
                    location=data["location"],
                    kind=data["kind"],
                    id=getattr(entry, "id", f"{data['day']}_{data['start']}_{data['title']}"),
                )
                self._update_schedule_event(entry, updated)

    def _delete_schedule_event(self, entry: ScheduleEntry) -> None:
        """Delete an event from the schedule."""
        self.schedule = [
            e for e in self.schedule
            if e != entry and getattr(e, "id", "") != getattr(entry, "id", "")
        ]
        self._on_schedule_changed()

    def _update_schedule_event(self, old_entry: ScheduleEntry, new_entry: ScheduleEntry) -> None:
        """Replace an old event with an updated event in the schedule."""
        updated_list = []
        replaced = False
        for e in self.schedule:
            if e == old_entry or (getattr(e, "id", "") and getattr(e, "id", "") == getattr(old_entry, "id", "")):
                updated_list.append(new_entry)
                replaced = True
            else:
                updated_list.append(e)
        if not replaced:
            updated_list.append(new_entry)
        self.schedule = updated_list
        self._on_schedule_changed()

    def _open_import_schedule_dialog(self) -> None:
        """Open dialog to import schedule from text or iCal file."""
        from app.ui.schedule_dialog import ImportScheduleDialog, campus_default_location
        dialog = ImportScheduleDialog(
            parent=self,
            location_repo=getattr(self, "location_repo", None),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            parsed = dialog.parsed_entries
            if not parsed:
                return
            new_entries = [
                ScheduleEntry(
                    day=item["day"],
                    title=item["title"],
                    start=item["start"],
                    end=item["end"],
                    location=(
                        dialog.selected_import_location
                        if dialog.selected_import_location
                        else item.get("location", "")
                        or campus_default_location(
                            getattr(self, "location_repo", None),
                            item.get("kind", "Kuliah"),
                        )
                    ),
                    kind=item.get("kind", "Kuliah"),
                    id=f"{item['day']}_{item['start']}_{item['title']}_{uuid.uuid4().hex[:4]}",
                )
                for item in parsed
            ]
            if dialog.replace_all:
                self.schedule = new_entries
            else:
                self.schedule.extend(new_entries)
            self._on_schedule_changed()

    def _reset_default_schedule(self) -> None:
        """Reset the schedule back to built-in demo schedule."""
        self.schedule = [
            ScheduleEntry(e.day, e.title, e.start, e.end, e.location, e.kind, id=f"{e.day}_{e.start}_{e.title}")
            for e in SCHEDULE
        ]
        self._on_schedule_changed()

    def _weekly_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(*PAGE_MARGINS)
        layout.setSpacing(theme.SPACING["s_gap"])

        # Header band: title on the left, the view switch and the action buttons in
        # the corner, and the week's meta line on the line below them.
        header_band, header_row = _header_band("Jadwal mingguan")

        # Segmented buttons: Ringkasan / Kalender
        seg_frame = QFrame()
        seg_frame.setObjectName("weeklySegGroup")
        seg_layout = QHBoxLayout(seg_frame)
        seg_layout.setContentsMargins(0, 0, 0, 0)
        seg_layout.setSpacing(2)

        self.weekly_seg_summary = QPushButton("Ringkasan")
        self.weekly_seg_summary.setObjectName("weeklySeg")
        self.weekly_seg_summary.setCheckable(True)
        self.weekly_seg_summary.setChecked(True)
        self.weekly_seg_summary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.weekly_seg_summary.setFixedSize(100, 32)
        seg_layout.addWidget(self.weekly_seg_summary)

        self.weekly_seg_calendar = QPushButton("Kalender")
        self.weekly_seg_calendar.setObjectName("weeklySeg")
        self.weekly_seg_calendar.setCheckable(True)
        self.weekly_seg_calendar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.weekly_seg_calendar.setFixedSize(100, 32)
        seg_layout.addWidget(self.weekly_seg_calendar)

        # Anchored to the title line: a groove stretched to the row's full height
        # leaves its 32px thumb floating inside a tall empty pill.
        _add_corner(header_row, seg_frame)

        # Action buttons: each glyph takes the colour its own button chrome asks
        # for, so the SVG follows the theme instead of carrying a baked-in hex.
        self.weekly_import_btn = _svg_button("arrow-down-2.svg", "${accent}")
        self.weekly_import_btn.setToolTip("Impor jadwal dari teks atau file .ics")
        self.weekly_import_btn.clicked.connect(self._open_import_schedule_dialog)
        _add_corner(header_row, self.weekly_import_btn)

        self.weekly_add_btn = _svg_button("add-1.svg", "${ink}", primary=True)
        self.weekly_add_btn.setToolTip("Tambah acara baru ke jadwal")
        self.weekly_add_btn.clicked.connect(lambda: self._open_add_event_dialog())
        _add_corner(header_row, self.weekly_add_btn)

        weekly_chat_btn = _svg_button("chat-bubble-typing-oval.svg", "${accent}")
        weekly_chat_btn.setToolTip("Buka/tutup chat AI")
        weekly_chat_btn.clicked.connect(self._toggle_chat)
        _add_corner(header_row, weekly_chat_btn)

        layout.addLayout(header_band)

        # Subtitle under the title: week range, mode, prep, buffer
        info_frame = QFrame()
        info_frame.setObjectName("weeklyInfoBar")
        info_bar = QHBoxLayout(info_frame)
        info_bar.setContentsMargins(0, 0, 0, 0)
        info_bar.setSpacing(theme.SPACING["s_inline"])

        now = datetime.now(JAKARTA)
        week_start = now - timedelta(days=now.weekday())  # Monday
        week_end = week_start + timedelta(days=6)  # Sunday
        week_text = format_week_range(week_start, week_end)

        info_label = QLabel(week_text)
        info_label.setObjectName("weeklyInfo")
        info_bar.addWidget(info_label)

        info_sep = QLabel("•")
        info_sep.setObjectName("weeklyInfo")
        info_bar.addWidget(info_sep)

        mode_label = QLabel(f"Moda {self.transport_mode}")
        mode_label.setObjectName("weeklyInfo")
        info_bar.addWidget(mode_label)

        info_sep2 = QLabel("•")
        info_sep2.setObjectName("weeklyInfo")
        info_bar.addWidget(info_sep2)

        prep_label = QLabel(f"bersiap {self.prep_minutes} mnt")
        prep_label.setObjectName("weeklyInfo")
        info_bar.addWidget(prep_label)

        info_sep3 = QLabel("•")
        info_sep3.setObjectName("weeklyInfo")
        info_bar.addWidget(info_sep3)

        buf_label = QLabel(f"buffer {self.travel_buffer} mnt")
        buf_label.setObjectName("weeklyInfo")
        info_bar.addWidget(buf_label)

        info_sep4 = QLabel("•")
        info_sep4.setObjectName("weeklyInfo")
        info_bar.addWidget(info_sep4)

        settings_link = QPushButton("▸ ubah di Pengaturan")
        settings_link.setObjectName("weeklyLink")
        settings_link.setCursor(Qt.CursorShape.PointingHandCursor)
        settings_link.clicked.connect(lambda: self._select_page(5))  # Settings page
        info_bar.addWidget(settings_link)

        info_bar.addStretch()
        header_band.addWidget(info_frame)

        # Stats cards row
        stats_row = QHBoxLayout()
        stats_row.setSpacing(theme.SPACING["s_gap"])

        # Card 1: Bangun paling pagi
        self.weekly_wake_card = QFrame()
        self.weekly_wake_card.setObjectName("weeklyStatCard")
        theme.elevate(self.weekly_wake_card)
        w_layout = QVBoxLayout(self.weekly_wake_card)
        w_layout.setContentsMargins(theme.SPACING["s_block"], theme.SPACING["s_inner"], theme.SPACING["s_block"], theme.SPACING["s_inner"])
        w_layout.setSpacing(theme.SPACING["s_inline"])
        w_title = QLabel("BANGUN PALING PAGI")
        w_title.setObjectName("weeklyStatLabel")
        w_layout.addWidget(w_title)
        self.weekly_wake_value = QLabel("--:--")
        self.weekly_wake_value.setObjectName("weeklyStatValue")
        w_layout.addWidget(self.weekly_wake_value)
        self.weekly_wake_day = QLabel("")
        self.weekly_wake_day.setObjectName("weeklyStatSub")
        w_layout.addWidget(self.weekly_wake_day)
        stats_row.addWidget(self.weekly_wake_card, 1)

        # Card 2: Jam kuliah pekan ini
        self.weekly_hours_card = QFrame()
        self.weekly_hours_card.setObjectName("weeklyStatCard")
        theme.elevate(self.weekly_hours_card)
        h_layout = QVBoxLayout(self.weekly_hours_card)
        h_layout.setContentsMargins(theme.SPACING["s_block"], theme.SPACING["s_inner"], theme.SPACING["s_block"], theme.SPACING["s_inner"])
        h_layout.setSpacing(theme.SPACING["s_inline"])
        h_title = QLabel("JAM KULIAH PEKAN INI")
        h_title.setObjectName("weeklyStatLabel")
        h_layout.addWidget(h_title)
        self.weekly_hours_value = QLabel("0 jam · 0 sesi")
        self.weekly_hours_value.setObjectName("weeklyStatValue")
        h_layout.addWidget(self.weekly_hours_value)
        self.weekly_hours_sub = QLabel("0 hari aktif")
        self.weekly_hours_sub.setObjectName("weeklyStatSub")
        h_layout.addWidget(self.weekly_hours_sub)
        stats_row.addWidget(self.weekly_hours_card, 1)

        # Card 3: Hari tersibuk
        self.weekly_busy_card = QFrame()
        self.weekly_busy_card.setObjectName("weeklyStatCard")
        theme.elevate(self.weekly_busy_card)
        b_layout = QVBoxLayout(self.weekly_busy_card)
        b_layout.setContentsMargins(theme.SPACING["s_block"], theme.SPACING["s_inner"], theme.SPACING["s_block"], theme.SPACING["s_inner"])
        b_layout.setSpacing(theme.SPACING["s_inline"])
        b_title = QLabel("HARI TERSIBUK")
        b_title.setObjectName("weeklyStatLabel")
        b_layout.addWidget(b_title)
        self.weekly_busy_value = QLabel("Belum ada")
        self.weekly_busy_value.setObjectName("weeklyStatValue")
        b_layout.addWidget(self.weekly_busy_value)
        self.weekly_busy_detail = QLabel("0 sesi")
        self.weekly_busy_detail.setObjectName("weeklyStatSub")
        b_layout.addWidget(self.weekly_busy_detail)
        stats_row.addWidget(self.weekly_busy_card, 1)

        layout.addLayout(stats_row)

        # Container for the two views (Ringkasan / Kalender)
        self.weekly_views = QStackedWidget()
        self.weekly_views.setObjectName("weeklyViews")

        # === VIEW 1: Ringkasan (Summary table) ===
        summary_widget = QWidget()
        summary_widget_layout = QVBoxLayout(summary_widget)
        summary_widget_layout.setContentsMargins(0, 0, 0, 0)
        summary_widget_layout.setSpacing(0)

        summary_card = QFrame()
        summary_card.setObjectName("weeklySummaryWrap")
        summary_main_layout = QVBoxLayout(summary_card)
        summary_main_layout.setContentsMargins(theme.SPACING["s_block"], theme.SPACING["s_inner"], theme.SPACING["s_block"], theme.SPACING["s_inner"])
        summary_main_layout.setSpacing(theme.SPACING["s_inline"])

        card_header = QLabel("RINGKASAN MINGGU")
        card_header.setObjectName("weeklyCardHeading")
        summary_main_layout.addWidget(card_header)

        table_header = self._weekly_table_header()
        summary_main_layout.addWidget(table_header)

        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setObjectName("weeklyScroll")
        self.weekly_rows_container = QWidget()
        self.weekly_rows_layout = QVBoxLayout(self.weekly_rows_container)
        self.weekly_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.weekly_rows_layout.setSpacing(theme.SPACING["s_inline"])
        scroll.setWidget(self.weekly_rows_container)
        summary_main_layout.addWidget(scroll, 1)

        summary_widget_layout.addWidget(summary_card)

        self.weekly_views.addWidget(summary_widget)

        # === VIEW 2: Kalender (Timeline calendar) ===
        calendar_widget = self._weekly_calendar_view()
        self.weekly_views.addWidget(calendar_widget)

        layout.addWidget(self.weekly_views, 1)

        # Connect segmented buttons
        self.weekly_seg_summary.clicked.connect(lambda: self._switch_weekly_view(0))
        self.weekly_seg_calendar.clicked.connect(lambda: self._switch_weekly_view(1))

        # Store references for refresh
        self.weekly_info_label = info_label
        self.weekly_mode_label = mode_label
        self.weekly_prep_label = prep_label
        self.weekly_buf_label = buf_label
        self.weekly_open_day = None  # Track expanded day

        return page

    def _switch_weekly_view(self, index: int) -> None:
        """Switch between Ringkasan and Kalender views."""
        self.weekly_views.setCurrentIndex(index)
        self.weekly_seg_summary.setChecked(index == 0)
        self.weekly_seg_calendar.setChecked(index == 1)
        if index == 1 and hasattr(self, "weekly_cal_layout") and self.weekly_cal_layout.count() == 0:
            self._refresh_weekly_calendar()

    def _weekly_calendar_view(self) -> QWidget:
        """Build the Kalender (timeline calendar) view.

        The seven day columns are the cards here, so the view drops the wrapper
        panel that used to hold them: a card full of cards was three surfaces deep
        before the reader reached a single class.
        """
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACING["s_inner"])

        # The caption and the key share one line: the key explains the columns
        # beneath it, so it belongs with the words that name them.
        head_row = QHBoxLayout()
        head_row.setContentsMargins(0, 0, 0, 0)
        head_row.setSpacing(theme.SPACING["s_gap"])
        cal_header = QLabel("KALENDER MINGGU")
        cal_header.setObjectName("weeklyCardHeading")
        head_row.addWidget(cal_header, 0, Qt.AlignmentFlag.AlignVCenter)
        head_row.addStretch()

        legend = QWidget()
        legend.setObjectName("weeklyLegendRow")
        leg_layout = QHBoxLayout(legend)
        leg_layout.setContentsMargins(0, 0, 0, 0)
        leg_layout.setSpacing(theme.SPACING["s_inline"])
        for dot_name, label_text in (
            ("weeklyLegendAcara", "Acara"),
            ("weeklyLegendSlot", "Slot kosong"),
            ("weeklyLegendToday", "Hari ini"),
        ):
            dot = QFrame()
            dot.setObjectName(dot_name)
            dot.setFixedSize(12, 12)
            leg_layout.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
            lbl = QLabel(label_text)
            lbl.setObjectName("weeklyLegendText")
            leg_layout.addWidget(lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        head_row.addWidget(legend, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(head_row)

        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setObjectName("weeklyCalScroll")
        self.weekly_cal_scroll = scroll
        self.weekly_cal_viewport = scroll.viewport()
        self.weekly_cal_viewport.installEventFilter(self)
        self._weekly_cal_share = 200

        self.weekly_cal_container = QWidget()
        self.weekly_cal_container.installEventFilter(self)
        self.weekly_cal_layout = QHBoxLayout(self.weekly_cal_container)
        self.weekly_cal_layout.setContentsMargins(0, 0, 0, 0)
        self.weekly_cal_layout.setSpacing(theme.SPACING["s_block"])
        scroll.setWidget(self.weekly_cal_container)
        layout.addWidget(scroll, 1)

        return widget

    @staticmethod
    def _weekly_table_header() -> QWidget:
        """Create the table header row for the weekly summary."""
        header = QFrame()
        header.setObjectName("weeklyTableHeader")
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(theme.SPACING["s_block"], 0, theme.SPACING["s_block"], 0)
        h_layout.setSpacing(theme.SPACING["s_inner"])

        for label_text, stretch, min_width in WEEKLY_COLUMNS:
            lbl = QLabel(label_text)
            lbl.setObjectName("weeklyColHeader")
            lbl.setMinimumWidth(min_width)
            if label_text == "STATUS":
                lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            h_layout.addWidget(
                lbl, stretch,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignCenter
                if label_text == "STATUS" else Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            )

        # Col 7: Rincian (36px)
        lbl_arrow = QLabel("")
        lbl_arrow.setFixedWidth(36)
        h_layout.addWidget(lbl_arrow, 0, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignCenter)

        return header

    def _weekly_row(self, day_name: str, day_date: str, first_event: str, event_count: int,
                     start_time: str, wake_time: str, leave_time: str,
                     travel_mode: str, travel_minutes: int, status: str, is_today: bool = False,
                     is_expanded: bool = False, entries: list = None,
                     prep_minutes: int = 0, day_travel_val: int = 0, buffer_minutes: int = 0,
                     wake_val: int = 0, leave_val: int = 0, start_val: int = 0,
                     first_location: str = "") -> QWidget:
        """Create a single row widget for the weekly summary table with expand/collapse.

        The container is the day's card: one bordered surface holding the summary
        line and, when expanded, the detail underneath -- so a week reads as seven
        cards instead of one long table.
        """
        container = QFrame()
        container.setObjectName("weeklyTableRowExpanded" if is_expanded else "weeklyTableRow")
        c_layout = QVBoxLayout(container)
        c_layout.setContentsMargins(0, 0, 0, 0)
        c_layout.setSpacing(0)

        row = ClickableRowFrame(lambda d=day_name: self._toggle_weekly_day(d))
        row.setObjectName("weeklyRowInner")
        r_layout = QHBoxLayout(row)
        r_layout.setContentsMargins(theme.SPACING["s_block"], theme.SPACING["s_inner"],
                                  theme.SPACING["s_block"], theme.SPACING["s_inner"])
        r_layout.setSpacing(theme.SPACING["s_inner"])

        # Col 0: Hari & Tanggal
        day_widget = QWidget()
        day_widget.setMinimumWidth(120)
        d_layout = QVBoxLayout(day_widget)
        d_layout.setContentsMargins(0, 0, 0, 0)
        d_layout.setSpacing(2)

        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        name_row.setContentsMargins(0, 0, 0, 0)
        day_name_lbl = QLabel(day_name)
        day_name_lbl.setObjectName("weeklyDayName")
        name_row.addWidget(day_name_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        if is_today:
            today_badge = QLabel("HARI INI")
            today_badge.setObjectName("weeklyTodayChip")
            name_row.addWidget(today_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        name_row.addStretch()
        d_layout.addLayout(name_row)

        day_date_lbl = QLabel(day_date)
        day_date_lbl.setObjectName("weeklyDayDate")
        d_layout.addWidget(day_date_lbl)
        r_layout.addWidget(day_widget, 4, Qt.AlignmentFlag.AlignVCenter)

        # Col 1: Acara Pertama
        ev_widget = QWidget()
        ev_widget.setMinimumWidth(160)
        e_layout = QVBoxLayout(ev_widget)
        e_layout.setContentsMargins(0, 0, 0, 0)
        e_layout.setSpacing(2)

        ev_title_row = QHBoxLayout()
        ev_title_row.setSpacing(8)
        ev_title_row.setContentsMargins(0, 0, 0, 0)
        event_lbl = QLabel(first_event)
        event_lbl.setObjectName("weeklyEvent")
        if event_count == 0:
            event_lbl.setObjectName("weeklyEventEmpty")
        ev_title_row.addWidget(event_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        if event_count > 1:
            count_chip = QLabel(f"+{event_count - 1} lainnya")
            count_chip.setObjectName("weeklyCountChip")
            ev_title_row.addWidget(count_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        ev_title_row.addStretch()
        e_layout.addLayout(ev_title_row)

        if first_location:
            loc_lbl = QLabel(f"◉ {first_location}")
            loc_lbl.setObjectName("weeklyLoc")
            e_layout.addWidget(loc_lbl)
        r_layout.addWidget(ev_widget, 8, Qt.AlignmentFlag.AlignVCenter)

        # Col 2: Mulai
        start_lbl = QLabel(start_time)
        start_lbl.setObjectName("weeklyTime")
        start_lbl.setMinimumWidth(60)
        r_layout.addWidget(start_lbl, 2, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

        # Col 3: Bangun
        wake_lbl = QLabel(wake_time)
        wake_lbl.setObjectName("weeklyTimeBold" if event_count > 0 else "weeklyTime")
        wake_lbl.setMinimumWidth(60)
        r_layout.addWidget(wake_lbl, 2, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

        # Col 4: Berangkat
        leave_lbl = QLabel(leave_time)
        leave_lbl.setObjectName("weeklyTimeBold" if event_count > 0 else "weeklyTime")
        leave_lbl.setMinimumWidth(70)
        r_layout.addWidget(leave_lbl, 2, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

        # Col 5: Perjalanan
        if event_count > 0 and travel_minutes > 0:
            travel_mode_icon = "→ " if "motor" in travel_mode.lower() else ("→ " if "mobil" in travel_mode.lower() else "→ ")
            travel_lbl = QLabel(f"{travel_mode_icon}{travel_mode} {travel_minutes} mnt")
        else:
            travel_lbl = QLabel("—")
        travel_lbl.setObjectName("weeklyTravel")
        travel_lbl.setMinimumWidth(100)
        r_layout.addWidget(travel_lbl, 4, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

        # Col 6: Status
        status_widget = QWidget()
        status_widget.setMinimumWidth(90)
        sw_layout = QHBoxLayout(status_widget)
        sw_layout.setContentsMargins(0, 0, 0, 0)
        status_chip = QLabel(status)
        if status == "Aman":
            status_chip.setObjectName("weeklyStatusSafe")
        elif "pagi" in status.lower():
            status_chip.setObjectName("weeklyStatusWarning")
        elif status in ("Libur", "Bebas"):
            status_chip.setObjectName("weeklyStatusMuted")
        else:
            status_chip.setObjectName("weeklyStatusDanger")
        status_chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sw_layout.addWidget(status_chip)
        r_layout.addWidget(status_widget, 3, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignCenter)

        # Col 7: Rincian / Chevron (36px)
        arrow_lbl = QLabel("▾" if is_expanded else "▸")
        arrow_lbl.setObjectName("weeklyArrow")
        arrow_lbl.setFixedWidth(36)
        arrow_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if event_count == 0:
            arrow_lbl.setText("")
        r_layout.addWidget(arrow_lbl, 0, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignCenter)

        c_layout.addWidget(row)

        # Expanded detail row
        if is_expanded and entries:
            detail = QFrame()
            detail.setObjectName("weeklyDetailRow")
            d_layout = QVBoxLayout(detail)
            d_layout.setContentsMargins(theme.SPACING["s_block"], theme.SPACING["s_inner"],
                                  theme.SPACING["s_block"], theme.SPACING["s_block"])
            d_layout.setSpacing(theme.SPACING["s_inner"])

            # Section 1: Event list
            top_bar = QHBoxLayout()
            sec1_title = QLabel(f"Semua acara {day_name} ({len(entries)} sesi)")
            sec1_title.setObjectName("weeklyDetailTitle")
            top_bar.addWidget(sec1_title)
            top_bar.addStretch()

            add_ev_day_btn = QPushButton("+ Tambah Acara Hari Ini")
            add_ev_day_btn.setObjectName("weeklyDetailAdd")
            add_ev_day_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            add_ev_day_btn.clicked.connect(lambda _, d=day_name: self._open_add_event_dialog(default_day=d))
            top_bar.addWidget(add_ev_day_btn)
            d_layout.addLayout(top_bar)

            # Event items
            for entry in sorted(entries, key=lambda e: e.start):
                ev_card = QFrame()
                ev_card.setObjectName("weeklyDetailEvent")
                ec_layout = QHBoxLayout(ev_card)
                ec_layout.setContentsMargins(theme.SPACING["s_inline"], theme.SPACING["s_inline"],
                                             theme.SPACING["s_inline"], theme.SPACING["s_inline"])
                ec_layout.setSpacing(theme.SPACING["s_inner"])

                time_lbl = QLabel(f"{format_time(entry.start)} – {format_time(entry.end)}")
                time_lbl.setObjectName("weeklyDetailTime")
                time_lbl.setFixedWidth(110)
                ec_layout.addWidget(time_lbl)

                info_col = QVBoxLayout()
                info_col.setSpacing(2)
                t_lbl = QLabel(entry.title)
                t_lbl.setObjectName("weeklyDetailName")
                info_col.addWidget(t_lbl)
                if entry.location:
                    l_lbl = QLabel(f"◉ {entry.location}")
                    l_lbl.setObjectName("weeklyDetailLoc")
                    info_col.addWidget(l_lbl)
                ec_layout.addLayout(info_col, 1)

                kind_badge = QLabel(getattr(entry, "kind", "Kuliah"))
                kind_badge.setObjectName("weeklyDetailKind")
                ec_layout.addWidget(kind_badge)

                edit_btn = QPushButton("✎ Edit")
                edit_btn.setObjectName("weeklyDetailEdit")
                edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                edit_btn.clicked.connect(lambda _, e=entry: self._open_edit_event_dialog(e))
                ec_layout.addWidget(edit_btn)

                del_btn = QPushButton("✕")
                del_btn.setObjectName("weeklyDetailDel")
                del_btn.setToolTip("Hapus acara ini")
                del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                del_btn.clicked.connect(lambda _, e=entry: self._delete_schedule_event(e))
                ec_layout.addWidget(del_btn)

                d_layout.addWidget(ev_card)

            # Section 2: Visual backplanning timeline
            sec2_title = QLabel("Rencana waktu berangkat")
            sec2_title.setObjectName("weeklyBackplanTitle")
            d_layout.addWidget(sec2_title)

            bars = QHBoxLayout()
            bars.setSpacing(4)
            sg = [
                (f"● Bersiap {prep_minutes}m", prep_minutes),
                (f"→ Perjalanan {day_travel_val}m", day_travel_val),
                (f"Buffer {buffer_minutes}m", buffer_minutes),
            ]
            sg = [step for step in sg if step[1] > 0]
            total_lead = max(prep_minutes + day_travel_val + buffer_minutes, 1)
            for position, (label, mins) in enumerate(sg):
                bar = QFrame()
                bar.setObjectName("weeklyBackplanBar")
                theme.paint_ramp(bar, "background: ${step};", position, len(sg))
                bar_layout = QHBoxLayout(bar)
                bar_layout.setContentsMargins(theme.SPACING["s_inline"], 0, theme.SPACING["s_inline"], 0)
                b_lbl = QLabel(label)
                b_lbl.setObjectName("weeklyBackplanLabel")
                bar_layout.addWidget(b_lbl)
                bars.addWidget(bar, stretch=max(1, round(mins / total_lead * 100)))

            d_layout.addLayout(bars)

            # Summary text
            arrive_val = start_val - buffer_minutes
            summary_text = QLabel(
                f"● Bangun <b>{format_time(wake_val)}</b> ➔ Bersiap {prep_minutes} mnt ➔ "
                f"→ Berangkat <b>{format_time(leave_val)}</b> ➔ Perjalanan {day_travel_val} mnt "
                f"+ Buffer {buffer_minutes} mnt ➔ ◉ Tiba <b>{format_time(arrive_val)}</b> ➔ "
                f"◆ Acara Mulai <b>{format_time(start_val)}</b>"
            )
            summary_text.setObjectName("weeklyChain")
            summary_text.setWordWrap(True)
            d_layout.addWidget(summary_text)

            c_layout.addWidget(detail)

        return container

    def _toggle_weekly_day(self, day: str) -> None:
        """Toggle expand/collapse for a day row."""
        if hasattr(self, "weekly_open_day"):
            self.weekly_open_day = None if self.weekly_open_day == day else day
        self._refresh_weekly_rows()

    def _tasks_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(*PAGE_MARGINS)
        layout.setSpacing(theme.SPACING["s_block"])

        # Header band: title and corner buttons on one line, sync status on the next
        header_band, header_row = _header_band("Tugas")

        self.task_subtitle = QLabel("Sinkron OLU: -")
        self.task_subtitle.setObjectName("taskSubtitle")
        header_band.addWidget(self.task_subtitle)

        self.sync_now_button = _svg_button("arrow-round-left.svg", "${accent}")
        self.sync_now_button.setToolTip("Sinkronkan tugas dari OLU")
        self.sync_now_button.clicked.connect(self._start_sync)
        _add_corner(header_row, self.sync_now_button)

        self.add_task_button = _svg_button("add-1.svg", "${ink}", primary=True)
        self.add_task_button.setToolTip("Tambah tugas baru")
        self.add_task_button.clicked.connect(lambda checked=False: self._open_task_dialog())
        _add_corner(header_row, self.add_task_button)

        self.task_chat_button = _svg_button("chat-bubble-typing-oval.svg", "${accent}")
        self.task_chat_button.setToolTip("Buka/tutup chat AI")
        self.task_chat_button.clicked.connect(self._toggle_chat)
        _add_corner(header_row, self.task_chat_button)

        layout.addLayout(header_band)

        # Stats cards row — improved visual hierarchy
        stats_row = QHBoxLayout()
        stats_row.setSpacing(16)

        # Card 1: Progress — with icon header
        self.stats_progress_card = QFrame()
        self.stats_progress_card.setObjectName("taskStatCard")
        theme.elevate(self.stats_progress_card, 0.7)
        p_layout = QVBoxLayout(self.stats_progress_card)
        p_layout.setContentsMargins(18, 16, 18, 16)
        p_layout.setSpacing(8)
        p_header = QHBoxLayout()
        p_header.setSpacing(6)
        p_icon = _svg_glyph("progress.svg", "${success}")
        p_icon.setObjectName("taskStatIcon")
        p_header.addWidget(p_icon)
        p_label = QLabel("PROGRES TUGAS")
        p_label.setObjectName("taskStatLabel")
        p_header.addWidget(p_label)
        p_header.addStretch()
        p_layout.addLayout(p_header)
        self.stats_progress_val = QLabel("0 <small>dari 0 selesai</small>")
        self.stats_progress_val.setObjectName("taskStatValue")
        self.stats_progress_val.setTextFormat(Qt.TextFormat.RichText)
        p_layout.addWidget(self.stats_progress_val)
        p_layout.addSpacing(2)
        self.stats_progress_bar = QProgressBar()
        self.stats_progress_bar.setObjectName("taskStatBar")
        self.stats_progress_bar.setTextVisible(False)
        self.stats_progress_bar.setValue(0)
        p_layout.addWidget(self.stats_progress_bar)
        stats_row.addWidget(self.stats_progress_card, 1)

        # Card 2: Needs attention — with icon header
        self.stats_attention_card = QFrame()
        self.stats_attention_card.setObjectName("taskStatCardWarn")
        theme.elevate(self.stats_attention_card, 0.7)
        a_layout = QVBoxLayout(self.stats_attention_card)
        a_layout.setContentsMargins(18, 16, 18, 16)
        a_layout.setSpacing(8)
        a_header = QHBoxLayout()
        a_header.setSpacing(6)
        a_icon = _svg_glyph("warning.svg", "${warn}")
        a_icon.setObjectName("taskStatIcon")
        a_header.addWidget(a_icon)
        a_label = QLabel("PERLU PERHATIAN")
        a_label.setObjectName("taskStatLabel")
        a_header.addWidget(a_label)
        a_header.addStretch()
        a_layout.addLayout(a_header)
        self.stats_attention_val = QLabel("0 <small>tugas</small>")
        self.stats_attention_val.setObjectName("taskStatValue")
        self.stats_attention_val.setTextFormat(Qt.TextFormat.RichText)
        a_layout.addWidget(self.stats_attention_val)
        a_sub = QLabel("Terlambat dan jatuh tempo hari ini")
        a_sub.setObjectName("taskStatSub")
        a_layout.addWidget(a_sub)
        stats_row.addWidget(self.stats_attention_card, 1)

        # Card 3: Next 7 days — with icon header
        self.stats_week_card = QFrame()
        self.stats_week_card.setObjectName("taskStatCardInfo")
        theme.elevate(self.stats_week_card, 0.7)
        w_layout = QVBoxLayout(self.stats_week_card)
        w_layout.setContentsMargins(18, 16, 18, 16)
        w_layout.setSpacing(8)
        w_header = QHBoxLayout()
        w_header.setSpacing(6)
        w_icon = _svg_glyph("calendar.svg", "${info}")
        w_icon.setObjectName("taskStatIcon")
        w_header.addWidget(w_icon)
        w_label = QLabel("7 HARI KE DEPAN")
        w_label.setObjectName("taskStatLabel")
        w_header.addWidget(w_label)
        w_header.addStretch()
        w_layout.addLayout(w_header)
        self.stats_week_val = QLabel("0 <small>tugas</small>")
        self.stats_week_val.setObjectName("taskStatValue")
        self.stats_week_val.setTextFormat(Qt.TextFormat.RichText)
        w_layout.addWidget(self.stats_week_val)
        w_sub = QLabel("Belum selesai")
        w_sub.setObjectName("taskStatSub")
        w_layout.addWidget(w_sub)
        stats_row.addWidget(self.stats_week_card, 1)

        layout.addLayout(stats_row)

        # Toolbar: search + filter + sort — wrapped in a card for cohesion
        toolbar_card = QFrame()
        toolbar_card.setObjectName("taskToolbar")
        toolbar = QHBoxLayout(toolbar_card)
        toolbar.setContentsMargins(14, 10, 14, 10)
        toolbar.setSpacing(12)

        self.task_search_input = QLineEdit()
        self.task_search_input.setObjectName("taskSearch")
        self.task_search_input.setPlaceholderText("Cari tugas atau mata kuliah...")
        _svg_leading_icon(self.task_search_input, "search.svg", "${muted}")
        self.task_search_input.textChanged.connect(self._refresh_tasks)
        toolbar.addWidget(self.task_search_input, 1)

        # Segmented filter button
        self.task_filter_widget = QFrame()
        self.task_filter_widget.setObjectName("taskFilterSeg")
        filter_layout = QHBoxLayout(self.task_filter_widget)
        filter_layout.setContentsMargins(3, 3, 3, 3)
        filter_layout.setSpacing(2)
        self._task_filter_buttons = {}
        for label, value in [("Semua", "all"), ("Aktif", "open"), ("Selesai", "done")]:
            btn = QPushButton(label)
            btn.setObjectName("taskFilterBtn")
            btn.setCheckable(True)
            btn.setProperty("active", value == "all")
            btn.clicked.connect(lambda checked=False, v=value: self._set_task_filter(v))
            filter_layout.addWidget(btn)
            self._task_filter_buttons[value] = btn
        self._task_filter = "all"
        toolbar.addWidget(self.task_filter_widget)

        # Source filter
        self.task_source_select = QComboBox()
        self.task_source_select.setObjectName("taskSourceSelect")
        self.task_source_select.addItems(["Semua sumber", "Dari OLU", "Manual"])
        self.task_source_select.currentIndexChanged.connect(self._refresh_tasks)
        toolbar.addWidget(self.task_source_select)

        # Sort select
        self.task_sort_select = QComboBox()
        self.task_sort_select.setObjectName("taskSortSelect")
        self.task_sort_select.addItems(["Urut tenggat", "Urut prioritas"])
        self.task_sort_select.currentIndexChanged.connect(self._refresh_tasks)
        toolbar.addWidget(self.task_sort_select)

        layout.addWidget(toolbar_card)

        # Task list scroll area
        self.task_scroll_area = SmoothScrollArea()
        self.task_scroll_area.setObjectName("taskScrollArea")
        self.task_scroll_area.setWidgetResizable(True)
        self.task_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.task_scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.task_scroll_area.setFrameShape(QFrame.Shape.NoFrame)

        self.task_list_container = QWidget()
        self.task_list_layout = QVBoxLayout(self.task_list_container)
        self.task_list_layout.setContentsMargins(0, 8, 0, 0)
        self.task_list_layout.setSpacing(0)
        self.task_scroll_area.setWidget(self.task_list_container)
        layout.addWidget(self.task_scroll_area, 1)

        return page

    def _set_task_filter(self, value: str) -> None:
        self._task_filter = value
        for v, btn in self._task_filter_buttons.items():
            btn.setProperty("active", v == value)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._refresh_tasks()

    def _scratchpad_page(self) -> QWidget:
        """Catatan Kilat: quick notes, with a bridge into the task dialog."""
        page, layout = self._page_shell("Catatan Kilat")
        self.scratchpad_panel = ScratchpadPanel(repository=self.scratchpad_repository)
        self.scratchpad_panel.promote_requested.connect(self._promote_note_to_task)
        layout.addWidget(self.scratchpad_panel, 1)
        return page

    def _promote_note_to_task(self, konten: str) -> None:
        self._open_task_dialog(initial_description=konten)

    def _pdf_page(self) -> QWidget:
        """Alat PDF: the queue and output settings live in their own panel."""
        page, layout = self._page_shell("Alat PDF")
        self.pdf_panel = PdfToolsPanel(
            initial_mode=os.getenv(PDF_MODE_KEY, service.MODE_MERGE),
            initial_target_mb=env_float(os.getenv(PDF_TARGET_KEY), service.DEFAULT_TARGET_MB),
        )
        self.pdf_panel.settings_changed.connect(self._pdf_settings_changed)
        layout.addWidget(self.pdf_panel, 1)
        return page

    def _pdf_settings_changed(self, mode: str, target_mb: float) -> None:
        self._persist_env(PDF_MODE_KEY, mode)
        self._persist_env(PDF_TARGET_KEY, f"{target_mb:.1f}")

    def _settings_page(self) -> QWidget:
        page, layout = self._page_shell("Pengaturan")

        # === Tab Widget ===
        self.settings_tabs = QTabWidget()
        self.settings_tabs.setObjectName("settingsTabs")
        self.settings_tabs.setTabBar(_UniformTabBar())

        # ---- TAB 1: Perjalanan ----
        travel_tab = QWidget()
        travel_tab_layout = QVBoxLayout(travel_tab)
        travel_tab_layout.setContentsMargins(0, 0, 0, 0)
        travel_tab_layout.setSpacing(12)

        # Travel card - Redesigned
        assets_dir = Path(__file__).resolve().parents[2] / "assets"
        travel_card = QFrame()
        travel_card.setObjectName("sectionCard")
        theme.elevate(travel_card)
        travel_main_layout = QVBoxLayout(travel_card)
        travel_main_layout.setContentsMargins(0, 0, 0, 0)
        travel_main_layout.setSpacing(0)

        # Header: title + reset button
        travel_header = QHBoxLayout()
        travel_header.setSpacing(10)
        travel_icon = QLabel()
        travel_icon.setObjectName("sectionIcon")
        travel_icon.setFixedSize(32, 32)
        travel_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        theme.paint_svg_glyph(
            travel_icon, str(assets_dir / "navigation-arrow-on.svg"), "${accent}", 28
        )
        travel_title = QLabel("Perjalanan")
        travel_title.setObjectName("sectionTitle")
        travel_header.addWidget(travel_icon)
        travel_header.addWidget(travel_title, 1)
        travel_header.addStretch()

        self.clear_travel_cache_button = QPushButton("Hapus cache estimasi")
        self.clear_travel_cache_button.setObjectName("todaySecondaryBtn")
        self.clear_travel_cache_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_travel_cache_button.clicked.connect(self._clear_travel_estimate_cache)
        travel_header.addWidget(self.clear_travel_cache_button)

        # Reset button
        reset_btn = QPushButton("Kembalikan bawaan")
        reset_btn.setObjectName("todaySecondaryBtn")
        reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_btn.clicked.connect(self._reset_travel_defaults)
        travel_header.addWidget(reset_btn)
        
        travel_main_layout.addLayout(travel_header)
        
        # Divider
        travel_divider = QFrame()
        travel_divider.setObjectName("sectionDivider")
        travel_divider.setFixedHeight(1)
        travel_main_layout.addWidget(travel_divider)

        # Moda transportasi section
        moda_section = QWidget()
        moda_layout = QVBoxLayout(moda_section)
        moda_layout.setContentsMargins(0, 16, 0, 16)
        moda_layout.setSpacing(12)
        
        moda_label = QLabel("MODA TRANSPORTASI UTAMA")
        moda_label.setObjectName("travelSectionLabel")
        moda_layout.addWidget(moda_label)
        
        # Mode cards grid
        self.travel_mode_cards = []
        mode_grid = QHBoxLayout()
        mode_grid.setSpacing(12)
        
        for mode_key, mode_label_text in MODE_LABELS.items():
            minutes = TRAVEL_MINUTES.get(mode_label_text, 45)
            # Map MODE_LABELS values to TRAVEL_MINUTES keys
            travel_key = mode_label_text
            if mode_key == "jalan kaki":
                travel_key = "Jalan kaki"
            elif mode_key == "transportasi umum":
                travel_key = "Transportasi umum"
            minutes = TRAVEL_MINUTES.get(travel_key, 45)
            selected = self.transport_mode == travel_key
            card = self._travel_mode_card(mode_key, travel_key, minutes, selected)
            card._clicked_handler = lambda k=travel_key: self._travel_mode_card_selected(k)  # type: ignore
            self.travel_mode_cards.append(card)
            mode_grid.addWidget(card, stretch=1)
        
        moda_layout.addLayout(mode_grid)
        travel_main_layout.addWidget(moda_section)
        
        # Divider
        slider_divider = QFrame()
        slider_divider.setObjectName("sectionDivider")
        slider_divider.setFixedHeight(1)
        travel_main_layout.addWidget(slider_divider)

        # Sliders section
        sliders_section = QWidget()
        sliders_layout = QVBoxLayout(sliders_section)
        sliders_layout.setContentsMargins(0, 16, 0, 16)
        sliders_layout.setSpacing(24)
        
        self.prep_slider_widget = self._slider_with_buttons(
            "Waktu bersiap", "Waktu dari bangun sampai berangkat", 5, 120, self.prep_minutes, "prep"
        )
        self.buffer_slider_widget = self._slider_with_buttons(
            "Buffer perjalanan", "Waktu tambahan untuk kemacetan", 0, 45, self.travel_buffer, "travel"
        )
        self.early_slider_widget = self._slider_with_buttons(
            "Tiba lebih awal", "Waktu tiba sebelum jadwal", 0, 30, self.arrival_buffer, "arrival"
        )
        
        for widget in [self.prep_slider_widget, self.buffer_slider_widget, self.early_slider_widget]:
            slider = widget._slider  # type: ignore
            setting_key = widget._setting_key  # type: ignore
            slider.valueChanged.connect(lambda value, s=setting_key: self._buffer_changed(s, value))
            sliders_layout.addWidget(widget)
        
        travel_main_layout.addWidget(sliders_section)
        
        # Settings note
        self.settings_note = QLabel()
        self.settings_note.setObjectName("muted")
        travel_main_layout.addWidget(self.settings_note)
        travel_main_layout.addStretch()
        
        travel_tab_layout.addWidget(travel_card)

        # Location card
        loc_card = self._section_card("Lokasi Tersimpan", str(assets_dir / "location-pin-3.svg"))
        loc_layout = loc_card.layout()
        self.location_list_layout = QVBoxLayout()
        loc_layout.addLayout(self.location_list_layout)
        add_loc_row = QHBoxLayout()
        add_loc_row.setSpacing(6)
        add_loc_row.addStretch()
        self.custom_loc_remaining = QLabel()
        self.custom_loc_remaining.setObjectName("muted")
        add_loc_row.addWidget(self.custom_loc_remaining)
        self.add_custom_loc_button = _svg_button("add-1.svg", "${accent}", 18)
        self.add_custom_loc_button.setToolTip("Tambah lokasi kustom")
        self.add_custom_loc_button.clicked.connect(self._add_custom_location)
        add_loc_row.addWidget(self.add_custom_loc_button)
        loc_layout.addLayout(add_loc_row)
        travel_tab_layout.addWidget(loc_card)
        travel_tab_layout.addStretch()

        # ---- TAB 2: API & AI ----
        api_tab = QWidget()
        api_tab_layout = QVBoxLayout(api_tab)
        api_tab_layout.setContentsMargins(0, 0, 0, 0)
        api_tab_layout.setSpacing(12)

        # HERE Maps card
        here_card = self._section_card("HERE Maps API", str(assets_dir / "map-fold.svg"))
        self.here_card_layout = here_card.layout()

        self.here_status_badge = self._status_badge(
            "Estimasi perjalanan aktif" if self._here_provider else "Belum dikonfigurasi",
            bool(self._here_provider)
        )
        self.here_card_layout.addWidget(self.here_status_badge)

        here_key_item = self._setting_item("API key", "Disimpan lokal di file .env", None)
        here_key_layout = here_key_item.layout()
        here_key_row = QHBoxLayout()
        here_key_row.setSpacing(6)
        self.here_key_input = QLineEdit(os.getenv(HERE_KEY, ""))
        self.here_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.here_key_input.setPlaceholderText("Masukkan HERE API key")
        self.here_key_input.setObjectName("apiKeyInput")
        show_here_key = _svg_button("eye-optic.svg", "${accent}", 14)
        show_here_key.setToolTip("Lihat/sembunyikan key")
        show_here_key.clicked.connect(lambda: self.here_key_input.setEchoMode(
            QLineEdit.EchoMode.Normal if self.here_key_input.echoMode() == QLineEdit.EchoMode.Password
            else QLineEdit.EchoMode.Password
        ))
        save_here_key = _svg_button("check.svg", "${ink}", 16, primary=True)
        save_here_key.setToolTip("Simpan API key")
        save_here_key.clicked.connect(self._save_here_key)
        here_key_row.addWidget(self.here_key_input, 1)
        here_key_row.addWidget(show_here_key)
        here_key_row.addWidget(save_here_key)
        here_key_layout.addLayout(here_key_row)
        self.here_card_layout.addWidget(here_key_item)

        self.here_key_masked = QLabel(mask_secret(os.getenv(HERE_KEY, "")))
        self.here_key_masked.setObjectName("muted")
        self.here_card_layout.addWidget(self.here_key_masked)

        if self._here_provider:
            self.here_quota_bar = self._quota_bar(self._here_provider.quota.used, self._here_provider.quota.limit)
        else:
            self.here_quota_bar = self._quota_bar(0, 4000)
        self.here_card_layout.addWidget(self.here_quota_bar)

        self.last_refresh_label = QLabel()
        self.last_refresh_label.setObjectName("muted")
        self.last_refresh_label.setWordWrap(True)
        self.here_card_layout.addWidget(self.last_refresh_label)
        self._update_refresh_label()
        api_tab_layout.addWidget(here_card)

        # Provider summary card: which of the two below actually answers the chat.
        ai_card = self._section_card("Penyedia AI", str(assets_dir / "lightbulb.svg"))
        ai_card_layout = ai_card.layout()

        provider_row = QHBoxLayout()
        provider_label = QLabel("Provider chat aktif")
        provider_label.setObjectName("settingLabel")
        self.provider_value = QLabel()
        self.provider_value.setObjectName("settingValue")
        provider_row.addWidget(provider_label, 1)
        provider_row.addWidget(self.provider_value)
        ai_card_layout.addLayout(provider_row)
        api_tab_layout.addWidget(ai_card)

        # --- Local LLM (Ollama) card ---
        local_card = self._section_card("LLM lokal (Ollama)", str(assets_dir / "cyborg-2.svg"))
        self.local_card_layout = local_card.layout()

        local_row = QHBoxLayout()
        local_row.setSpacing(10)
        local_text = QVBoxLayout()
        local_text.setSpacing(2)
        local_title = QLabel("Pakai model di laptop sendiri")
        local_title.setObjectName("settingLabel")
        local_desc = QLabel("Sementara Gemini dimatikan; chat dijawab oleh Ollama.")
        local_desc.setObjectName("settingDesc")
        local_desc.setWordWrap(True)
        local_text.addWidget(local_title)
        local_text.addWidget(local_desc)
        local_row.addLayout(local_text, 1)
        self.local_llm_toggle = PillToggle(self.local_llm_enabled)
        self.local_llm_toggle.setToolTip("Aktifkan untuk menjawab chat dengan Ollama dan membisukan Gemini")
        self.local_llm_toggle.toggled.connect(self._set_local_llm_enabled)
        local_row.addWidget(self.local_llm_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        self.local_card_layout.addLayout(local_row)

        self.ollama_status_badge = self._status_badge("Belum diaktifkan", False)
        self.local_card_layout.addWidget(self.ollama_status_badge)

        self.ollama_panel = QWidget()
        ollama_panel_layout = QVBoxLayout(self.ollama_panel)
        ollama_panel_layout.setContentsMargins(0, 0, 0, 0)
        ollama_panel_layout.setSpacing(8)

        url_item = self._setting_item("Alamat server Ollama", "Bawaan http://127.0.0.1:11434", None)
        url_item_layout = url_item.layout()
        url_row = QHBoxLayout()
        url_row.setSpacing(6)
        self.ollama_url_input = QLineEdit(self.ollama_provider.base_url)
        self.ollama_url_input.setPlaceholderText(DEFAULT_OLLAMA_URL)
        self.ollama_url_input.setObjectName("apiKeyInput")
        save_ollama = _svg_button("check.svg", "${ink}", 16, primary=True)
        save_ollama.setToolTip("Simpan alamat server dan muat daftar model")
        save_ollama.clicked.connect(self._save_ollama_settings)
        url_row.addWidget(self.ollama_url_input, 1)
        url_row.addWidget(save_ollama)
        url_item_layout.addLayout(url_row)
        ollama_panel_layout.addWidget(url_item)

        model_item = self._setting_item("Model", "Diambil dari server Ollama", None)
        model_item_layout = model_item.layout()
        model_row = QHBoxLayout()
        model_row.setSpacing(6)
        self.ollama_model_combo = QComboBox()
        self.ollama_model_combo.addItem(self.ollama_provider.model)
        self.ollama_model_combo.setEditable(True)
        self.ollama_model_combo.setToolTip("Pilih dari daftar, atau ketik nama model lain milik Ollama")
        # textActivated, not activated: PyQt6 binds `activated` to the int overload,
        # so the slot would receive a row index and abort the app on the first click.
        self.ollama_model_combo.textActivated.connect(self._on_ollama_model_picked)
        reload_models = _svg_button("arrow-round-right.svg", "${accent}", 16)
        reload_models.setToolTip("Muat ulang daftar model dari server Ollama")
        reload_models.clicked.connect(self._refresh_ollama_models)
        model_row.addWidget(self.ollama_model_combo, 1)
        model_row.addWidget(reload_models)
        model_item_layout.addLayout(model_row)
        ollama_panel_layout.addWidget(model_item)

        idle_widget = self._slider_with_buttons(
            "Matikan server setelah tidak dipakai",
            "Server lokal baru menyala saat ada fitur AI yang membutuhkannya.",
            1, 60, self.ollama_idle_minutes, "ollama_idle"
        )
        self.ollama_idle_slider = idle_widget._slider
        self.ollama_idle_value = idle_widget._value_label
        self.ollama_idle_slider.setToolTip(
            "Selama server dinyalakan sendiri, ia dimatikan setelah tidak ada fitur AI yang memakainya"
        )
        self.ollama_idle_slider.valueChanged.connect(self._save_ollama_idle_minutes)
        ollama_panel_layout.addWidget(idle_widget)

        ollama_hint = QLabel(
            "Model aktif diambil dari daftar Ollama yang tersedia di komputer ini."
        )
        ollama_hint.setObjectName("muted")
        ollama_hint.setWordWrap(True)
        ollama_panel_layout.addWidget(ollama_hint)

        self.local_card_layout.addWidget(self.ollama_panel)
        api_tab_layout.addWidget(local_card)

        # --- Gemini cloud provider card ---
        gemini_card = self._section_card("Gemini (cloud)", str(assets_dir / "key.svg"))
        self.gemini_card = gemini_card
        self.gemini_card_layout = gemini_card.layout()
        self.gemini_panel = QWidget()
        gemini_panel_layout = QVBoxLayout(self.gemini_panel)
        gemini_panel_layout.setContentsMargins(0, 0, 0, 0)
        gemini_panel_layout.setSpacing(8)

        self.gemini_status_badge = self._status_badge(
            "Gemini aktif" if self.gemini_provider.configured else "Mode demo lokal",
            self.gemini_provider.configured
        )
        gemini_panel_layout.addWidget(self.gemini_status_badge)

        gemini_key_item = self._setting_item("API key Gemini", "Disimpan lokal di file .env", None)
        gemini_key_layout = gemini_key_item.layout()
        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        self.gemini_key_input = QLineEdit(os.getenv(GEMINI_KEY, ""))
        self.gemini_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.gemini_key_input.setPlaceholderText("Masukkan API key Gemini")
        self.gemini_key_input.setObjectName("apiKeyInput")
        show_key = _svg_button("eye-optic.svg", "${accent}", 14)
        show_key.setToolTip("Lihat/sembunyikan key")
        show_key.clicked.connect(lambda: self.gemini_key_input.setEchoMode(
            QLineEdit.EchoMode.Normal
            if self.gemini_key_input.echoMode() == QLineEdit.EchoMode.Password
            else QLineEdit.EchoMode.Password
        ))
        save_key = _svg_button("check.svg", "${ink}", 16, primary=True)
        save_key.setToolTip("Simpan API key")
        save_key.clicked.connect(self._save_gemini_key)
        key_row.addWidget(self.gemini_key_input, 1)
        key_row.addWidget(show_key)
        key_row.addWidget(save_key)
        gemini_key_layout.addLayout(key_row)
        gemini_panel_layout.addWidget(gemini_key_item)

        self.gemini_key_masked = QLabel(mask_secret(os.getenv(GEMINI_KEY, "")))
        self.gemini_key_masked.setObjectName("muted")
        gemini_panel_layout.addWidget(self.gemini_key_masked)
        self.gemini_card_layout.addWidget(self.gemini_panel)

        self._apply_ai_provider_state()
        api_tab_layout.addWidget(gemini_card)
        api_tab_layout.addStretch()

        # ---- TAB 3: Sinkronisasi ----
        sync_tab = QWidget()
        sync_tab_layout = QVBoxLayout(sync_tab)
        sync_tab_layout.setContentsMargins(0, 0, 0, 0)
        sync_tab_layout.setSpacing(12)

        sync_card = self._section_card(
            "Sinkronisasi tugas OLU", str(assets_dir / "arrow-reload-horizontal-2.svg")
        )
        self.sync_card_layout = sync_card.layout()

        feed_url = os.getenv(FEED_ENV_KEY, "")
        self.sync_feed_url = feed_url
        self.sync_status_badge = self._status_badge(
            "Feed terkonfigurasi" if feed_url else "Belum dikonfigurasi",
            bool(feed_url)
        )
        self.sync_card_layout.addWidget(self.sync_status_badge)

        url_item = self._setting_item("URL Kalender Moodle/OLU", "Format: .ics", None)
        url_layout = url_item.layout()
        url_row = QHBoxLayout()
        url_row.setSpacing(6)
        self.sync_url_input = QLineEdit(feed_url)
        self.sync_url_input.setPlaceholderText("https://.../calendar/export.ics")
        self.sync_url_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.sync_url_input.setClearButtonEnabled(True)
        self.sync_url_input.setToolTip("URL disimpan lokal di .env dan ditampilkan masked setelah tersimpan.")
        self.sync_url_input.setObjectName("apiKeyInput")
        show_url_button = _svg_button("eye-optic.svg", "${accent}", 14)
        show_url_button.setToolTip("Lihat/sembunyikan URL")
        show_url_button.clicked.connect(
            lambda: self.sync_url_input.setEchoMode(
                QLineEdit.EchoMode.Normal
                if self.sync_url_input.echoMode() == QLineEdit.EchoMode.Password
                else QLineEdit.EchoMode.Password
            )
        )
        self.save_sync_url_button = _svg_button("check.svg", "${ink}", 16, primary=True)
        self.save_sync_url_button.setToolTip("Simpan URL")
        self.save_sync_url_button.clicked.connect(self._save_sync_url)
        url_row.addWidget(self.sync_url_input, 1)
        url_row.addWidget(show_url_button)
        url_row.addWidget(self.save_sync_url_button)
        url_layout.addLayout(url_row)
        self.sync_card_layout.addWidget(url_item)

        self.sync_url_masked = QLabel(mask_url(feed_url))
        self.sync_url_masked.setObjectName("muted")
        self.sync_card_layout.addWidget(self.sync_url_masked)

        saved_interval = int(os.getenv(SYNC_INTERVAL_KEY, "3"))
        self.sync_interval_input = QSpinBox()
        self.sync_interval_input.setRange(1, 24)
        self.sync_interval_input.setValue(saved_interval)
        self.sync_interval_input.setSuffix(" jam")
        self.sync_interval_input.valueChanged.connect(self._sync_interval_changed)
        interval_item = self._setting_item("Interval otomatis", "Sinkronisasi latar belakang", self.sync_interval_input)
        self.sync_card_layout.addWidget(interval_item)

        saved_window = int(os.getenv(SYNC_WINDOW_KEY, "60"))
        self.sync_window_input = QSpinBox()
        self.sync_window_input.setRange(1, 365)
        self.sync_window_input.setValue(saved_window)
        self.sync_window_input.setSuffix(" hari")
        self.sync_window_input.valueChanged.connect(self._sync_window_changed)
        window_item = self._setting_item("Jendela missing", "Rentang waktu tugas yang disinkronkan", self.sync_window_input)
        self.sync_card_layout.addWidget(window_item)

        sync_buttons = QHBoxLayout()
        sync_buttons.setSpacing(6)
        sync_buttons.addStretch()
        self.test_sync_button = _svg_button("arrow-round-right.svg", "${accent}", 14)
        self.test_sync_button.setToolTip("Test koneksi ke OLU")
        self.test_sync_button.clicked.connect(self._start_sync)
        self.sync_now_button = _svg_button("arrow-round-right.svg", "${ink}", 16, primary=True)
        self.sync_now_button.setToolTip("Sinkronkan sekarang")
        self.sync_now_button.clicked.connect(self._start_sync)
        sync_buttons.addWidget(self.test_sync_button)
        sync_buttons.addWidget(self.sync_now_button)
        self.sync_card_layout.addLayout(sync_buttons)

        help_text = QLabel(
            "Feed hanya dibaca satu arah. URL tidak ditampilkan penuh setelah disimpan dan tidak pernah ditulis ke log."
        )
        help_text.setObjectName("muted")
        help_text.setWordWrap(True)
        self.sync_card_layout.addWidget(help_text)
        sync_tab_layout.addWidget(sync_card)
        sync_tab_layout.addStretch()

        # ---- TAB 4: Tampilan ----
        appearance_tab = self._appearance_tab()

        # Add tabs with icons
        assets_dir = Path(__file__).resolve().parents[2] / "assets"

        def _tab_icon(glyph_name: str) -> QIcon:
            return theme.svg_icon(str(assets_dir / glyph_name), "${accent}", 16)

        tab_glyphs = (
            "navigation-arrow-on.svg",
            "key.svg",
            "arrow-reload-horizontal-2.svg",
            "paint-palette.svg",
        )

        def repaint_tab_icons(tabs: QTabWidget) -> None:
            """A tab icon is a snapshot, so it needs re-tinting after a theme switch."""
            for index, glyph_name in enumerate(tab_glyphs):
                tabs.setTabIcon(index, _tab_icon(glyph_name))

        for index, label in enumerate(("Perjalanan", "API & AI", "Sinkronisasi", "Tampilan")):
            tab_page = (travel_tab, api_tab, sync_tab, appearance_tab)[index]
            tab_page.setObjectName("settingsTabPage")
            self.settings_tabs.addTab(tab_page, _tab_icon(tab_glyphs[index]), label)
        pane = self.settings_tabs.findChild(QWidget, "qt_tabwidget_stackedwidget")
        if pane is not None:
            # The styled pane paints an opaque coat over the GPU gradient and every
            # re-polish restores the attribute, so it is cleared again before paint.
            self._settings_pane = pane
            pane.installEventFilter(self)
            pane.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        theme.remember(self.settings_tabs, repaint_tab_icons)
        self.settings_tabs.currentChanged.connect(self._settings_tab_changed)

        layout.addWidget(self.settings_tabs)
        return page

    def _appearance_tab(self) -> QWidget:
        """Mode and palette pickers; every choice repaints the app and is stored in .env."""
        tab = QWidget()
        tab_layout = QVBoxLayout(tab)
        tab_layout.setContentsMargins(0, 0, 0, 0)
        tab_layout.setSpacing(12)

        card = self._section_card(
            "Tampilan",
            str(Path(__file__).resolve().parents[2] / "assets" / "paint-palette.svg"),
        )
        card_layout = card.layout()

        mode_item = self._setting_item("Mode terang atau gelap", None, None)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        self.theme_mode_select = QComboBox()
        for value, label in (
            (theme.MODE_SYSTEM, "Ikuti Windows (otomatis)"),
            (theme.MODE_LIGHT, "Terang"),
            (theme.MODE_DARK, "Gelap"),
        ):
            self.theme_mode_select.addItem(label, value)
        self.theme_mode_select.setAccessibleName("Mode tampilan")
        self.theme_mode_select.currentIndexChanged.connect(self._theme_mode_changed)
        mode_row.addWidget(self.theme_mode_select, 1)
        mode_item.layout().addLayout(mode_row)
        card_layout.addWidget(mode_item)

        palette_item = self._setting_item("Tema warna", None, None)
        grid = QGridLayout()
        grid.setSpacing(10)
        self.theme_choices: dict[str, ThemeChoice] = {}
        columns = 4
        for index, palette in enumerate(theme.PALETTES.values()):
            choice = ThemeChoice(palette)
            choice.clicked.connect(
                lambda checked=False, chosen=palette.id: self._theme_choice_clicked(chosen)
            )
            self.theme_choices[palette.id] = choice
            grid.addWidget(choice, index // columns, index % columns)
        for column in range(columns):
            grid.setColumnStretch(column, 1)
        palette_item.layout().addLayout(grid)
        card_layout.addWidget(palette_item)

        effect_item = self._setting_item("Efek background", None, None)
        effect_row = QHBoxLayout()
        effect_row.setSpacing(10)
        self.effect_choices: dict[str, BackgroundEffectChoice] = {}
        for key, label in (("horizon", "Horizon"), ("pinch", "Pinch"), ("rise", "Rise")):
            choice = BackgroundEffectChoice(key, label)
            choice.clicked.connect(
                lambda checked=False, chosen=key: self._effect_choice_clicked(chosen)
            )
            self.effect_choices[key] = choice
            effect_row.addWidget(choice, 1)
        effect_item.layout().addLayout(effect_row)
        card_layout.addWidget(effect_item)

        tab_layout.addWidget(card)
        tab_layout.addStretch()
        self._sync_theme_controls()
        return tab

    def _theme_mode_changed(self, index: int) -> None:
        """The combo is the only place a mode is chosen, so its data is the truth."""
        mode = self.theme_mode_select.itemData(index)
        if mode and mode != self.theme_mode:
            self._apply_theme(self.theme_id, mode)

    def _theme_choice_clicked(self, palette_id: str) -> None:
        if palette_id != self.theme_id:
            self._apply_theme(palette_id, self.theme_mode)

    def _effect_choice_clicked(self, shape_key: str) -> None:
        if shape_key == self.background_effect:
            return
        self.background_effect = shape_key
        self._persist_env(BACKGROUND_EFFECT_KEY, shape_key)
        if getattr(self, "bg_ascii", None) is not None:
            self.bg_ascii.set_shape(shape_key)
        self._sync_effect_controls()

    def _sync_effect_controls(self) -> None:
        for key, choice in getattr(self, "effect_choices", {}).items():
            choice.setSelected(key == self.background_effect)
            choice.refresh()

    def _settings_tab_changed(self, index: int) -> None:
        """Re-read the stored shape when the appearance tab is opened so the card matches."""
        if self.settings_tabs.tabText(index) != "Tampilan":
            return
        self.background_effect = _background_effect_preference()
        if getattr(self, "bg_ascii", None) is not None:
            self.bg_ascii.set_shape(self.background_effect)
        self._sync_effect_controls()

    def _apply_theme(self, palette_id: str, mode: str) -> None:
        """Switch themes without rebuilding the interface, then remember the choice."""
        self.theme_id, self.theme_mode = palette_id, mode
        self._repaint_theme()
        self._persist_env(THEME_KEY, palette_id)
        self._persist_env(THEME_MODE_KEY, mode)

    def _sync_background_palette(self) -> None:
        if getattr(self, "bg_ascii", None) is None:
            return
        ramp = theme.background_ramp()
        self.bg_ascii.set_palette(ramp, ramp[0])

    def _repaint_theme(self) -> None:
        """Re-draw the widgets that exist: stylesheet, native palettes, remembered inline colours."""
        theme.set_active(self.theme_id, self.theme_mode)
        self._sync_background_palette()
        self._theme_resolved = theme.resolve_mode(self.theme_mode)
        self.setStyleSheet(theme.render_qss())
        palette = theme.build_palette()
        application = QApplication.instance()
        if application is not None:
            application.setPalette(palette)
            application.setWindowIcon(_app_icon())
        # A minimized window shows its own icon on the taskbar, not the app's.
        self.setWindowIcon(application.windowIcon() if application else QIcon())
        central = self.centralWidget()
        for widget in (self, central) if central else (self,):
            widget.setPalette(palette)
        theme.repolish(self)
        self._sync_theme_controls()
        self._refresh_chat_backdrop()

    def _sync_theme_controls(self) -> None:
        """Keep the pickers showing what is actually applied, including Windows' own mode."""
        if not hasattr(self, "theme_choices"):
            return
        for palette_id, choice in self.theme_choices.items():
            choice.set_mode(self._theme_resolved)
            choice.setSelected(palette_id == self.theme_id)
        self.theme_mode_select.blockSignals(True)
        self.theme_mode_select.setCurrentIndex(theme.MODE_CHOICES.index(self.theme_mode))
        self.theme_mode_select.blockSignals(False)
        self._sync_effect_controls()

    def _page_shell(self, title: str, subtitle: QWidget | None = None) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(*PAGE_MARGINS)
        outer.setSpacing(theme.SPACING["s_inner"])
        # Header band: title on the left, the chat toggle in the corner
        header_band, header_row = _header_band(title)
        page_chat_btn = _svg_button("chat-bubble-typing-oval.svg", "${accent}")
        page_chat_btn.setToolTip("Buka Chat AI")
        page_chat_btn.clicked.connect(self._toggle_chat)
        _add_corner(header_row, page_chat_btn)
        if subtitle is not None:
            header_band.addWidget(subtitle)
        outer.addLayout(header_band)
        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 12, 0)
        layout.setSpacing(12)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        return page, layout

    @staticmethod
    def _card(title: str) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        heading = QLabel(title.upper())
        heading.setObjectName("cardHeading")
        card_layout.addWidget(heading)
        return card

    @staticmethod
    def _section_card(title: str, icon: str) -> QFrame:
        """Create a modern section card with icon header.
        
        icon can be an emoji string or a path to an SVG or PNG file.
        """
        card = QFrame()
        card.setObjectName("sectionCard")
        theme.elevate(card)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(0, 0, 0, 0)

        # Header row with icon + title
        header = QHBoxLayout()
        header.setSpacing(10)
        icon_label = QLabel()
        icon_label.setObjectName("sectionIcon")
        icon_label.setFixedSize(32, 32)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        
        # Check if icon is a file path (SVG or PNG)
        if icon.endswith(".svg"):
            theme.paint_svg_glyph(icon_label, icon, "${accent}", 28)
        elif icon.endswith(".png") and not QPixmap(icon).isNull():
            theme.paint_glyph(icon_label, icon, "${accent}", 28)
        else:
            icon_label.setText(icon)
        
        title_label = QLabel(title)
        title_label.setObjectName("sectionTitle")
        header.addWidget(icon_label)
        header.addWidget(title_label, 1)
        header.addStretch()
        card_layout.addLayout(header)

        # Divider
        divider = QFrame()
        divider.setObjectName("sectionDivider")
        divider.setFixedHeight(1)
        card_layout.addWidget(divider)

        return card

    @staticmethod
    def _setting_item(label: str, description: str, widget: QWidget) -> QWidget:
        """Create a modern setting item with label, description, and widget."""
        container = QWidget()
        container.setObjectName("settingItem")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # Top row: label + description
        top_row = QHBoxLayout()
        lbl = QLabel(label)
        lbl.setObjectName("settingLabel")
        top_row.addWidget(lbl, 1)
        if description:
            desc = QLabel(description)
            desc.setObjectName("settingDesc")
            top_row.addWidget(desc)
        layout.addLayout(top_row)

        # Widget row - only add if widget is not None
        if widget is not None:
            widget_row = QHBoxLayout()
            widget_row.addWidget(widget, 1)
            layout.addLayout(widget_row)

        return container

    @staticmethod
    def _status_badge(text: str, active: bool) -> StatusBadge:
        """A themed dot and a sentence: the state first, then the reason for it."""
        badge = StatusBadge(text, active)
        badge.setContentsMargins(4, 2, 4, 2)
        return badge

    @staticmethod
    def _quota_bar(used: int, limit: int) -> QWidget:
        """Create a quota usage bar with label."""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # Progress bar
        bar = QProgressBar()
        bar.setObjectName("quotaBar")
        bar.setRange(0, limit)
        bar.setValue(used)
        bar.setFixedHeight(8)
        bar.setTextVisible(False)
        layout.addWidget(bar, 1)

        # Label
        label = QLabel(f"{used}/{limit}")
        label.setObjectName("quotaLabel")
        layout.addWidget(label)

        return container

    @staticmethod
    def _metric(value: str, label: str) -> QFrame:
        frame = QFrame()
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(0, 4, 20, 8)
        value_label = QLabel(value)
        value_label.setObjectName("metricValue")
        value_label.setProperty("metric", label)
        caption = QLabel(label)
        caption.setObjectName("muted")
        layout.addWidget(value_label)
        layout.addWidget(caption)
        return frame

    @staticmethod
    def _schedule_row(entry: ScheduleEntry) -> QWidget:
        row = QFrame()
        row.setObjectName("scheduleRow")
        layout = QHBoxLayout(row)
        time = QLabel(f"{format_time(entry.start)} - {format_time(entry.end)}")
        time.setObjectName("timeLabel")
        name = QLabel()
        name.setTextFormat(Qt.TextFormat.RichText)
        theme.paint_rich_text(name, f"{entry.title}\n<span style='color:#667085'>{entry.location}</span>")
        chip = QLabel(entry.kind)
        chip.setObjectName("chip")
        layout.addWidget(time)
        layout.addWidget(name, 1)
        layout.addWidget(chip)
        return row

    @staticmethod
    def _free_slot(title: str, duration: str) -> QWidget:
        row = QFrame()
        row.setObjectName("freeSlot")
        layout = QHBoxLayout(row)
        label = QLabel(f"<b>{title}</b>  |  {duration}")
        layout.addWidget(label)
        return row

    @staticmethod
    def _suggestion_row(duration: str, title: str, reason: str) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 2, 0, 2)
        badge = QLabel(duration)
        badge.setObjectName("chip")
        text = QLabel()
        text.setTextFormat(Qt.TextFormat.RichText)
        theme.paint_rich_text(text, f"<b>{title}</b><br><span style='color:#667085'>{reason}</span>")
        layout.addWidget(badge)
        layout.addWidget(text, 1)
        return row

    @staticmethod
    def _simple_row(title: str, detail: str, chip_text: str | None = None) -> QWidget:
        row = QFrame()
        layout = QHBoxLayout(row)
        text = QLabel()
        text.setTextFormat(Qt.TextFormat.RichText)
        theme.paint_rich_text(text, f"<b>{title}</b><br><span style='color:#667085'>{detail}</span>")
        layout.addWidget(text, 1)
        if chip_text is not None:
            chip = QLabel(chip_text)
            chip.setObjectName("chip")
            layout.addWidget(chip)
        return row

    @staticmethod
    def _setting_row(label: str, widget: QWidget) -> QHBoxLayout:
        layout = QHBoxLayout()
        caption = QLabel(label)
        caption.setMinimumWidth(180)
        layout.addWidget(caption)
        layout.addWidget(widget, 1)
        return layout

    @staticmethod
    def _slider_row(label: str, minimum: int, maximum: int, value: int) -> tuple[QSlider, QLabel]:
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(minimum, maximum)
        slider.setValue(value)
        output = QLabel(f"{value} mnt")
        output.setMinimumWidth(60)
        slider.valueChanged.connect(lambda v: output.setText(f"{v} mnt"))
        return slider, output

    @staticmethod
    def _slider_layout(label: str, slider: QSlider, output: QLabel) -> QHBoxLayout:
        layout = QHBoxLayout()
        caption = QLabel(label)
        caption.setMinimumWidth(180)
        layout.addWidget(caption)
        layout.addWidget(slider, 1)
        layout.addWidget(output)
        return layout

    @staticmethod
    def _travel_mode_card(mode_key: str, mode_label: str, minutes: int, selected: bool) -> QFrame:
        """Create a travel mode selection card with label and example time."""
        class _ModeCard(QFrame):
            """Custom QFrame that emits clicked signal on mouse press."""
            def __init__(self, parent=None):
                super().__init__(parent)
                self._clicked_handler = None
            
            def mousePressEvent(self, event):
                if event.button() == Qt.MouseButton.LeftButton:
                    if self._clicked_handler:
                        self._clicked_handler()
                super().mousePressEvent(event)
        
        card = _ModeCard()
        card.setObjectName("travelModeCard" if not selected else "travelModeCardSelected")
        card.setCursor(Qt.CursorShape.PointingHandCursor)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 12, 16, 12)
        card_layout.setSpacing(4)
        
        mode_lbl = QLabel(mode_label)
        mode_lbl.setObjectName("travelModeLabel")
        card_layout.addWidget(mode_lbl)
        
        example_lbl = QLabel(f"contoh {minutes} mnt")
        example_lbl.setObjectName("travelModeExample")
        card_layout.addWidget(example_lbl)
        
        card._mode_key = mode_key  # type: ignore
        return card

    @staticmethod
    def _slider_with_buttons(label: str, description: str, minimum: int, maximum: int, value: int, setting_key: str) -> QWidget:
        """Create a slider row with +/- buttons and value label on the right."""
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        
        # Top row: label + value
        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        
        label_col = QVBoxLayout()
        label_col.setSpacing(2)
        title_lbl = QLabel(label)
        title_lbl.setObjectName("travelSliderLabel")
        desc_lbl = QLabel(description)
        desc_lbl.setObjectName("travelSliderDesc")
        label_col.addWidget(title_lbl)
        label_col.addWidget(desc_lbl)
        
        top_row.addLayout(label_col, 1)
        
        value_lbl = QLabel(f"{value} mnt")
        value_lbl.setObjectName("travelSliderValue")
        top_row.addWidget(value_lbl)
        
        layout.addLayout(top_row)
        
        # Slider row: minus button + slider + plus button
        slider_row = QHBoxLayout()
        slider_row.setSpacing(8)
        
        minus_btn = _svg_glyph_button("subtract-1.svg", "${accent}", 14, "travelSliderBtn")

        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(minimum, maximum)
        slider.setValue(value)
        slider.setObjectName("travelSlider")

        plus_btn = _svg_glyph_button("add-1.svg", "${accent}", 14, "travelSliderBtn")
        
        slider_row.addWidget(minus_btn)
        slider_row.addWidget(slider, 1)
        slider_row.addWidget(plus_btn)
        layout.addLayout(slider_row)
        
        # Range labels
        range_row = QHBoxLayout()
        range_row.setSpacing(8)
        min_lbl = QLabel(f"{minimum} mnt")
        min_lbl.setObjectName("travelSliderRange")
        max_lbl = QLabel(f"{maximum} mnt")
        max_lbl.setObjectName("travelSliderRange")
        range_row.addWidget(min_lbl)
        range_row.addStretch(1)
        range_row.addWidget(max_lbl)
        layout.addLayout(range_row)
        
        # Connect signals
        def update_value(v):
            value_lbl.setText(f"{v} mnt")
        
        slider.valueChanged.connect(update_value)
        minus_btn.clicked.connect(lambda: slider.setValue(slider.value() - 1))
        plus_btn.clicked.connect(lambda: slider.setValue(slider.value() + 1))
        
        container._slider = slider  # type: ignore
        container._value_label = value_lbl  # type: ignore
        container._setting_key = setting_key  # type: ignore
        return container

    # === Today page v2 helpers ===

    def _today_heading(self, text: str, glyph: str | None = None) -> tuple[QHBoxLayout, QLabel]:
        """A card's caption row: the glyph that names the card, then the caption itself."""
        row = QHBoxLayout()
        row.setSpacing(8)
        row.setContentsMargins(0, 0, 0, 0)
        if glyph:
            row.addWidget(_svg_glyph(glyph, "${accent}", 16))
        label = QLabel(text)
        label.setObjectName("todayLabel")
        row.addWidget(label)
        row.addStretch()
        return row, label

    @staticmethod
    def _big_metric(value: str, label: str) -> QFrame:
        """Big metric widget: large time value + small label."""
        frame = QFrame()
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        val = QLabel(value)
        val.setObjectName("todayBigValue")
        cap = QLabel(label)
        cap.setObjectName("todayInfo")
        layout.addWidget(val)
        layout.addWidget(cap)
        return frame

    def _timeline_bars(self, travel: int | None = None) -> QFrame:
        """Timeline bars: prep, travel, buffer, and early-arrival segments."""
        container = QFrame()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 6, 0, 4)
        layout.setSpacing(3)
        if travel is None:
            travel, _ = self._resolve_travel_minutes()
        prep = max(0, self.prep_minutes)
        buffer = max(0, self.travel_buffer)
        early = max(0, self.arrival_buffer)
        segments = [
            ("Bersiap", f"{prep} mnt", prep),
            ("Perjalanan", f"{travel} mnt", travel),
            ("Buffer", f"{buffer} mnt", buffer),
        ]
        if early > 0:
            segments.append(("Tiba awal", f"{early} mnt", early))
        segments = [seg for seg in segments if seg[2] > 0]
        total = sum(minutes for *_, minutes in segments) or 1

        for position, (name, dur, minutes) in enumerate(segments):
            seg = QFrame()
            seg_layout = QVBoxLayout(seg)
            seg_layout.setContentsMargins(0, 0, 0, 0)
            seg_layout.setSpacing(2)
            bx = QFrame()
            bx.setObjectName("todayTimelineBx")
            theme.paint_ramp(bx, "background: ${step}; border-radius: ${r_md};", position, len(segments))
            bx.setFixedHeight(44)
            bx_layout = QHBoxLayout(bx)
            bx_layout.setContentsMargins(10, 0, 10, 0)
            bx_name = QLabel(f"<b>{name}</b>")
            bx_name.setObjectName("todayTimelineName")
            bx_dur = QLabel(f"  {dur}")
            bx_dur.setObjectName("todayTimelineDur")
            bx_layout.addWidget(bx_name)
            bx_layout.addWidget(bx_dur)
            bx_layout.addStretch()
            seg_layout.addWidget(bx)
            # Time labels will be updated by _set_today_metric
            tm = QLabel("--:--")
            tm.setObjectName("todayInfo")
            seg_layout.addWidget(tm)
            # Proportional stretch based on percentage of total
            stretch = max(1, round(minutes / total * 100))
            layout.addWidget(seg, stretch=stretch)
        return container

    @staticmethod
    def _toggle_switch(label: str, time: str) -> QWidget:
        """Reminder row on the Hari ini page: pill switch, caption and time."""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        toggle = PillToggle(True)
        text = QLabel(label)
        text.setObjectName("todayToggleText")
        tm = QLabel(time)
        tm.setObjectName("todayToggleTime")
        layout.addWidget(toggle)
        layout.addWidget(text)
        layout.addWidget(tm)
        container._time_label = tm  # type: ignore
        return container

    def _rebuild_today_schedule_rows(self, travel: int | None = None) -> None:
        """Today's rows, read from the saved schedule.

        The gap and the journey home used to be typed in from the mockup, so the card
        kept showing 11:40 - 13:30 no matter what the schedule said.
        """
        if not hasattr(self, "schedule_rows_container"):
            return
        while self.schedule_rows_container.count():
            child = self.schedule_rows_container.takeAt(0)
            if child.widget():
                child.widget().deleteLater()
        if travel is None:
            travel, _ = self._resolve_travel_minutes()
        today = INDONESIAN_DAYS[datetime.now(JAKARTA).weekday()]
        source = self.schedule if getattr(self, "schedule", None) else SCHEDULE
        entries = sorted(
            (entry for entry in source if entry.day == today),
            key=lambda entry: entry.start,
        )
        self._free_slot_minutes = 0
        self._today_rows: list[tuple[QWidget, int, int]] = []
        previous_end: int | None = None
        for entry in entries:
            if previous_end is not None and entry.start - previous_end >= FREE_SLOT_MINUTES:
                slot_text = f"{format_time(previous_end)} – {format_time(entry.start)}"
                slot_row = self._today_free_slot(slot_text, entry.start - previous_end)
                self.schedule_rows_container.addWidget(slot_row)
                self._today_rows.append((slot_row, previous_end, entry.start))
                if not self._free_slot_minutes:
                    self._free_slot_minutes = entry.start - previous_end
            event_row = self._today_schedule_row(entry)
            self.schedule_rows_container.addWidget(event_row)
            self._today_rows.append((event_row, entry.start, entry.end))
            previous_end = entry.end if previous_end is None else max(previous_end, entry.end)
        if entries:
            depart = entries[-1].end
            return_row = self._today_return_row(depart, travel)
            self.schedule_rows_container.addWidget(return_row)
            self._today_rows.append((return_row, depart, depart + travel))
        else:
            empty = QLabel("Tidak ada acara hari ini.")
            empty.setObjectName("todayInfo")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setWordWrap(True)
            empty.setMinimumWidth(1)
            empty.setFixedHeight(40)
            self.schedule_rows_container.addWidget(empty)
        # The AI prompt quotes this number, so it has to be the very gap the card shows.
        self._suggestion_slot_minutes = (
            self._free_slot_minutes or DEFAULT_SUGGESTION_SLOT_MINUTES
        )
        self._sync_active_row()

    @staticmethod
    def _today_date_text() -> str:
        now = datetime.now(JAKARTA)
        return (
            f"{INDONESIAN_DAYS[now.weekday()]}, {now.day} "
            f"{INDONESIAN_MONTHS[now.month - 1]} {now.year}"
        )

    def _sync_active_row(self) -> None:
        """Move the accent highlight onto whichever row the clock is inside.

        A Waktu senggang row is a row like any other here: at 12:35 the gap between two
        classes is what is happening, not the class that follows it. Rows are only
        rebuilt when the schedule changes, so this flips a property and re-polishes;
        rebuilding every minute would throw the hover state away.
        """
        date_label = getattr(self, "_today_date_label", None)
        if date_label is not None:
            date_text = self._today_date_text()
            if date_label.text() != date_text:
                date_label.setText(date_text)
        rows = getattr(self, "_today_rows", [])
        if not rows:
            return
        now = datetime.now(JAKARTA)
        minutes = now.hour * 60 + now.minute
        active = next((row for row, start, end in rows if start <= minutes < end), None)
        if active is None:
            # Nothing is running, so the row worth watching is the next one coming up.
            active = next((row for row, start, _ in rows if start > minutes), None)
        for row, _, _ in rows:
            state = row is active
            if row.property("active") == state:
                continue
            row.setProperty("active", state)
            time_label = row.findChild(QLabel, "todaySchedTime")
            if time_label is not None:
                time_label.setProperty("active", state)
            bar = row.findChild(QFrame, "todayRowBar")
            if bar is not None:
                bar.setProperty("active", state)
            chip = row.findChild(QLabel, "todayChipText")
            if chip is not None:
                chip.setText("Sekarang" if state else str(chip.property("kind")))
            theme.repolish(row)

    def _today_card_scroll(self) -> SmoothScrollArea:
        """A card's row list scrolls inside the card, so the card itself never
        grows past the row height and never gets cut by the page fold."""
        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Ignored vertically: the card, not the rows, decides the height; otherwise
        # the tallest list inflates the page's size hint and the page itself scrolls.
        scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        return scroll

    def _today_row_shell(self, object_name: str) -> tuple[QFrame, QHBoxLayout]:
        """Scaffolding every Jadwal Hari Ini row shares: a 4px gutter bar, then the content.

        The bar is inset from the corners because Qt clips a widget's own background to
        its radius, not its children, so a full-height bar would square off the corners.
        """
        row = QFrame()
        row.setObjectName(object_name)
        outer = QHBoxLayout(row)
        outer.setContentsMargins(0, 6, 6, 0)
        outer.setSpacing(theme.SPACING["s_inline"])
        bar = QFrame()
        bar.setObjectName("todayRowBar")
        bar.setFixedWidth(4)
        outer.addWidget(bar)
        inner = QHBoxLayout()
        outer.addLayout(inner, 1)
        inner.setContentsMargins(0, 10, theme.SPACING["s_block"], theme.SPACING["s_block"])
        inner.setSpacing(theme.SPACING["s_block"])
        return row, inner

    def _today_schedule_row(self, entry: ScheduleEntry) -> QWidget:
        """Schedule row for today page with status chip."""
        row, layout = self._today_row_shell("todaySchedRow")
        # Time
        tc = QLabel(f"{format_time(entry.start)}\n{format_time(entry.end)}")
        tc.setObjectName("todaySchedTime")
        layout.addWidget(tc, 0, Qt.AlignmentFlag.AlignTop)
        # Content
        content = QVBoxLayout()
        content.setSpacing(2)
        title = QLabel(entry.title)
        title.setObjectName("todaySchedTitle")
        title.setWordWrap(True)
        title.setMinimumWidth(1)
        content.addWidget(title)
        loc = QLabel(entry.location)
        loc.setObjectName("todayInfo")
        loc.setWordWrap(True)
        loc.setMinimumWidth(1)
        content.addWidget(loc)
        layout.addLayout(content, 1)
        # Chip
        chip_frame = QFrame()
        chip_frame.setObjectName("todayChip")
        chip_frame.setFrameShape(QFrame.Shape.Box)
        chip_layout = QHBoxLayout(chip_frame)
        chip_layout.setContentsMargins(10, 4, 10, 4)
        chip_lbl = QLabel(entry.kind)
        chip_lbl.setObjectName("todayChipText")
        chip_lbl.setProperty("kind", entry.kind)
        chip_layout.addWidget(chip_lbl)
        layout.addWidget(chip_frame, 0, Qt.AlignmentFlag.AlignTop)
        return row

    def _today_free_slot(self, slot_text: str, minutes: int) -> QWidget:
        """Waktu senggang row: an ordinary row whose title says the time is unclaimed."""
        row, inner = self._today_row_shell("todayFreeSlot")
        tc = QLabel(slot_text.replace(" – ", "\n"))
        tc.setObjectName("todaySchedTime")
        inner.addWidget(tc, 0, Qt.AlignmentFlag.AlignTop)
        content = QVBoxLayout()
        content.setSpacing(2)
        title = QLabel("Waktu senggang")
        title.setObjectName("todaySchedTitle")
        title.setWordWrap(True)
        title.setMinimumWidth(1)
        content.addWidget(title)
        dur = QLabel(self._duration_text(minutes))
        dur.setObjectName("todayInfo")
        dur.setWordWrap(True)
        dur.setMinimumWidth(1)
        content.addWidget(dur)
        inner.addLayout(content, 1)
        chip_frame = QFrame()
        chip_frame.setObjectName("todayChip")
        chip_frame.setFrameShape(QFrame.Shape.Box)
        chip_layout = QHBoxLayout(chip_frame)
        chip_layout.setContentsMargins(10, 4, 10, 4)
        chip_lbl = QLabel("Senggang")
        chip_lbl.setObjectName("todayChipText")
        chip_lbl.setProperty("kind", "Senggang")
        chip_layout.addWidget(chip_lbl)
        inner.addWidget(chip_frame, 0, Qt.AlignmentFlag.AlignTop)
        return row

    def _today_return_row(self, depart: int, travel: int) -> QWidget:
        """Perjalanan pulang row, timed from the day's last event and the current estimate."""
        arrive = depart + travel
        row, layout = self._today_row_shell("todaySchedRow")
        tc = QLabel(f"{format_time(depart)}\n→ {format_time(arrive)}")
        tc.setObjectName("todaySchedTime")
        layout.addWidget(tc, 0, Qt.AlignmentFlag.AlignTop)
        content = QVBoxLayout()
        content.setSpacing(2)
        title = QLabel("Perjalanan pulang")
        title.setObjectName("todaySchedTitle")
        title.setWordWrap(True)
        title.setMinimumWidth(1)
        content.addWidget(title)
        detail = QLabel(
            f"{self.transport_mode} · {travel} mnt · perkiraan tiba di rumah {format_time(arrive)}"
        )
        detail.setObjectName("todayInfo")
        detail.setWordWrap(True)
        detail.setMinimumWidth(1)
        content.addWidget(detail)
        layout.addLayout(content, 1)
        chip_frame = QFrame()
        chip_frame.setObjectName("todayChip")
        chip_frame.setFrameShape(QFrame.Shape.Box)
        chip_layout = QHBoxLayout(chip_frame)
        chip_layout.setContentsMargins(10, 4, 10, 4)
        chip_lbl = QLabel("Estimasi")
        chip_lbl.setObjectName("todayChipText")
        chip_lbl.setProperty("kind", "Estimasi")
        chip_layout.addWidget(chip_lbl)
        layout.addWidget(chip_frame, 0, Qt.AlignmentFlag.AlignTop)
        return row

    @staticmethod
    def _today_suggestion_row(
        duration: str,
        title: str,
        reason: str,
        add_state=None,
        on_add=None,
    ) -> QWidget:
        """Suggestion row for today page: one block per idea, its duration ahead of the text."""
        return _SuggestionItem(duration, title, reason, add_state, on_add)

    def _render_suggestions(
        self,
        recommendations: list[ActivityRecommendation],
        source_label: str,
    ) -> None:
        """Render validated recommendations and show their estimated total duration."""
        if not hasattr(self, "suggestions_container"):
            return
        self._clear_suggestion_skeleton()
        self._clear_suggestion_rows()
        self._suggestion_items = []
        self._suggestion_titles = {
            str(recommendation.title).strip() for recommendation in recommendations
        }
        total = 0
        for recommendation in recommendations:
            total += recommendation.duration_minutes
            item = self._today_suggestion_row(
                str(recommendation.duration_minutes),
                recommendation.title,
                recommendation.reason,
                add_state=self._suggestion_add_state,
                on_add=self._add_suggestion_to_todos,
            )
            self.suggestions_container.addWidget(item)
            self._suggestion_items.append(item)
        if self._suggestion_fit_info is not None:
            self._suggestion_fit_info.setText(f"Total {total} menit · {source_label}")
            self._suggestion_fit_info.setToolTip("")

    def _suggestion_add_state(self, title: str) -> str:
        """Hover state of a suggestion's add button: free slot, duplicate, or full."""
        clean = title.strip().casefold()
        todos = self.todo_repository.list_todos()
        if any(todo.text.strip().casefold() == clean and not todo.completed for todo in todos):
            return "exists"
        now = datetime.now(JAKARTA)
        horizon = now + timedelta(days=1)
        wajib = 0
        for task in self.task_service.list_tasks():
            if task.is_completed or task.due_at is None:
                continue
            due = task.due_at.astimezone(JAKARTA) if task.due_at.tzinfo else task.due_at.replace(tzinfo=JAKARTA)
            if due <= horizon:
                wajib += 1
        if len(todos) >= MAX_ITEMS - wajib:
            return "full"
        return "add"

    def _add_suggestion_to_todos(self, title: str) -> None:
        clean = title.strip()
        if not clean or self._suggestion_add_state(clean) != "add":
            return
        self.todo_repository.add(clean, datetime.now(JAKARTA).date().isoformat())
        self._refresh_today_tasks()

    def _clear_suggestion_rows(self) -> None:
        """Drop every row the suggestions container holds."""
        while self.suggestions_container.count():
            item = self.suggestions_container.takeAt(0)
            widget = item.widget()
            if widget:
                # takeAt leaves the widget parented and painting at its old
                # geometry until deleteLater runs, on top of the fresh rows.
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _show_suggestion_skeleton(self) -> None:
        """Hold the card's shape while the model writes: three rows, no words yet.

        The titles already on screen are kept in ``_suggestion_titles`` because
        "Saran lain" sends them to the model as the set to avoid; blanking them
        here would make the rotation ask for the same three ideas again.
        """
        if not hasattr(self, "suggestions_container"):
            return
        self._clear_suggestion_skeleton()
        self._clear_suggestion_rows()
        self._suggestion_items = []
        skeleton = QFrame()
        layout = QVBoxLayout(skeleton)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACING["s_inline"])
        for _ in range(3):
            row, bars = self._suggestion_skeleton_row()
            layout.addWidget(row)
            self._skeleton_bars.extend(bars)
        self.suggestions_container.addWidget(skeleton)
        self._suggestion_skeleton = skeleton
        if self._suggestion_fit_info is not None:
            self._suggestion_fit_info.setVisible(False)
        if self._skeleton_timer is None:
            self._skeleton_timer = QTimer(self)
            self._skeleton_timer.timeout.connect(self._pulse_skeleton_bars)
        self._skeleton_timer.start(SKELETON_PULSE_MS)

    def _clear_suggestion_skeleton(self) -> None:
        """Stop the pulse and free the placeholders; every finish path runs this."""
        if self._skeleton_timer is not None:
            self._skeleton_timer.stop()
        self._skeleton_bars = []
        skeleton, self._suggestion_skeleton = self._suggestion_skeleton, None
        if skeleton is not None:
            self.suggestions_container.removeWidget(skeleton)
            skeleton.setParent(None)
            skeleton.deleteLater()
        if self._suggestion_fit_info is not None:
            self._suggestion_fit_info.setVisible(True)

    def _pulse_skeleton_bars(self) -> None:
        self._skeleton_lit = not self._skeleton_lit
        for bar in self._skeleton_bars:
            bar.setProperty("lit", self._skeleton_lit)
            theme.repolish(bar)

    @staticmethod
    def _suggestion_skeleton_row() -> tuple[QFrame, list[QFrame]]:
        """The suggestion row's own geometry with the text left out."""
        row = QFrame()
        row.setObjectName("todaySugSkeleton")
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(*(theme.SPACING["s_block"],) * 4)
        layout.setSpacing(theme.SPACING["s_inner"])
        chip = SkeletonBar(21, 54, True)
        layout.addWidget(chip, 0, Qt.AlignmentFlag.AlignTop)
        content = QVBoxLayout()
        content.setSpacing(6)
        bars = [chip]
        for height, width in ((15, 220), (11, 420), (11, 250)):
            bar = SkeletonBar(height, width)
            content.addWidget(bar)
            bars.append(bar)
        layout.addLayout(content, 1)
        return row, bars

    def _recommendation_cache_key(self) -> str:
        provider_name = self.ai_provider_name
        model_name = self.ollama_provider.model if self.local_llm_enabled else ""
        return recommendation_context_key(
            self.context_builder,
            self._suggestion_slot_minutes,
            provider_name,
            model_name,
        )

    def _recommendation_cache_keys(self) -> list[str]:
        """Return the provider/model-neutral key plus legacy exact keys."""
        current = self._recommendation_cache_key()
        keys = [current]
        legacy_combinations = (
            ("Ollama", "qwen3.5-0.8b"),
            ("Ollama", "qwen3.5-4b"),
            ("Gemini", ""),
        )
        for provider_name, model_name in legacy_combinations:
            legacy = legacy_recommendation_context_key(
                self.context_builder,
                self._suggestion_slot_minutes,
                provider_name,
                model_name,
            )
            if legacy not in keys:
                keys.append(legacy)
        return keys

    def _restore_saved_recommendations(self) -> None:
        """Restore generated recommendations without asking the provider again."""
        cached = None
        for cache_key in self._recommendation_cache_keys():
            cached = self.recommendation_repository.get(cache_key)
            if cached is not None:
                break
        if cached is None:
            cached = self.recommendation_repository.get_latest()
        if cached is None:
            return
        recommendations, provider_name, model_name = cached
        suffix = f" · {model_name}" if model_name else ""
        self._render_suggestions(
            recommendations,
            f"Saran tersimpan · {provider_name}{suffix}",
        )

    def _set_suggestion_busy(self, busy: bool) -> None:
        """Lock the suggestion action and swap the list for a skeleton."""
        if self._suggestion_other_button is not None:
            self._suggestion_other_button.setEnabled(not busy)
        if busy:
            self._show_suggestion_skeleton()
        else:
            self._clear_suggestion_skeleton()

    def _request_ai_recommendations(self, rotate: bool = False) -> None:
        """Request task-based recommendations, falling back locally if needed.

        ``rotate`` is the "Saran lain" click: the titles already on screen go into
        the prompt as the set to avoid and the sample is warmed up, because at
        temperature 0.2 the same model on the same context returns the same three
        items.
        """
        if self.recommendation_worker and self.recommendation_worker.isRunning():
            return
        tasks = self.task_service.list_tasks()
        fallback = fallback_recommendations(tasks, self._suggestion_slot_minutes)
        provider = self.ai_provider
        if provider is None:
            self._render_suggestions(fallback, "Saran adaptif dari tugas dan waktu luang")
            return
        task_titles = {task.title.strip() for task in tasks if not task.is_completed}
        self._set_suggestion_busy(True)
        self.recommendation_worker = RecommendationWorker(
            provider,
            recommendation_prompt(
                self.context_builder,
                self._suggestion_slot_minutes,
                self._suggestion_titles if rotate else (),
            ),
            task_titles,
            self._suggestion_slot_minutes,
            self.ai_provider_name,
            server=self.ollama_server if self.local_llm_enabled else None,
            local_still_wanted=lambda: self.local_llm_enabled,
            temperature=0.9 if rotate else 0.2,
            system=RECOMMENDATION_SYSTEM_PROMPT,
            parent=self,
        )
        self.recommendation_worker.finished_recommendations.connect(
            self._recommendations_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        self.recommendation_worker.finished.connect(self._recommendation_thread_finished)
        self.recommendation_worker.start()

    def _recommendations_finished(
        self, recommendations: list, error: str, provider_name: str
    ) -> None:
        if error or not recommendations:
            cached = self.recommendation_repository.get_latest()
            if cached is not None:
                cached_items, cached_provider, cached_model = cached
                suffix = f" · {cached_model}" if cached_model else ""
                self._render_suggestions(
                    cached_items,
                    f"Saran tersimpan · {cached_provider}{suffix}",
                )
                if self._suggestion_fit_info is not None and error:
                    self._suggestion_fit_info.setToolTip(error)
                return
            if error.startswith("AI_RESPONSE_INVALID:"):
                source_label = "Saran lokal (format respons AI tidak valid)"
                detail = error.removeprefix("AI_RESPONSE_INVALID:").strip()
            elif error == LOCAL_MODE_STOPPED_MESSAGE:
                source_label = "Saran lokal (permintaan dibatalkan)"
                detail = error
            elif provider_name == "Ollama":
                source_label = "Saran lokal (model lokal tidak tersedia)"
                detail = error
            else:
                source_label = "Saran lokal (AI belum tersedia)"
                detail = error
            self._render_suggestions(
                fallback_recommendations(
                    self.task_service.list_tasks(), self._suggestion_slot_minutes
                ),
                source_label,
            )
            if self._suggestion_fit_info is not None and detail:
                self._suggestion_fit_info.setToolTip(detail)
            return
        model_name = self.ollama_provider.model if provider_name == "Ollama" else ""
        self.recommendation_repository.save(
            self._recommendation_cache_key(),
            recommendations,
            provider_name,
            model_name,
        )
        self._render_suggestions(recommendations, f"Saran AI · {provider_name}")

    def _recommendation_thread_finished(self) -> None:
        self.recommendation_worker = None
        self._set_suggestion_busy(False)
        self._end_local_activity()

    def _on_moda_changed(self) -> None:
        """Handle moda transportasi button click on the Today page."""
        for btn in self.moda_buttons:
            if btn.isChecked():
                self._set_transport_mode(canonical_travel_key(btn.text()))
                break

    @staticmethod
    def _set_today_metric(metric_frame: QFrame, value: str) -> None:
        """Set the value label inside a _big_metric frame."""
        for child in metric_frame.findChildren(QLabel):
            if child.objectName() == "todayBigValue":
                child.setText(value)
                break

    def _update_timeline_times(self, *times: str) -> None:
        """Update the time labels below the timeline bars."""
        if not hasattr(self, "timeline_bars") or self.timeline_bars is None:
            return
        labels = self.timeline_bars.findChildren(QLabel, "todayInfo")
        for i, label in enumerate(labels):
            if i < len(times):
                label.setText(times[i])

    @staticmethod
    def _duration_text(minutes: int) -> str:
        """Format minutes as human-readable duration."""
        minutes = max(0, round(minutes))
        h = minutes // 60
        r = minutes % 60
        if h and r:
            return f"{h} jam {r} mnt"
        if h:
            return f"{h} jam"
        return f"{minutes} mnt"

    def _select_page(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        for button_index, button in enumerate(self.nav_buttons):
            button.setChecked(button_index == index)
        self.settings_button.setChecked(index == len(self.nav_buttons))
        _paint_nav_icons(self._sidebar)
        _paint_settings_icon(self.settings_button)
        self._refresh_chat_backdrop()

    def _open_task_dialog(self, initial_description: str = "") -> None:
        dialog = TaskDialog(self)
        if initial_description:
            dialog.description_input.setPlainText(initial_description)
        self.task_dialog = dialog
        if dialog.exec() == QDialog.DialogCode.Accepted:
            title, description, priority, due_at = dialog.values()
            self._save_dialog_task(title, description, priority, due_at)

    def _save_dialog_task(
        self, title: str, description: str, priority: int, due_at: datetime | None
    ) -> None:
        try:
            self.task_service.add_task(
                title,
                description=description,
                priority=priority,
                due_at=due_at,
            )
        except ValueError as error:
            self._set_task_form_status(str(error), error=True)
            self.task_input.setFocus()
            return
        except sqlite3.Error as error:
            self._set_task_form_status(
                f"Tugas tidak dapat disimpan ke SQLite: {error}", error=True
            )
            return
        self._set_task_form_status("Tugas berhasil ditambahkan.", error=False)
        self._refresh_tasks()

    def _sync_interval_changed(self, hours: int) -> None:
        """Save sync interval to .env and update the timer."""
        self.sync_timer.setInterval(hours * 60 * 60 * 1000)
        try:
            update_env_value(Path(__file__).resolve().parents[2] / ".env", SYNC_INTERVAL_KEY, str(hours))
        except OSError:
            pass  # Silently fail if .env is not writable

    def _sync_window_changed(self, days: int) -> None:
        """Save sync window days to .env and update the sync service."""
        if self.sync_service:
            self.sync_service.sync_window_days = days
        try:
            update_env_value(Path(__file__).resolve().parents[2] / ".env", SYNC_WINDOW_KEY, str(days))
        except OSError:
            pass  # Silently fail if .env is not writable

    def _set_task_form_status(self, message: str, error: bool) -> None:
        self.task_form_status.setText(message)
        self.task_form_status.setProperty("error", error)
        self.task_form_status.style().unpolish(self.task_form_status)
        self.task_form_status.style().polish(self.task_form_status)

    def _update_task_subtitle(self) -> None:
        """Update the task page subtitle with the last sync time."""
        if not hasattr(self, "task_subtitle"):
            return
        self.task_subtitle.setText(f"Sinkron OLU: {self._last_sync_label()}")

    def _refresh_tasks(self) -> None:
        if not hasattr(self, "task_list_layout"):
            return

        now = datetime.now(JAKARTA)
        tasks = self.task_service.list_tasks()

        # Apply search filter
        query = self.task_search_input.text().strip().lower()
        if query:
            tasks = [t for t in tasks if query in (t.title + " " + t.course + " " + t.description).lower()]

        # Apply source filter
        src_idx = self.task_source_select.currentIndex()
        if src_idx == 1:
            tasks = [t for t in tasks if t.source == "olu"]
        elif src_idx == 2:
            tasks = [t for t in tasks if t.source != "olu"]

        # Separate open and done
        open_tasks = [t for t in tasks if not t.is_completed]
        done_tasks = [t for t in tasks if t.is_completed]

        # Sort
        sort_by_prio = self.task_sort_select.currentIndex() == 1
        prio_rank = {"Tinggi": 0, "Sedang": 1, "Rendah": 2}
        if sort_by_prio:
            open_tasks.sort(key=lambda t: (prio_rank.get(_auto_priority(t, now), 1), t.due_at or datetime.max.replace(tzinfo=JAKARTA)))
        else:
            open_tasks.sort(key=lambda t: t.due_at or datetime.max.replace(tzinfo=JAKARTA))
        done_tasks.sort(key=lambda t: t.due_at or datetime.min.replace(tzinfo=JAKARTA), reverse=True)

        # Update stats
        all_tasks = self.task_service.list_tasks()
        total = len(all_tasks)
        completed = sum(t.is_completed for t in all_tasks)
        pct = int(completed / total * 100) if total else 0
        self.stats_progress_val.setText(f"{completed} <small>dari {total} selesai</small>")
        self.stats_progress_bar.setValue(pct)

        attention = sum(1 for t in all_tasks if not t.is_completed and _group_key(t, now) in ("late", "today"))
        self.stats_attention_val.setText(f"{attention} <small>tugas</small>")

        week_count = sum(1 for t in all_tasks if not t.is_completed and _group_key(t, now) in ("today", "tmr", "week"))
        self.stats_week_val.setText(f"{week_count} <small>tugas</small>")
        self._refresh_sidebar()

        # Clear existing widgets
        while self.task_list_layout.count() > 0:
            item = self.task_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        # Group labels
        group_labels = {
            "late": ("Terlambat", True),
            "today": ("Hari ini", False),
            "tmr": ("Besok", False),
            "week": ("Minggu ini", False),
            "later": ("Nanti", False),
            "none": ("Tanpa tenggat", False),
        }

        # Filter by status
        show_open = self._task_filter != "done"
        show_done = self._task_filter != "open"

        # Group open tasks
        groups: dict[str, list[Task]] = {}
        for t in open_tasks:
            key = _group_key(t, now)
            if key == "done":
                continue
            groups.setdefault(key, []).append(t)

        if show_open:
            for key in ("late", "today", "tmr", "week", "later", "none"):
                group_tasks = groups.get(key, [])
                if not group_tasks:
                    continue
                label_text, is_late = group_labels[key]
                self._add_task_group(label_text, group_tasks, is_late, now)

        if show_done and done_tasks:
            self._add_task_group("Selesai", done_tasks, False, now)

        if not (show_open and open_tasks) and not (show_done and done_tasks):
            empty = QLabel("Tidak ada tugas yang cocok dengan filter.")
            empty.setObjectName("taskEmpty")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.task_list_layout.addWidget(empty)

    def _add_task_group(self, label: str, tasks: list, is_late: bool, now: datetime) -> None:
        """Add a group header and task cards with modern divider styling."""
        # Group divider for visual separation
        header_frame = QFrame()
        header_frame.setObjectName("taskGroupFrame")
        header = QHBoxLayout(header_frame)
        header.setContentsMargins(4, 18, 4, 8)
        header.setSpacing(10)
        grp_label = QLabel(label)
        grp_label.setObjectName("taskGroupLabel" if not is_late else "taskGroupLabelLate")
        header.addWidget(grp_label)
        count_chip = QLabel(str(len(tasks)))
        count_chip.setObjectName("taskCountChip")
        header.addWidget(count_chip)
        # Decorative line after count
        line = QFrame()
        line.setObjectName("taskGroupLine")
        line.setFixedHeight(1)
        line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        header.addWidget(line, 1)
        self.task_list_layout.addWidget(header_frame)

        for task in tasks:
            card = self._task_card_v2(task, now)
            self.task_list_layout.addWidget(card)
            self.task_list_layout.addSpacing(8)

        self.task_list_layout.addSpacing(4)

    def _task_card_v2(self, task: Task, now: datetime) -> QWidget:
        """Create a modern task card widget with polished layout."""
        card = QFrame()
        p = _auto_priority(task, now)
        gk = _group_key(task, now)
        if task.is_completed:
            card.setObjectName("taskCardDone")
        elif gk == "late":
            card.setObjectName("taskCardLate")
        elif gk in ("today",) and (task.due_at and (task.due_at - now).total_seconds() < 48 * 3600):
            card.setObjectName("taskCardWarning")
        else:
            card.setObjectName("taskCard")

        layout = QHBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(14)

        # Checkbox — rounded circle toggle
        check_frame = QFrame()
        check_frame.setObjectName("taskCheck" if not task.is_completed else "taskCheckDone")
        check_frame.setFixedSize(22, 22)
        check_layout = QHBoxLayout(check_frame)
        check_layout.setContentsMargins(0, 0, 0, 0)
        check_label = QLabel("✓" if task.is_completed else "")
        check_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        check_layout.addWidget(check_label)
        check_frame.setCursor(Qt.CursorShape.PointingHandCursor)
        check_frame.mousePressEvent = lambda e: self._toggle_task(task)
        layout.addWidget(check_frame, 0, Qt.AlignmentFlag.AlignTop)

        # Content — stacked vertically
        content = QVBoxLayout()
        content.setSpacing(5)

        # Title row
        title = QLabel(task.title)
        title.setWordWrap(True)
        title.setObjectName("taskCardTitle" if not task.is_completed else "taskCardTitleDone")
        content.addWidget(title)

        # Metadata row — compact info line
        meta = QHBoxLayout()
        meta.setSpacing(6)
        meta.setContentsMargins(0, 2, 0, 0)
        meta_parts = []
        if task.course:
            meta_parts.append(task.course)
        type_labels = {"assignment": "Tugas", "quiz": "Kuis", "event": "Acara"}
        kind = type_labels.get(task.event_type, "Tugas") if task.event_type else "Tugas"
        meta_parts.append(kind)
        if task.due_at:
            meta_parts.append(f"Tenggat {_format_due_short(task.due_at)}")
        meta_text = QLabel("  •  ".join(meta_parts))
        meta_text.setObjectName("taskMeta")
        meta_text.setWordWrap(True)
        meta.addWidget(meta_text)
        dur = _duration_text(task, now)
        if dur:
            rem_chip = QLabel(dur)
            rem_chip.setObjectName("taskCardChip" if gk != "late" else "taskCardChipLate")
            meta.addWidget(rem_chip)
        meta.addStretch()
        content.addLayout(meta)

        # Description (truncated)
        if task.description:
            desc = QLabel(clean_task_description(task.description)[:200])
            desc.setObjectName("taskCardDesc")
            desc.setWordWrap(True)
            desc.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            content.addWidget(desc)

        # Chips row: source + priority — pill-shaped badges
        chips = QHBoxLayout()
        chips.setSpacing(8)
        chips.setContentsMargins(0, 6, 0, 0)
        src_chip = QLabel("Dari OLU" if task.source == "olu" else "Manual")
        src_chip.setObjectName("taskCardChipOlu" if task.source == "olu" else "taskCardChip")
        chips.addWidget(src_chip)

        prio_suffix = " (otomatis)" if task.priority_source == "auto" else ""
        prio_chip = QLabel(f"● {p}{prio_suffix}")
        if p == "Tinggi":
            prio_chip.setObjectName("taskCardChipHigh")
        elif p == "Sedang":
            prio_chip.setObjectName("taskCardChipMed")
        else:
            prio_chip.setObjectName("taskCardChip")
        chips.addWidget(prio_chip)
        chips.addStretch()
        content.addLayout(chips)

        layout.addLayout(content, 1)

        # Actions column — aligned top-right
        actions = QVBoxLayout()
        actions.setSpacing(6)
        actions.setContentsMargins(0, 0, 0, 0)
        if task.external_url:
            open_btn = QPushButton("Buka OLU ↗")
            open_btn.setObjectName("taskLinkBtn")
            open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(task.external_url)))
            actions.addWidget(open_btn)

        del_btn = QPushButton("Hapus")
        del_btn.setObjectName("taskDelBtn")
        del_btn.clicked.connect(lambda: self._delete_task(task))
        actions.addWidget(del_btn)
        actions.addStretch()

        layout.addLayout(actions)
        return card

    def _save_sync_url(self) -> None:
        """Validate and persist the feed URL, applying it without restart."""
        try:
            url = validate_ical_url(self.sync_url_input.text())
            update_env_value(Path(__file__).resolve().parents[2] / ".env", FEED_ENV_KEY, url)
        except (OSError, ValueError) as error:
            return

        os.environ[FEED_ENV_KEY] = url
        self.sync_feed_url = url
        self.sync_url_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.sync_url_masked.setText(mask_url(url))
        # Update status badge
        if hasattr(self, "sync_status_badge"):
            self._set_badge(self.sync_status_badge, "Feed terkonfigurasi", True)
        self._configure_sync_service(url)

    @staticmethod
    def _set_badge(badge: StatusBadge, text: str, active: bool) -> None:
        """Re-point a status badge: the words change, the dot follows the state."""
        badge.setText(text)
        badge.set_active(active)

    @staticmethod
    def _persist_env(key: str, value: str) -> None:
        """Store one setting in .env and the live process environment."""
        try:
            update_env_value(Path(__file__).resolve().parents[2] / ".env", key, value)
        except OSError:
            pass
        os.environ[key] = value

    def _chat_note_text(self) -> str:
        if self.local_llm_enabled:
            return f"●  Ollama lokal aktif  ·  {self.ollama_provider.model}"
        if self.gemini_provider.configured:
            return "●  Gemini aktif"
        return "○  Mode demo lokal  ·  Gemini dan Ollama tidak aktif"

    @staticmethod
    def _dim_card(card: QFrame, dimmed: bool) -> None:
        """Darken a whole card; setEnabled() alone leaves its stylesheet colours alone."""
        card.setProperty("dimmed", dimmed)
        card.style().unpolish(card)
        card.style().polish(card)

    def _apply_ai_provider_state(self) -> None:
        """Keep provider widgets, badges and the chat note in sync with the choice."""
        local = self.local_llm_enabled
        if hasattr(self, "sidebar_status"):
            status_text, status_active = self._sidebar_status_text()
            self._set_badge(self.sidebar_status, status_text, status_active)
        if hasattr(self, "local_llm_toggle"):
            self.local_llm_toggle.blockSignals(True)
            self.local_llm_toggle.setChecked(local)
            self.local_llm_toggle.blockSignals(False)
        if hasattr(self, "ollama_panel"):
            self.ollama_panel.setEnabled(local)
        if hasattr(self, "gemini_panel"):
            self.gemini_panel.setEnabled(not local)
        if hasattr(self, "gemini_card"):
            self._dim_card(self.gemini_card, local)
        if hasattr(self, "provider_value"):
            if local:
                value_text = "Ollama (lokal)"
            elif self.gemini_provider.configured:
                value_text = "Google Gemini"
            else:
                value_text = "Belum ada (mode demo)"
            self.provider_value.setText(value_text)
        if hasattr(self, "ollama_status_badge"):
            if local:
                self._set_badge(self.ollama_status_badge, self._ollama_status_text, self._ollama_status_active)
            else:
                self._set_badge(self.ollama_status_badge, "Belum diaktifkan", False)
        if hasattr(self, "gemini_status_badge"):
            if local:
                self._set_badge(self.gemini_status_badge, "Dinonaktifkan (LLM lokal aktif)", False)
            else:
                self._set_badge(
                    self.gemini_status_badge,
                    "Gemini aktif" if self.gemini_provider.configured else "Mode demo lokal",
                    self.gemini_provider.configured,
                )
        if hasattr(self, "chat_demo_note"):
            self.chat_demo_note.setText(self._chat_note_text())

    def _set_local_llm_enabled(self, enabled: bool) -> None:
        """Turn the local provider on or off; Gemini is muted while it is on."""
        self.local_llm_enabled = bool(enabled)
        self._persist_env(LOCAL_LLM_KEY, "true" if enabled else "false")
        if enabled:
            self._ollama_status_text = "Menunggu pemakaian pertama"
            self._ollama_status_active = False
        else:
            self._local_idle_timer.stop()
            self.ollama_server.stop()
        self._apply_ai_provider_state()

    def _save_ollama_settings(self) -> None:
        url = self.ollama_url_input.text().strip() or DEFAULT_OLLAMA_URL
        model = self.ollama_model_combo.currentText().strip() or DEFAULT_OLLAMA_MODEL
        self.ollama_server.stop()
        self.ollama_provider = OllamaProvider(url, model)
        self.ollama_server = OllamaServer(self.ollama_provider.base_url, log_path=self.ollama_server.log_path)
        self.ollama_url_input.setText(self.ollama_provider.base_url)
        self._ollama_status_text = "Menunggu pemakaian pertama"
        self._ollama_status_active = False
        self._persist_env(OLLAMA_URL_KEY, self.ollama_provider.base_url)
        self._persist_env(OLLAMA_MODEL_KEY, self.ollama_provider.model)
        self._apply_ai_provider_state()

    def _save_ollama_idle_minutes(self, minutes: int) -> None:
        self.ollama_idle_minutes = env_minutes(str(minutes), default=DEFAULT_IDLE_MINUTES)
        self._persist_env(OLLAMA_IDLE_KEY, str(self.ollama_idle_minutes))
        self._end_local_activity()

    def _on_ollama_model_picked(self, model: str) -> None:
        chosen = model.strip()
        if not chosen or chosen == self.ollama_provider.model:
            return
        previous = self.ollama_provider
        self.ollama_provider = OllamaProvider(previous.base_url, chosen)
        self._persist_env(OLLAMA_MODEL_KEY, chosen)
        if self.ollama_server.owned:
            # Without this the model just replaced keeps its VRAM for the server's
            # own keep_alive (5 minutes), so a 4b and a 0.8b load sit side by side.
            previous.unload(previous.model)
        self._apply_ai_provider_state()

    def _refresh_ollama_models(self) -> None:
        if self.ollama_models_worker and self.ollama_models_worker.isRunning():
            return
        self._ollama_status_text = "Menyalakan server lokal..."
        self._ollama_status_active = False
        self._local_idle_timer.stop()
        self._apply_ai_provider_state()
        self.ollama_models_worker = OllamaModelsWorker(
            self.ollama_provider,
            self,
            server=self.ollama_server,
            local_still_wanted=lambda: self.local_llm_enabled,
        )
        self.ollama_models_worker.finished_models.connect(
            self._ollama_models_ready, Qt.ConnectionType.QueuedConnection
        )
        self.ollama_models_worker.start()

    def _ollama_models_ready(self, models: list, error: str) -> None:
        self.ollama_models_worker = None
        if error == LOCAL_MODE_STOPPED_MESSAGE:
            # The user switched back to Gemini mid-refresh: keep the list as it is.
            self._apply_ai_provider_state()
            return
        available = [str(name) for name in models]
        wanted = self.ollama_provider.model
        # A hand-typed 'foo:latest' is the same model as 'foo' for Ollama.
        wanted_key = wanted[: -len(":latest")] if wanted.endswith(":latest") else wanted
        listed = available.copy()
        if wanted_key and wanted_key not in listed:
            listed.insert(0, wanted_key)
        self.ollama_model_combo.blockSignals(True)
        self.ollama_model_combo.clear()
        self.ollama_model_combo.addItems(listed or [wanted_key])
        self.ollama_model_combo.setCurrentText(wanted)
        self.ollama_model_combo.blockSignals(False)

        if error:
            self._ollama_status_active = False
            if error == FOREIGN_SERVER_MESSAGE:
                self._ollama_status_text = "Server lain sedang jalan"
            else:
                self._ollama_status_text = "Server tidak terjangkau"
            self.ollama_status_badge.setToolTip(error)
        elif wanted_key not in available:
            self._ollama_status_text = (
                f"Model '{wanted_key}' belum ada di server ({len(available)} model terlihat)"
            )
            self._ollama_status_active = False
            self.ollama_status_badge.setToolTip(
                "Impor GGUF-nya ke Ollama atau pilih model lain pada daftar di atas."
            )
        else:
            self._ollama_status_text = f"Server lokal aktif · {len(available)} model"
            self._ollama_status_active = True
            self.ollama_status_badge.setToolTip(
                ", ".join(available) if available else "Tidak ada model di server."
            )
        self._apply_ai_provider_state()
        self._end_local_activity()

    def _save_gemini_key(self) -> None:
        key = normalize_secret(self.gemini_key_input.text())
        env_path = Path(__file__).resolve().parents[2] / ".env"
        try:
            update_env_value(env_path, GEMINI_KEY, key)
        except OSError:
            return
        if key:
            os.environ[GEMINI_KEY] = key
            self.gemini_provider = GeminiProvider(key)
            # Saving a cloud key hands the chat back from the local model.
            self.local_llm_enabled = False
            self._persist_env(LOCAL_LLM_KEY, "false")
        else:
            os.environ.pop(GEMINI_KEY, None)
            self.gemini_provider = GeminiProvider("")
        self.gemini_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.gemini_key_masked.setText(mask_secret(key))
        self._apply_ai_provider_state()

    def _configure_sync_service(self, url: str) -> None:
        from app.sync.sources import ICalSource

        self.sync_service = SyncService(
            self.task_service.repository,
            ICalSource(url),
            self.sync_window_input.value(),
        )
        if not self.sync_timer.isActive():
            self.sync_timer.start()

    def _task_row(self, task: Task) -> QWidget:
        row = QWidget()
        row.setObjectName("taskRow")
        row.setMinimumHeight(76 if task.source == "olu" else 48)
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        layout = QGridLayout(row)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setHorizontalSpacing(10)
        layout.setVerticalSpacing(2)
        toggle = QPushButton("✓" if task.is_completed else "○")
        toggle.setObjectName("completedTaskToggle" if task.is_completed else "taskToggle")
        toggle.clicked.connect(lambda: self._toggle_task(task))
        details = QVBoxLayout()
        label = QLabel(task.title)
        label.setWordWrap(True)
        if task.is_completed:
            label.setObjectName("completedTask")
        details.addWidget(label)
        if task.source == "olu":
            deadline, relative = format_due(task.due_at)
            source_status = normalize_source_status(task.source_status, task.description)
            type_labels = {"assignment": "Tugas", "quiz": "Kuis", "event": "Acara"}
            metadata = f"{type_labels.get(task.event_type, 'Acara')}  •  Dikumpulkan {deadline}"
            if task.is_completed:
                metadata += "  •  Sudah selesai"
            elif source_status == "completed":
                metadata += "  •  Sudah dikumpulkan"
            elif source_status == "cancelled":
                metadata += "  •  Dibatalkan"
            elif relative:
                metadata += f"  •  {relative}"
            metadata_label = QLabel(metadata)
            if task.is_completed:
                metadata_label.setObjectName("completedTaskStatus")
            elif source_status == "completed":
                metadata_label.setObjectName("completedSource")
            elif source_status == "cancelled":
                metadata_label.setObjectName("cancelledSource")
            else:
                metadata_label.setObjectName("dueSoon" if relative != "Terlambat" else "overdue")
            metadata_label.setWordWrap(True)
            details.addWidget(metadata_label)
            if task.description:
                description = QLabel(clean_task_description(task.description)[:180])
                description.setObjectName("taskDescription")
                description.setWordWrap(True)
                details.addWidget(description)
        else:
            metadata_label = QLabel("Selesai" if task.is_completed else "Tugas manual")
            metadata_label.setObjectName(
                "completedTaskStatus" if task.is_completed else "taskDescription"
            )
            details.addWidget(metadata_label)
        title_widget = QWidget()
        title_widget.setObjectName("taskContent")
        title_widget.setLayout(details)
        title_widget.setMinimumWidth(260)
        title_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        priority_label = ("Tinggi", "Sedang", "Rendah")[task.priority - 1]
        priority = QLabel(priority_label)
        priority.setObjectName("warningChip" if task.priority == 1 else "chip")
        priority.setToolTip(
            "Prioritas otomatis dari tenggat OLU"
            if task.priority_source == "auto"
            else "Prioritas manual"
        )
        source = QLabel("DARI OLU" if task.source == "olu" else "")
        source.setObjectName("sourceChip")
        source.setToolTip("Tugas tersinkronisasi dari OLU")
        if task.missing_from_source:
            source.setText("HILANG DARI FEED")
            source.setObjectName("missingChip")
        delete = QPushButton("Hapus")
        delete.setObjectName("danger")
        delete.clicked.connect(lambda: self._delete_task(task))
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(5)
        if source.text():
            actions.addWidget(source)
        if task.missing_from_source:
            keep = QPushButton("Tetap simpan")
            keep.setObjectName("secondary")
            keep.clicked.connect(lambda: self._keep_task(task))
            actions.addWidget(keep)
        if task.external_url:
            open_link = QPushButton("Buka OLU")
            open_link.setObjectName("secondary")
            open_link.setToolTip("Buka tautan tugas dari event kalender")
            open_link.clicked.connect(
                lambda: QDesktopServices.openUrl(QUrl(task.external_url))
            )
            actions.addWidget(open_link)
        actions.addWidget(priority)
        actions.addWidget(delete)
        action_widget = QWidget()
        action_widget.setObjectName("taskActions")
        action_widget.setLayout(actions)
        action_widget.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        layout.addWidget(toggle, 0, 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(title_widget, 0, 1, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(action_widget, 0, 2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        layout.setColumnStretch(1, 1)
        return row

    def _toggle_task(self, task: Task) -> None:
        if task.id is not None:
            today = datetime.now(JAKARTA).date().isoformat()
            if task.is_completed:
                self.todo_repository.unmark_sync_done(task.id)
            else:
                self.todo_repository.mark_sync_done(task.id, today)
        self.task_service.toggle_task(task)
        self._refresh_tasks()
        self._refresh_today_tasks()

    def _refresh_today_tasks(self) -> None:
        """Rebuild the TO DO LIST card on the Today page."""
        if hasattr(self, "todo_card"):
            self.todo_card.refresh()

    def _delete_task(self, task: Task) -> None:
        self.task_service.delete_task(task)
        self._refresh_tasks()
        self._refresh_today_tasks()

    def _keep_task(self, task: Task) -> None:
        self.task_service.keep_task(task)
        self._refresh_tasks()
        self._refresh_today_tasks()

    def _start_sync(self) -> None:
        if not self.sync_service:
            self._show_sync_status("Feed belum aktif. Isi URL Kalender Moodle/OLU lalu klik Simpan URL.", error=True)
            return
        if self.sync_worker and self.sync_worker.isRunning():
            return
        self.sync_now_button.setEnabled(False)
        self.test_sync_button.setEnabled(False)
        self._show_sync_status("Sinkronisasi berjalan di latar belakang...")
        self.sync_worker = SyncWorker(self.sync_service)
        self.sync_worker.finished_result.connect(self._sync_finished)
        self.sync_worker.start()

    def _show_sync_status(self, message: str, error: bool = False) -> None:
        """Display sync status message using the sync status badge."""
        if hasattr(self, "sync_status_badge"):
            self._set_badge(self.sync_status_badge, message, not error)

    def _sync_finished(self, result: SyncResult) -> None:
        self.sync_now_button.setEnabled(True)
        self.test_sync_button.setEnabled(True)
        if result.errors:
            self._show_sync_status(f"Sinkronisasi gagal: {'; '.join(result.error_messages)}", error=True)
            self.task_subtitle.setText("Sinkron OLU: Gagal")
        else:
            self._show_sync_status(
                f"Sinkronisasi selesai: {result.added} baru, {result.updated} berubah, "
                f"{result.unchanged} tetap, {result.missing} tidak ditemukan."
            )
            self.task_subtitle.setText("Sinkron OLU: Baru saja")
        self._refresh_tasks()
        self._refresh_today_tasks()

    def _save_travel_settings(self) -> None:
        """Save travel settings to .env file for persistence and update environment variables."""
        env_file = Path(__file__).resolve().parents[2] / ".env"
        try:
            update_env_value(env_file, TRAVEL_MODE_KEY, self.transport_mode)
            update_env_value(env_file, PREP_MINUTES_KEY, str(self.prep_minutes))
            update_env_value(env_file, TRAVEL_BUFFER_KEY, str(self.travel_buffer))
            update_env_value(env_file, ARRIVAL_BUFFER_KEY, str(self.arrival_buffer))
            # Update environment variables so changes take effect immediately
            os.environ[TRAVEL_MODE_KEY] = self.transport_mode
            os.environ[PREP_MINUTES_KEY] = str(self.prep_minutes)
            os.environ[TRAVEL_BUFFER_KEY] = str(self.travel_buffer)
            os.environ[ARRIVAL_BUFFER_KEY] = str(self.arrival_buffer)
        except OSError:
            pass  # Silently fail if .env is not writable

    def _get_last_refresh_time(self) -> datetime | None:
        """Get the last time travel data was refreshed from API."""
        last_refresh_str = os.getenv(LAST_TRAVEL_REFRESH_KEY, "").strip()
        if not last_refresh_str:
            return None
        try:
            return datetime.fromisoformat(last_refresh_str).replace(tzinfo=JAKARTA)
        except (ValueError, TypeError):
            return None

    def _save_last_refresh_time(self) -> None:
        """Save the current time as the last refresh time."""
        now = datetime.now(JAKARTA)
        env_file = Path(__file__).resolve().parents[2] / ".env"
        try:
            update_env_value(env_file, LAST_TRAVEL_REFRESH_KEY, now.isoformat())
            os.environ[LAST_TRAVEL_REFRESH_KEY] = now.isoformat()
        except OSError:
            pass

    def _scheduled_travel_refresh(self) -> None:
        """Check if it's 5 AM or 5 PM and refresh travel data if so."""
        try:
            now = datetime.now(JAKARTA)
            if now.hour == 5 and now.minute == 0:
                self._refresh_plan()
            elif now.hour == 17 and now.minute == 0:
                self._refresh_plan()
        except Exception:
            pass

    def _check_startup_refresh(self) -> None:
        """
        Check on startup whether the current time window has been covered by a refresh.

        Logic: Definisikan dua "refresh windows" per hari:
        - Pagi: 04:00 - 09:59 (mencakup jam 5:00 scheduled refresh)
        - Sore: 15:00 - 21:59 (mencakup jam 17:00 scheduled refresh)
        - Malam: 22:00 - 03:59 (tidak butuh refresh, lalu lintas sepi)

        Jika user membuka aplikasi di jendela pagi atau sore, cek apakah hari ini
        sudah pernah refresh di jendela yang sama. Jika belum, force refresh.
        Ini lebih ketat daripada "12 jam" karena:
        - Refresh jam 1 pagi TIDAK memenuhi kewajiban jendela pagi (04:00-09:59)
        - Refresh jam 5 sore kemarin TIDAK memenuhi kewajiban jendela pagi hari ini
        """
        try:
            last_refresh = self._get_last_refresh_time()
            now = datetime.now(JAKARTA)

            current_window = _get_refresh_window(now.hour)

            if current_window == "night":
                self._update_refresh_label()
                return

            if last_refresh is None:
                self._refresh_plan()
                return

            last_window = _get_refresh_window(last_refresh.hour)
            same_day = last_refresh.date() == now.date()
            same_window = last_window == current_window

            if same_day and same_window:
                self._update_refresh_label()
                return

            self._refresh_plan()
        except Exception:
            pass

    def _set_refresh_status(self, text: str, clear_after_ms: int = 3000) -> None:
        """Say what the refresh is doing on the button, then go back to normal."""
        if not hasattr(self, "refresh_text_label"):
            return
        self.refresh_text_label.setText(text or self._refresh_default_text)
        if text and clear_after_ms > 0:
            QTimer.singleShot(clear_after_ms, lambda: self._set_refresh_status(""))

    def _manual_refresh(self) -> None:
        """Manually refresh travel data from API (called by button click)."""
        try:
            if not hasattr(self, "refresh_travel_button"):
                return
            if self.plan_worker is not None and self.plan_worker.isRunning():
                # The fetch already in flight reports and re-enables the button.
                return
            home = self.location_repo.get_by_type(LocationType.HOME)
            campus = self.location_repo.get_by_type(LocationType.CAMPUS)
            if not (home and home.has_coords and campus and campus.has_coords):
                message_dialog.warn(
                    self,
                    "Koordinat belum diisi",
                    "Buka Pengaturan > Perjalanan lalu isi koordinat Rumah dan Kampus.",
                )
                return
            self.refresh_travel_button.setEnabled(False)
            self._set_refresh_status("⟳  Mengambil data...", 0)
            # Force past the cache and ask for traffic now, otherwise the answer
            # is the same prediction the user already sees on screen.
            self._refresh_plan(force_refresh=True, live_today=True)
        except Exception:
            # Prevent crash from button click
            if hasattr(self, "refresh_travel_button"):
                self.refresh_travel_button.setEnabled(True)
            self._set_refresh_status("✗  Gagal memperbarui")

    def _refresh_refresh_status(
        self, success: bool = True, minutes_change: tuple[int, int] | None = None
    ) -> None:
        """Update the refresh status label after refresh completes."""
        if not hasattr(self, "refresh_travel_button"):
            return
        self.refresh_travel_button.setEnabled(True)
        if not success:
            message = "✗  Gagal memperbarui"
        elif minutes_change:
            # The arrow is the proof that the number was fetched again, even
            # when the traffic answer happens to be the same one.
            message = f"✓  {minutes_change[0]} → {minutes_change[1]} mnt"
        else:
            message = "✓  Data diperbarui"
        self._set_refresh_status(message)
        self._update_refresh_label()

    def _update_refresh_label(self) -> None:
        """Update the last refresh time label in settings."""
        if not hasattr(self, "last_refresh_label"):
            return
        last_refresh = self._get_last_refresh_time()
        if last_refresh:
            time_ago = datetime.now(JAKARTA) - last_refresh
            if time_ago < timedelta(minutes=1):
                text = "Baru saja"
            elif time_ago < timedelta(hours=1):
                minutes = int(time_ago.total_seconds() // 60)
                text = f"{minutes} menit yang lalu"
            elif time_ago < timedelta(days=1):
                hours = int(time_ago.total_seconds() // 3600)
                text = f"{hours} jam yang lalu"
            else:
                days = time_ago.days
                text = f"{days} hari yang lalu"
            self.last_refresh_label.setText(
                f"Terakhir refresh data perjalanan: {last_refresh.strftime('%d %B %Y, %H:%M WIB')} ({text})"
            )
        else:
            self.last_refresh_label.setText("Belum pernah refresh data perjalanan dari API")

    def _travel_mode_card_selected(self, mode: str) -> None:
        """Handle travel mode card selection in settings."""
        self._set_transport_mode(mode)

    def _reset_travel_defaults(self) -> None:
        """Reset travel settings to defaults."""
        self.transport_mode = "Motor"
        self.prep_minutes = 60
        self.travel_buffer = 15
        self.arrival_buffer = 10
        self._save_travel_settings()
        if hasattr(self, "prep_slider_widget"):
            self.prep_slider_widget._slider.setValue(60)  # type: ignore
        if hasattr(self, "buffer_slider_widget"):
            self.buffer_slider_widget._slider.setValue(15)  # type: ignore
        if hasattr(self, "early_slider_widget"):
            self.early_slider_widget._slider.setValue(10)  # type: ignore
        self._plan_generation += 1
        self._sync_mode_cards()
        self._sync_moda_buttons()
        self._load_cached_plan()

    def _clear_travel_estimate_cache(self) -> None:
        deleted = self.location_repo.clear_travel_estimates()
        self._invalidate_travel_estimates()
        self.settings_note.setText(f"Cache estimasi perjalanan dihapus ({deleted} entri).")

    def _set_transport_mode(self, mode: str) -> None:
        self._plan_generation += 1
        self.transport_mode = canonical_travel_key(mode)
        self._save_travel_settings()
        self._sync_mode_cards()
        self._sync_moda_buttons()
        # Each mode has its own cached duration, so a switch reads the database
        # instead of falling back to the static demo table.
        self._load_cached_plan()

    def _sync_mode_cards(self) -> None:
        if not hasattr(self, "travel_mode_cards"):
            return
        current = canonical_travel_key(self.transport_mode)
        for card in self.travel_mode_cards:
            card_key = canonical_travel_key(getattr(card, "_mode_key", ""))
            is_selected = card_key == current
            card.setObjectName("travelModeCardSelected" if is_selected else "travelModeCard")
            card.style().unpolish(card)
            card.style().polish(card)
            travel, _ = self._resolve_travel_minutes_for(card_key)
            for label in card.findChildren(QLabel):
                if label.objectName() == "travelModeExample":
                    source = "perkiraan" if card_key in self._estimated_travel_by_mode else "contoh"
                    label.setText(f"{source} {travel} mnt")

    def _sync_moda_buttons(self) -> None:
        if not hasattr(self, "moda_buttons"):
            return
        current = planner_mode_key(self.transport_mode)
        for btn in self.moda_buttons:
            btn.blockSignals(True)
            btn.setChecked(planner_mode_key(btn.text()) == current)
            btn.blockSignals(False)

    def _refresh_timeline_bars(self, travel: int | None = None, times: list[str] | None = None) -> None:
        """Rebuild the timeline bars on the Today page with proportional widths."""
        if not hasattr(self, "timeline_bars_layout") or self.timeline_bars_layout is None:
            return
        layout = self.timeline_bars_layout
        idx = -1
        if hasattr(self, "timeline_bars") and self.timeline_bars is not None:
            idx = layout.indexOf(self.timeline_bars)
            if idx >= 0:
                layout.takeAt(idx)
                # takeAt only unparents it from the layout; without this the old
                # row keeps painting at its last geometry until the delete lands.
                self.timeline_bars.hide()
                self.timeline_bars.deleteLater()
        self.timeline_bars = self._timeline_bars(travel)
        if idx >= 0:
            layout.insertWidget(idx, self.timeline_bars)
        else:
            layout.addWidget(self.timeline_bars)
        if times:
            self._update_timeline_times(*times)
        elif hasattr(self, "_last_timeline_times"):
            self._update_timeline_times(*self._last_timeline_times)

    def _transport_changed(self, mode: str) -> None:
        self._set_transport_mode(mode)

    def _buffer_changed(self, setting: str, value: int) -> None:
        self._plan_generation += 1
        if setting == "prep":
            self.prep_minutes = value
        elif setting == "travel":
            self.travel_buffer = value
        else:
            self.arrival_buffer = value
        self._save_travel_settings()
        self._load_cached_plan()

    def _save_here_key(self) -> None:
        key = normalize_secret(self.here_key_input.text())
        if not key:
            update_env_value(Path(__file__).resolve().parents[2] / ".env", HERE_KEY, "")
            os.environ.pop(HERE_KEY, None)
            self.here_key_input.setEchoMode(QLineEdit.EchoMode.Password)
            self.here_key_masked.setText(mask_secret(""))
            # Update status badge
            if hasattr(self, "here_status_badge"):
                self._set_badge(self.here_status_badge, "Belum dikonfigurasi", False)
            return
        try:
            update_env_value(Path(__file__).resolve().parents[2] / ".env", HERE_KEY, key)
        except OSError:
            return
        os.environ[HERE_KEY] = key
        try:
            db_path = getattr(self.task_service.repository, "database_path", "data/smartplaner.sqlite3")
            self._here_provider = HereProvider(key, database_path=db_path)
            self.planner_service = PlannerService(self._here_provider, self.location_repo)
            self.here_key_input.setEchoMode(QLineEdit.EchoMode.Password)
            self.here_key_masked.setText(mask_secret(key))
            # Update status badge
            if hasattr(self, "here_status_badge"):
                self._set_badge(self.here_status_badge, "Estimasi perjalanan aktif", True)
            # Removed auto-refresh; use manual button instead
        except AuthError as error:
            pass

    def _refresh_location_list(self) -> None:
        if not hasattr(self, "location_list_layout"):
            return
        while self.location_list_layout.count():
            item = self.location_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        locations = self.location_repo.list_locations()
        for loc in locations:
            row = QFrame()
            row.setObjectName("locationRow")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(10, 8, 10, 8)

            chip_name = "Rumah" if loc.type == LocationType.HOME else ("Kampus" if loc.type == LocationType.CAMPUS else "Kustom")
            type_chip = QLabel(chip_name)
            type_chip.setObjectName("sourceChip" if loc.is_fixed else "chip")

            info_col = QVBoxLayout()
            name_label = QLabel(f"<b>{loc.name}</b>")
            name_label.setTextFormat(Qt.TextFormat.RichText)

            addr_str = loc.address if loc.address else "<i>Alamat belum diisi</i>"
            if loc.has_coords:
                coord_str = f"  •  ◉ {loc.lat:.4f}, {loc.lng:.4f}"
            else:
                coord_str = "  •  ▲ Koordinat belum dicari"
            detail_label = QLabel(f"{addr_str}{coord_str}")
            detail_label.setObjectName("muted")
            detail_label.setTextFormat(Qt.TextFormat.RichText)
            detail_label.setWordWrap(True)

            info_col.addWidget(name_label)
            info_col.addWidget(detail_label)

            edit_btn = QPushButton("Edit")
            edit_btn.setObjectName("secondary")
            edit_btn.clicked.connect(lambda checked=False, l=loc: self._edit_location(l))

            row_layout.addWidget(type_chip)
            row_layout.addLayout(info_col, 1)
            row_layout.addWidget(edit_btn)

            if not loc.is_fixed:
                del_btn = QPushButton("Hapus")
                del_btn.setObjectName("danger")
                del_btn.clicked.connect(lambda checked=False, l=loc: self._delete_location(l))
                row_layout.addWidget(del_btn)

            self.location_list_layout.addWidget(row)

        custom_count = self.location_repo.count_custom()
        remaining = MAX_CUSTOM_LOCATIONS - custom_count
        self.custom_loc_remaining.setText(f"Slot kustom: {custom_count}/{MAX_CUSTOM_LOCATIONS} (tersisa {remaining})")
        self.add_custom_loc_button.setEnabled(remaining > 0)

    def _add_custom_location(self) -> None:
        if self.location_repo.count_custom() >= MAX_CUSTOM_LOCATIONS:
            message_dialog.warn(self, "Batas Tercapai", f"Maksimal {MAX_CUSTOM_LOCATIONS} lokasi kustom tercapai.")
            return
        dialog = LocationDialog(self)
        self._active_location_dialog = dialog
        dialog.geocode_requested.connect(self._start_geocode)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            loc = dialog.values()
            self.location_repo.save_location(loc)
            self._invalidate_travel_estimates()
            self._refresh_location_list()
            # Removed auto-refresh; use manual button instead
        self._active_location_dialog = None

    def _edit_location(self, loc: Location) -> None:
        fixed_type = loc.type if loc.is_fixed else None
        dialog = LocationDialog(self, location=loc, fixed_type=fixed_type)
        self._active_location_dialog = dialog
        dialog.geocode_requested.connect(self._start_geocode)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            updated = dialog.values()
            updated.id = loc.id
            updated.type = loc.type
            self.location_repo.save_location(updated)
            self._invalidate_travel_estimates()
            self._refresh_location_list()
            # Removed auto-refresh; use manual button instead
        self._active_location_dialog = None

    def _delete_location(self, loc: Location) -> None:
        if loc.id is None or loc.is_fixed:
            return
        if message_dialog.confirm(
            self,
            "Hapus Lokasi",
            f"Apakah Anda yakin ingin menghapus lokasi '{loc.name}'?",
            yes="Ya, hapus",
            destructive=True,
        ):
            self.location_repo.delete_location(loc.id)
            self._invalidate_travel_estimates()
            self._refresh_location_list()
            # Removed auto-refresh; use manual button instead

    def _start_geocode(self, address: str) -> None:
        if not self._here_provider:
            if self._active_location_dialog:
                self._active_location_dialog.set_geocode_error(
                    "API key HERE belum dikonfigurasi. Atur key di Pengaturan."
                )
            return
        if self.geocode_worker and self.geocode_worker.isRunning():
            return
        self.geocode_worker = GeocodeWorker(self._here_provider, address)
        self.geocode_worker.finished.connect(self._geocode_finished)
        self.geocode_worker.start()

    def _geocode_finished(self, result: object) -> None:
        if not self._active_location_dialog:
            return
        if isinstance(result, GeocodeResult):
            self._active_location_dialog._set_coord_status(result.lat, result.lng, result.label)
        else:
            self._active_location_dialog.set_geocode_error(str(result))

    def _planner_config(self) -> PlannerConfig:
        return PlannerConfig(
            prep_minutes=self.prep_minutes,
            travel_buffer=self.travel_buffer,
            arrival_buffer=self.arrival_buffer,
            transport_mode=planner_mode_key(self.transport_mode),
        )

    def _display_entry(self) -> ScheduleEntry | None:
        """Return today's earliest event, otherwise the next scheduled weekday."""
        if not self.schedule:
            return None
        today_index = datetime.now(JAKARTA).weekday()
        for offset in range(7):
            day = INDONESIAN_DAYS[(today_index + offset) % 7]
            entries = [entry for entry in self.schedule if entry.day == day]
            if entries:
                return min(entries, key=lambda entry: entry.start)
        return None

    def _selected_plan(self, plans: list[DayPlan]) -> DayPlan | None:
        entry = self._display_entry()
        if entry is None:
            return None
        return next(
            (
                plan
                for plan in plans
                if plan.day == entry.day and plan.event_start_minutes == entry.start
            ),
            None,
        )

    def _refresh_plan(self, force_refresh: bool = False, live_today: bool = False) -> None:
        try:
            if not hasattr(self, "wake_value"):
                return
            if self.plan_worker is not None and self.plan_worker.isRunning():
                self._pending_plan_refresh = (force_refresh, live_today)
                return
            self._pending_plan_refresh = None
            if not self.schedule:
                self._current_plans = []
                self._load_cached_plan()
                return
            home = self.location_repo.get_by_type(LocationType.HOME)
            campus = self.location_repo.get_by_type(LocationType.CAMPUS)
            if not (home and home.has_coords and campus and campus.has_coords):
                self._load_cached_plan()
                return

            if self.plan_worker is not None:
                try:
                    self.plan_worker.finished.disconnect(self._plan_finished)
                except TypeError:
                    pass
            self._plan_generation += 1
            self._plan_worker_generation = self._plan_generation
            self.plan_worker = PlanWorker(
                self.planner_service,
                tuple(self.schedule),
                self._planner_config(),
                force_refresh=force_refresh,
                live_today=live_today,
                generation=self._plan_worker_generation,
            )
            self.plan_worker.finished.connect(self._plan_finished)
            self._plan_worker_mode = canonical_travel_key(self.transport_mode)
            self.plan_worker.start()
        except Exception:
            pass

    def _drain_pending_plan_refresh(self) -> None:
        if self._pending_plan_refresh is None:
            return
        if self.plan_worker is not None and self.plan_worker.isRunning():
            QTimer.singleShot(50, self._drain_pending_plan_refresh)
            return
        force_refresh, live_today = self._pending_plan_refresh
        self._pending_plan_refresh = None
        self._refresh_plan(force_refresh=force_refresh, live_today=live_today)

    def _plan_finished(self, plans: list) -> None:
        try:
            worker_generation = getattr(
                self.sender(), "generation", self._plan_worker_generation
            )
            if worker_generation != self._plan_generation:
                QTimer.singleShot(0, self._drain_pending_plan_refresh)
                return
            if not plans:
                self._load_cached_plan()
                self._refresh_refresh_status(success=False)
                QTimer.singleShot(0, self._drain_pending_plan_refresh)
                return

            selected_plan = self._selected_plan(plans)
            remembered_plan = selected_plan or plans[0]
            provider_tag = " (via HERE)" if remembered_plan.provider in {"here", "cache"} else ""
            if self._plan_worker_mode != canonical_travel_key(self.transport_mode):
                self._remember_travel_estimate(
                    self._plan_worker_mode, remembered_plan.travel_minutes, provider_tag
                )
                QTimer.singleShot(0, self._drain_pending_plan_refresh)
                return
            if selected_plan is None:
                self._load_cached_plan()
                self._refresh_refresh_status(success=False)
                QTimer.singleShot(0, self._drain_pending_plan_refresh)
                return

            self._current_plans = list(plans)
            change = (
                self._resolve_travel_minutes_for(self.transport_mode)[0],
                selected_plan.travel_minutes,
            )
            self._apply_travel_display(
                travel=selected_plan.travel_minutes,
                provider_tag=provider_tag,
                warning=selected_plan.warning,
                plan=selected_plan,
            )
            self._refresh_weekly_from_plans(plans)
            self._update_slider_outputs()
            self._save_last_refresh_time()
            self._refresh_refresh_status(success=True, minutes_change=change)
            QTimer.singleShot(0, self._drain_pending_plan_refresh)
        except Exception:
            try:
                self._refresh_refresh_status(success=False)
                QTimer.singleShot(0, self._drain_pending_plan_refresh)
            except Exception:
                pass

    def _resolve_travel_minutes_for(self, mode: str) -> tuple[int, str]:
        """Return (minutes, provider_tag) for a canonical travel mode."""
        travel_key = canonical_travel_key(mode)
        if travel_key in self._estimated_travel_by_mode:
            return self._estimated_travel_by_mode[travel_key], self._travel_provider_by_mode.get(travel_key, "")
        fallback = TRAVEL_MINUTES.get(travel_key, 45)
        return fallback, ""

    def _remember_travel_estimate(
        self, mode: str, travel: int, provider_tag: str | None = None
    ) -> None:
        """Keep a duration for one mode without touching what is on screen."""
        travel_key = canonical_travel_key(mode)
        self._estimated_travel_by_mode[travel_key] = travel
        if provider_tag is not None:
            self._travel_provider_by_mode[travel_key] = provider_tag

    def _prime_travel_estimates_from_cache(self) -> None:
        """Load the last known duration of every mode so switching never needs a live call."""
        home = self.location_repo.get_by_type(LocationType.HOME)
        campus = self.location_repo.get_by_type(LocationType.CAMPUS)
        if not (home and home.has_coords and campus and campus.has_coords):
            return
        for travel_key in TRAVEL_MINUTES:
            if travel_key in self._estimated_travel_by_mode:
                continue
            cached = self.location_repo.get_latest_route_estimate(
                home.coords, campus.coords, planner_mode_key(travel_key)
            )
            if cached and "duration_minutes" in cached:
                tag = " (via HERE)" if cached.get("provider") == "here" else ""
                self._remember_travel_estimate(travel_key, int(cached["duration_minutes"]), tag)

    def _invalidate_travel_estimates(self) -> None:
        """Drop route results and reject workers that used the previous location."""
        self._plan_generation += 1
        self._current_plans = []
        self._estimated_travel_by_mode.clear()
        self._travel_provider_by_mode.clear()
        self._travel_provider_tag = ""
        self._prime_travel_estimates_from_cache()
        if hasattr(self, "wake_value"):
            self._load_cached_plan()

    def _resolve_travel_minutes(self) -> tuple[int, str]:
        return self._resolve_travel_minutes_for(self.transport_mode)

    def _set_reminder_times(self, wake: int, leave: int) -> None:
        if hasattr(self, "reminder_wake") and hasattr(self.reminder_wake, "_time_label"):
            self.reminder_wake._time_label.setText(format_time(wake - REMINDER_LEAD_MINUTES))  # type: ignore
        if hasattr(self, "reminder_leave") and hasattr(self.reminder_leave, "_time_label"):
            self.reminder_leave._time_label.setText(format_time(leave - REMINDER_LEAD_MINUTES))  # type: ignore

    def _apply_travel_display(
        self,
        travel: int | None = None,
        provider_tag: str | None = None,
        warning: str = "",
        plan: DayPlan | None = None,
    ) -> None:
        """Recompute wake/leave/arrival from current settings and last known travel time."""
        try:
            if not hasattr(self, "wake_value"):
                return
            if travel is None:
                travel, resolved_tag = self._resolve_travel_minutes()
                if provider_tag is None:
                    provider_tag = resolved_tag
            else:
                self._remember_travel_estimate(self.transport_mode, travel, provider_tag)
            if provider_tag is None:
                provider_tag = self._travel_provider_by_mode.get(
                    canonical_travel_key(self.transport_mode), self._travel_provider_tag
                )
            self._travel_provider_tag = provider_tag or ""

            entry = self._display_entry()
            if entry is None:
                if hasattr(self, "morning_plan_title"):
                    self.morning_plan_title.setText("RENCANA PAGI")
                for metric in (self.wake_value, self.leave_value, self.start_value):
                    self._set_today_metric(metric, "—")
                if hasattr(self, "plan_pill"):
                    self.plan_pill.setText("Belum ada jadwal")
                if hasattr(self, "plan_info"):
                    self.plan_info.setText("Tambahkan atau impor jadwal untuk melihat rencana perjalanan.")
                if hasattr(self, "settings_note"):
                    self.settings_note.setText("Belum ada acara yang perlu direncanakan.")
                self._rebuild_today_schedule_rows(travel)
                return

            if hasattr(self, "morning_plan_title"):
                today = INDONESIAN_DAYS[datetime.now(JAKARTA).weekday()]
                prefix = "RENCANA PAGI" if entry.day == today else "RENCANA BERIKUTNYA"
                self.morning_plan_title.setText(f"{prefix} · {entry.day.upper()}")
            event_start = plan.event_start_minutes if plan else entry.start
            if plan:
                wake = plan.wake_minutes
                leave = plan.leave_minutes
            else:
                leave = event_start - self.arrival_buffer - travel - self.travel_buffer
                wake = leave - self.prep_minutes
            arrive = event_start - self.arrival_buffer
            buffer_start = leave + travel
            early_start = buffer_start + self.travel_buffer

            wake_time = format_time(wake)
            leave_time = format_time(leave)
            start_time = format_time(event_start)
            self._last_wake_time = wake_time
            self._last_leave_time = leave_time
            self._last_start_time = start_time
            timeline_times = [wake_time, leave_time]
            if self.travel_buffer > 0:
                timeline_times.append(format_time(buffer_start))
            if self.arrival_buffer > 0:
                timeline_times.append(format_time(early_start))
            self._last_timeline_times = timeline_times
            self._set_today_metric(self.wake_value, wake_time)
            self._set_today_metric(self.leave_value, leave_time)
            self._set_today_metric(self.start_value, start_time)
            self._refresh_timeline_bars(travel, timeline_times)

            total = self.prep_minutes + travel + self.travel_buffer + self.arrival_buffer
            warning_tag = f" ▲ {warning}" if warning else ""
            if hasattr(self, "plan_info"):
                self.plan_info.setText(
                    f"Total {total} menit dari bangun sampai acara · Moda {self.transport_mode}"
                    f"{self._travel_provider_tag} · Tiba {format_time(arrive)}{warning_tag}"
                )
            if hasattr(self, "plan_pill"):
                now = datetime.now(JAKARTA)
                day_offset = (DAYS.index(entry.day) - now.weekday()) % 7
                day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
                countdown_leave = event_start - self.arrival_buffer - travel - self.travel_buffer
                countdown_wake = countdown_leave - self.prep_minutes
                wake_at = day_start + timedelta(days=day_offset, minutes=countdown_wake)
                leave_at = day_start + timedelta(days=day_offset, minutes=countdown_leave)
                wake_delta = int((wake_at - now).total_seconds() // 60)
                leave_delta = int((leave_at - now).total_seconds() // 60)
                if wake_delta > 0:
                    self.plan_pill.setText(f"Bangun dalam {self._duration_text(wake_delta)}")
                elif leave_delta > 0:
                    self.plan_pill.setText(f"Berangkat dalam {self._duration_text(leave_delta)}")
                else:
                    self.plan_pill.setText("Acara sedang berlangsung")
            if hasattr(self, "settings_note"):
                self.settings_note.setText(
                    f"Acara pukul {start_time} -> bangun {wake_time}, berangkat {leave_time}."
                )
            self._set_reminder_times(wake, leave)
            self._sync_moda_buttons()
            self._sync_mode_cards()
            self._rebuild_today_schedule_rows(travel)
            self._update_slider_outputs()
        except Exception:
            pass

    def _load_cached_plan(self) -> None:
        """Rebuild the today and weekly views from the same persisted daily plans."""
        try:
            self._prime_travel_estimates_from_cache()
            plans = self.planner_service.compute_cached_weekly(
                tuple(self.schedule), self._planner_config()
            )
            self._current_plans = list(plans)
            selected_plan = self._selected_plan(plans)
            if selected_plan:
                provider_tag = " (via HERE)" if selected_plan.provider in {"here", "cache"} else ""
                self._apply_travel_display(
                    travel=selected_plan.travel_minutes,
                    provider_tag=provider_tag,
                    warning=selected_plan.warning,
                    plan=selected_plan,
                )
            else:
                self._apply_travel_display()
            self._refresh_weekly_from_plans(plans)
            self._update_slider_outputs()
            return
        except Exception:
            pass
        self._current_plans = []
        self._apply_travel_display()
        self._refresh_weekly()

    def _refresh_plan_static(self) -> None:
        first_start = self.schedule[0].start if hasattr(self, "schedule") and self.schedule else SCHEDULE[0].start
        travel = TRAVEL_MINUTES.get(canonical_travel_key(self.transport_mode), 45)
        leave = first_start - self.arrival_buffer - travel - self.travel_buffer
        wake = leave - self.prep_minutes
        self.wake_value.findChild(QLabel, "metricValue").setText(format_time(wake))
        self.leave_value.findChild(QLabel, "metricValue").setText(format_time(leave))
        self.start_value.findChild(QLabel, "metricValue").setText(format_time(first_start))
        self._paint_timeline(travel)

    def _paint_timeline(self, travel: int) -> None:
        """The morning timeline as one accent ramp: strongest at Bersiap, quietest at Buffer."""
        prep, span = self.prep_minutes, 140

        def repaint(target: QWidget) -> None:
            rungs = [theme.ramp(i, 3) for i in range(3)]
            first = prep / span
            second = (prep + travel) / span
            target.setStyleSheet(
                f"""
                QFrame#timeline {{
                    min-height: 34px;
                    border-radius: 8px;
                    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                        stop:0 {rungs[0]}, stop:{first:.2f} {rungs[0]},
                        stop:{first:.2f} {rungs[1]}, stop:{second:.2f} {rungs[1]},
                        stop:{second:.2f} {rungs[2]}, stop:1 {rungs[2]});
                }}
                """
            )

        theme.remember(self.timeline, repaint)
        repaint(self.timeline)
        self.timeline_legend.setText(
            f"Bersiap {self.prep_minutes} mnt  |  Perjalanan {travel} mnt  |  Buffer {self.travel_buffer + self.arrival_buffer} mnt"
        )
        self.plan_note.setText(
            f"Total {self.prep_minutes + travel + self.travel_buffer + self.arrival_buffer} menit dari bangun sampai acara. Moda: {self.transport_mode}."
        )
        if hasattr(self, "settings_note"):
            self.settings_note.setText(
                f"Acara pukul 08:00 -> bangun {format_time(wake)}, berangkat {format_time(leave)}."
            )
        self._refresh_weekly()
        self._update_slider_outputs()

    def _refresh_weekly_rows(self, travel: int | None = None, plans: list | None = None) -> None:
        """Refresh weekly summary rows using widget-based layout."""
        if not hasattr(self, "weekly_rows_layout"):
            return

        # Clear existing rows
        while self.weekly_rows_layout.count():
            child = self.weekly_rows_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        if travel is None:
            travel = TRAVEL_MINUTES.get(canonical_travel_key(self.transport_mode), 45)

        plan_map = {p.day: p for p in plans} if plans else {}
        now = datetime.now(JAKARTA)
        today_name = INDONESIAN_DAYS[now.weekday()]

        # Compute stats
        earliest_wake = None
        earliest_wake_day = ""
        total_hours = 0.0
        session_count = 0
        active_days = set()

        for day in DAYS:
            entries = sorted([e for e in self.schedule if e.day == day], key=lambda e: e.start)
            day_idx = DAYS.index(day) if day in DAYS else 0
            week_start = now - timedelta(days=now.weekday())
            day_date = week_start + timedelta(days=day_idx)
            date_str = f"{day_date.day} {INDONESIAN_MONTHS[day_date.month - 1]}"

            if not entries:
                row_widget = self._weekly_row(
                    day_name=day,
                    day_date=date_str,
                    first_event="Tidak ada acara kuliah",
                    event_count=0,
                    start_time="—",
                    wake_time="—",
                    leave_time="—",
                    travel_mode=self.transport_mode,
                    travel_minutes=0,
                    status="Libur",
                    is_today=(day == today_name),
                    is_expanded=False,
                    entries=[],
                    prep_minutes=0,
                    day_travel_val=0,
                    buffer_minutes=0,
                    wake_val=0,
                    leave_val=0,
                    start_val=0,
                    first_location="",
                )
                self.weekly_rows_layout.addWidget(row_widget)
                continue

            active_days.add(day)
            first_entry = entries[0]
            plan = plan_map.get(day)

            if plan:
                wake = plan.wake_minutes
                leave = plan.leave_minutes
                start = plan.event_start_minutes
                day_travel = plan.travel_minutes
            else:
                leave = first_entry.start - self.arrival_buffer - travel - self.travel_buffer
                wake = leave - self.prep_minutes
                start = first_entry.start
                day_travel = travel

            # Stats
            if earliest_wake is None or wake < earliest_wake:
                earliest_wake = wake
                earliest_wake_day = day
            session_count += len(entries)
            for entry in entries:
                total_hours += (entry.end - entry.start) / 60

            status = "Aman"
            if plan and plan.warning:
                status = plan.warning
            elif wake < 300:
                status = "Bangun pagi"

            # Check if there is an internal conflict on that day
            for i in range(len(entries) - 1):
                if entries[i].end > entries[i + 1].start:
                    status = "Bentrok"
                    break

            event_count = len(entries)
            is_open = hasattr(self, "weekly_open_day") and self.weekly_open_day == day

            row_widget = self._weekly_row(
                day_name=day,
                day_date=date_str,
                first_event=first_entry.title,
                event_count=event_count,
                start_time=format_time(start),
                wake_time=format_time(wake),
                leave_time=format_time(leave),
                travel_mode=self.transport_mode,
                travel_minutes=day_travel,
                status=status,
                is_today=(day == today_name),
                is_expanded=is_open,
                entries=entries if is_open else [],
                prep_minutes=self.prep_minutes,
                day_travel_val=day_travel,
                buffer_minutes=self.travel_buffer,
                wake_val=wake,
                leave_val=leave,
                start_val=start,
                first_location=first_entry.location,
            )
            self.weekly_rows_layout.addWidget(row_widget)

        self.weekly_rows_layout.addStretch()

        # Update stat cards
        if hasattr(self, "weekly_wake_value") and earliest_wake is not None:
            self.weekly_wake_value.setText(format_time(earliest_wake))
            if hasattr(self, "weekly_wake_day"):
                self.weekly_wake_day.setText(earliest_wake_day)

        if hasattr(self, "weekly_hours_value"):
            hours_int = int(total_hours)
            hours_frac = total_hours - hours_int
            hours_display = f"{hours_int},{int(hours_frac * 10)} jam · {session_count} sesi"
            self.weekly_hours_value.setText(hours_display)
            if hasattr(self, "weekly_hours_sub"):
                self.weekly_hours_sub.setText(f"{len(active_days)} hari aktif")

        # Compute the busiest day by session count. DAYS order makes ties stable.
        if hasattr(self, "weekly_busy_value"):
            day_counts = {
                day: sum(1 for entry in self.schedule if entry.day == day)
                for day in DAYS
            }
            busiest_day = max(DAYS, key=lambda day: day_counts[day], default="")
            busiest_count = day_counts.get(busiest_day, 0)
            if busiest_count:
                self.weekly_busy_value.setText(busiest_day)
                self.weekly_busy_detail.setText(f"{busiest_count} sesi")
            else:
                self.weekly_busy_value.setText("Belum ada")
                self.weekly_busy_detail.setText("0 sesi")

    def _refresh_weekly_from_plans(self, plans: list) -> None:
        self._refresh_weekly_rows(plans=plans)
        self._refresh_weekly_calendar(plans=plans)

    def _refresh_weekly(self) -> None:
        travel = TRAVEL_MINUTES.get(canonical_travel_key(self.transport_mode), 45)
        self._refresh_weekly_rows(travel=travel)
        self._refresh_weekly_calendar(travel=travel)

    def _refresh_weekly_calendar(self, travel: int | None = None, plans: list | None = None) -> None:
        """Refresh the Kalender (daily timeline) view."""
        if not hasattr(self, "weekly_cal_layout"):
            return

        # Clear existing calendar widgets
        while self.weekly_cal_layout.count():
            item = self.weekly_cal_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if travel is None:
            travel = TRAVEL_MINUTES.get(canonical_travel_key(self.transport_mode), 45)

        plan_map = {p.day: p for p in plans} if plans else {}
        now = datetime.now(JAKARTA)
        today_idx = now.weekday()
        week_start = now - timedelta(days=today_idx)

        # Render all 7 days (Senin - Minggu)
        for d, day_name in enumerate(DAYS):
            is_today = (d == today_idx)
            day_date = week_start + timedelta(days=d)
            date_str = f"{day_date.day} {INDONESIAN_MONTHS[day_date.month - 1]}"

            day_card = QFrame()
            day_card.setObjectName("weeklyCalDayCardToday" if is_today else "weeklyCalDayCard")
            theme.elevate(day_card)
            dc_layout = QVBoxLayout(day_card)
            dc_layout.setContentsMargins(theme.SPACING["s_inner"], theme.SPACING["s_inner"],
                                         theme.SPACING["s_inner"], theme.SPACING["s_inner"])
            dc_layout.setSpacing(theme.SPACING["s_inline"])

            hdr_layout = QVBoxLayout()
            hdr_layout.setSpacing(2)
            top_title_row = QHBoxLayout()
            top_title_row.setSpacing(theme.SPACING["s_inline"])
            d_name_lbl = QLabel(day_name.upper())
            d_name_lbl.setObjectName("weeklyCalDayNameToday" if is_today else "weeklyCalDayName")
            top_title_row.addWidget(d_name_lbl)
            if is_today:
                t_badge = QLabel("HARI INI")
                t_badge.setObjectName("weeklyTodayChip")
                top_title_row.addWidget(t_badge)
            top_title_row.addStretch()
            hdr_layout.addLayout(top_title_row)

            d_date_lbl = QLabel(date_str)
            d_date_lbl.setObjectName("weeklyCalDayDate")
            hdr_layout.addWidget(d_date_lbl)
            dc_layout.addLayout(hdr_layout)

            entries = sorted([e for e in self.schedule if e.day == day_name], key=lambda e: e.start)
            plan = plan_map.get(day_name)

            if entries:
                first_entry = entries[0]
                if plan:
                    wake = plan.wake_minutes
                    leave = plan.leave_minutes
                    day_travel = plan.travel_minutes
                else:
                    leave = first_entry.start - self.arrival_buffer - travel - self.travel_buffer
                    wake = leave - self.prep_minutes
                    day_travel = travel

                # Morning routine: one quiet strip under the header, not two
                # loose lines the reader has to tell apart from the classes.
                routine_box = QFrame()
                routine_box.setObjectName("weeklyCalRoutine")
                rb_layout = QVBoxLayout(routine_box)
                rb_layout.setContentsMargins(
                    theme.SPACING["s_inline"],
                    theme.SPACING["s_inline"],
                    theme.SPACING["s_inline"],
                    theme.SPACING["s_inline"],
                )
                rb_layout.setSpacing(2)

                wake_lbl = QLabel(f"● Bangun: <b>{format_time(wake)}</b> <small>({self.prep_minutes}m)</small>")
                wake_lbl.setObjectName("weeklyCalWake")
                rb_layout.addWidget(wake_lbl)

                leave_lbl = QLabel(f"→ Berangkat: <b>{format_time(leave)}</b> <small>({day_travel}m)</small>")
                leave_lbl.setObjectName("weeklyCalLeave")
                rb_layout.addWidget(leave_lbl)

                dc_layout.addWidget(routine_box)

                # Events and free slot gaps
                for i, entry in enumerate(entries):
                    ev_box = QFrame()
                    ev_box.setObjectName("weeklyCalEvent")
                    ev_box.setCursor(Qt.CursorShape.PointingHandCursor)
                    eb_layout = QVBoxLayout(ev_box)
                    eb_layout.setContentsMargins(theme.SPACING["s_inner"], theme.SPACING["s_inline"],
                                                 theme.SPACING["s_inner"], theme.SPACING["s_inline"])
                    eb_layout.setSpacing(4)

                    time_str = f"{format_time(entry.start)} – {format_time(entry.end)}"
                    t_lbl = QLabel(time_str)
                    t_lbl.setObjectName("weeklyCalEventTime")
                    eb_layout.addWidget(t_lbl)

                    title_lbl = QLabel(entry.title)
                    title_lbl.setObjectName("weeklyCalEventTitle")
                    title_lbl.setWordWrap(True)
                    eb_layout.addWidget(title_lbl)

                    if entry.location:
                        loc_lbl = ElidedLabel(f"◉ {entry.location}")
                        loc_lbl.setObjectName("weeklyCalEventLoc")
                        eb_layout.addWidget(loc_lbl)

                    ev_box.mousePressEvent = lambda ev, e=entry: self._open_edit_event_dialog(e)
                    dc_layout.addWidget(ev_box)

                    # Check gap to next event
                    if i < len(entries) - 1:
                        gap = entries[i + 1].start - entry.end
                        if gap >= 30:
                            gap_text = f"{gap // 60} jam {gap % 60} mnt" if gap >= 60 else f"{gap} mnt"
                            gap_lbl = QLabel(f"○ Slot kosong: {gap_text}")
                            gap_lbl.setObjectName("weeklyCalGap")
                            gap_lbl.setWordWrap(True)
                            dc_layout.addWidget(gap_lbl)
            else:
                e_lbl = QLabel("Tidak ada jadwal")
                e_lbl.setObjectName("weeklyCalEmpty")
                dc_layout.addWidget(e_lbl)

            # The add button belongs at the end of the day's list, not pinned to
            # the foot of the column, where a Thursday with two classes would
            # offer it two screens below its last event.
            add_day_btn = QPushButton("+ Tambah Acara")
            add_day_btn.setObjectName("weeklyCalAdd")
            add_day_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            add_day_btn.clicked.connect(lambda _, d=day_name: self._open_add_event_dialog(default_day=d))
            dc_layout.addWidget(add_day_btn)
            dc_layout.addStretch()

            self.weekly_cal_layout.addWidget(day_card, 1)

        self._fit_weekly_columns()

    def _update_slider_outputs(self) -> None:
        if hasattr(self, "prep_output"):
            self.prep_output.setText(f"{self.prep_minutes} mnt")
            self.buffer_output.setText(f"{self.travel_buffer} mnt")
            self.early_output.setText(f"{self.arrival_buffer} mnt")

    def _set_progress(self, ratio: float) -> None:
        self.task_progress.setValue(round(max(0, min(1, ratio)) * 100))

    def _apply_styles(self) -> None:
        """The one stylesheet every widget inherits; its colours come from the theme."""
        self.setStyleSheet(theme.render_qss())


def _theme_preference() -> tuple[str, str]:
    """The stored palette and mode; anything unrecognised falls back to the shipped look."""
    return theme.palette_id(os.getenv(THEME_KEY)), theme.mode_choice(os.getenv(THEME_MODE_KEY))


def _background_effect_preference() -> str:
    """The stored background shape; only the three offered cards are valid."""
    value = (os.getenv(BACKGROUND_EFFECT_KEY) or "horizon").strip().lower()
    return value if value in ("horizon", "pinch", "rise") else "horizon"


def _themed_palette() -> QPalette:
    """Native menus, pickers and scrollbars would otherwise stay white."""
    return theme.build_palette()


def _app_icon() -> QIcon:
    """The Nudo mark for the title bar, taskbar and Alt+Tab.

    Repainted in the active accent on every theme switch, and set on the
    application so every dialog picks it up without being asked.
    """
    path = Path(__file__).resolve().parents[2] / "assets" / "nudo-mark.svg"
    return theme.brand_icon(str(path))


def build_application(database_path: str | Path) -> tuple[QApplication, MainWindow]:
    """Create the Qt application and main window."""
    # Configure desktop OpenGL and double buffering before QApplication instance creation.
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseDesktopOpenGL)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    surface_format = QSurfaceFormat()
    surface_format.setSwapBehavior(QSurfaceFormat.SwapBehavior.DoubleBuffer)
    surface_format.setSwapInterval(1)
    QSurfaceFormat.setDefaultFormat(surface_format)
    application = QApplication.instance() or QApplication(
        [sys.argv[0] if sys.argv else "SmartPlaner"]
    )
    # The stylesheet names the family too; this covers native dialogs and any
    # widget that paints before a sheet reaches it.
    app_font = application.font()
    app_font.setFamilies(["Segoe UI Variable Text", "Segoe UI"])
    application.setFont(app_font)
    # The application palette is painted before the window reads the preference.
    theme.set_active(*_theme_preference())
    application.setPalette(_themed_palette())
    application.setWindowIcon(_app_icon())
    from app.repositories.task_repository import TaskRepository

    Path(database_path).parent.mkdir(parents=True, exist_ok=True)
    repository = TaskRepository(database_path)
    location_repo = LocationRepository(database_path)
    sync_url = os.getenv("SMARTPLANER_MOODLE_ICAL_URL", "").strip()
    sync_service = None
    if sync_url:
        from app.sync.sources import ICalSource

        sync_window = int(os.getenv("SMARTPLANER_SYNC_WINDOW_DAYS", "60"))
        sync_service = SyncService(repository, ICalSource(sync_url), sync_window_days=sync_window)
    window = MainWindow(TaskService(repository), sync_service, location_repo)
    window.setPalette(_themed_palette())
    window.centralWidget().setPalette(_themed_palette())
    return application, window
