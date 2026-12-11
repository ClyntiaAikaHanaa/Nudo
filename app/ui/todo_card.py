"""The TO DO LIST card on the Hari ini page.

Mandatory tasks (due within 24 hours) lock the top, manual to-dos fill the
middle, and with no manual input the nearest deadlines fall back in. Checked
rows sink to the bottom; yesterday's checked manual items are purged.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from PyQt6.QtCore import QEvent, Qt, QTimer
from PyQt6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.models.task import Task
from app.repositories.todo_repository import ManualTodo, TodoRepository
from app.ui import theme

ASSETS = Path(__file__).resolve().parents[2] / "assets"
JAKARTA = ZoneInfo("Asia/Jakarta")
MAX_ITEMS = 5
FALLBACK_ITEMS = 3
DAY_SECONDS = 86400

_LMS_SUFFIX = re.compile(r"\s+(?:is due|opens|closes)\s*$", re.IGNORECASE)


def clean_title(title: str) -> str:
    return _LMS_SUFFIX.sub("", html.unescape(title)).strip()


def _due(task: Task) -> datetime:
    due = task.due_at
    return due.astimezone(JAKARTA) if due.tzinfo else due.replace(tzinfo=JAKARTA)


def due_text(task: Task, now: datetime) -> str:
    seconds = _due(task).timestamp() - now.timestamp()
    if seconds < 0:
        hours = abs(seconds) / 3600
        return f"Terlambat {max(1, int(hours // 24))} hari" if hours >= 24 else f"Terlambat {max(1, int(hours))} jam"
    hours = seconds / 3600
    return f"{max(1, int(hours // 24))} hari lagi" if hours >= 24 else f"{max(1, int(hours))} jam lagi"


@dataclass(slots=True)
class TodoEntry:
    kind: str
    task: Task | None = None
    todo: ManualTodo | None = None

    @property
    def completed(self) -> bool:
        return self.todo.completed if self.todo is not None else self.task.is_completed


class _TodoRow(QFrame):
    """One card row; manual rows reveal their remove button on hover."""

    def __init__(self, card: TodoCard, entry: TodoEntry) -> None:
        super().__init__()
        self.setObjectName("todaySchedRow")
        self._remove: QPushButton | None = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(*(theme.SPACING["s_block"],) * 4)
        layout.setSpacing(theme.SPACING["s_inner"])

        check = QFrame()
        check.setObjectName("todayTaskCheckDone" if entry.completed else "todayTaskCheck")
        check.setFixedSize(22, 22)
        check_layout = QHBoxLayout(check)
        check_layout.setContentsMargins(0, 0, 0, 0)
        mark = QLabel("✓" if entry.completed else "")
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        check_layout.addWidget(mark)
        check.setCursor(Qt.CursorShape.PointingHandCursor)
        check.mousePressEvent = lambda event: card._toggle_entry(entry)
        layout.addWidget(check, 0, Qt.AlignmentFlag.AlignTop)

        content = QVBoxLayout()
        content.setSpacing(2)
        title = QLabel(clean_title(entry.task.title) if entry.task is not None else entry.todo.text)
        title.setObjectName("todayTaskTitleDone" if entry.completed else "todayTaskTitle")
        title.setWordWrap(True)
        title.setMinimumWidth(1)
        if entry.completed:
            font = title.font()
            font.setStrikeOut(True)
            title.setFont(font)
        content.addWidget(title)
        if entry.task is not None and entry.task.course:
            course = QLabel(entry.task.course)
            course.setObjectName("todayInfo")
            course.setWordWrap(True)
            course.setMinimumWidth(1)
            content.addWidget(course)
        layout.addLayout(content, 1)

        if entry.kind == "manual":
            self._remove = QPushButton("✕")
            self._remove.setObjectName("todoRemove")
            self._remove.setToolTip("Hapus to-do")
            self._remove.setFixedSize(24, 24)
            self._remove.setVisible(False)
            self._remove.clicked.connect(lambda checked=False: card._delete_todo(entry.todo))
            layout.addWidget(self._remove, 0, Qt.AlignmentFlag.AlignTop)
        elif entry.task is not None and entry.task.due_at is not None:
            now = datetime.now(JAKARTA)
            if entry.kind == "wajib":
                badge = QLabel(f"Wajib · {due_text(entry.task, now).lower()}")
                badge.setObjectName("todayTaskDue")
            else:
                badge = QLabel(due_text(entry.task, now))
                urgent = _due(entry.task).timestamp() - now.timestamp() < DAY_SECONDS
                badge.setObjectName("todayTaskDue" if urgent and not entry.completed else "todayInfo")
            badge.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)

        if entry.completed:
            effect = QGraphicsOpacityEffect(self)
            effect.setOpacity(0.5)
            self.setGraphicsEffect(effect)

    def enterEvent(self, event) -> None:
        if self._remove is not None:
            self._remove.setVisible(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._remove is not None:
            self._remove.setVisible(False)
        super().leaveEvent(event)


class TodoCard(QFrame):
    """Header with slot counter and plus, inline input, the row list, the link."""

    def __init__(
        self,
        task_service,
        todo_repository: TodoRepository,
        make_scroll,
        holder_class,
        min_width: int,
        on_toggle_task,
        on_open_tasks,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("todayCard")
        theme.elevate(self)
        self.setMinimumWidth(min_width)
        self._service = task_service
        self._repo = todo_repository
        self._on_toggle_task = on_toggle_task
        self._rows: list[QWidget] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(*(theme.SPACING["s_gap"],) * 4)
        layout.setSpacing(theme.SPACING["s_inner"])

        header = QHBoxLayout()
        header.setSpacing(8)
        header.setContentsMargins(0, 0, 0, 0)
        heading = QLabel("TO DO LIST")
        heading.setObjectName("todayLabel")
        header.addWidget(heading)
        self.count_label = QLabel()
        self.count_label.setObjectName("todoCount")
        header.addWidget(self.count_label)
        header.addStretch()
        self.add_button = QPushButton()
        self.add_button.setObjectName("todoAddBtn")
        self.add_button.setFixedSize(24, 24)
        self.add_button.setToolTip("Tambah to-do manual")
        self.add_button.setCursor(Qt.CursorShape.PointingHandCursor)
        button_layout = QHBoxLayout(self.add_button)
        button_layout.setContentsMargins(0, 0, 0, 0)
        glyph = QLabel()
        glyph.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        theme.paint_svg_glyph(glyph, str(ASSETS / "add.svg"), "${text}", 14)
        button_layout.addWidget(glyph, 0, Qt.AlignmentFlag.AlignCenter)
        self.add_button.clicked.connect(self._show_input)
        header.addWidget(self.add_button)
        layout.addLayout(header)

        self.list_layout = QVBoxLayout()
        self.list_layout.setSpacing(theme.SPACING["s_inline"])
        self.list_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.inline_row = QFrame()
        self.inline_row.setObjectName("todoInlineRow")
        inline_layout = QHBoxLayout(self.inline_row)
        inline_layout.setContentsMargins(0, 0, 0, 0)
        inline_layout.setSpacing(theme.SPACING["s_inline"])
        self.input = QLineEdit()
        self.input.setObjectName("todoInput")
        self.input.setPlaceholderText("Tulis to-do baru, Enter untuk simpan")
        self.input.returnPressed.connect(self._commit_input)
        self.input.installEventFilter(self)
        inline_layout.addWidget(self.input, 1)
        cancel = QPushButton("✕")
        cancel.setObjectName("todoInputCancel")
        cancel.setFixedSize(24, 24)
        cancel.setToolTip("Batalkan (Esc)")
        cancel.clicked.connect(self._hide_input)
        inline_layout.addWidget(cancel)
        self.inline_row.setVisible(False)
        self.list_layout.addWidget(self.inline_row)

        holder = holder_class()
        holder.setLayout(self.list_layout)
        scroll = make_scroll()
        scroll.setWidget(holder)
        layout.addWidget(scroll, 1)

        link = QPushButton("Lihat semua tugas →")
        link.setObjectName("todayLink")
        link.setCursor(Qt.CursorShape.PointingHandCursor)
        link.clicked.connect(lambda checked=False: on_open_tasks())
        layout.addSpacing(10)
        layout.addWidget(link)

        self._today = self._date_string()
        self._date_timer = QTimer(self)
        self._date_timer.setInterval(60_000)
        self._date_timer.timeout.connect(self._check_date)
        self._date_timer.start()
        self.refresh()

    # --- the list ----------------------------------------------------------------

    def get_visible_todos(self) -> list[TodoEntry]:
        now = datetime.now(JAKARTA)
        horizon = now + timedelta(days=1)
        tasks = self._service.list_tasks()
        active = [t for t in tasks if not t.is_completed and t.due_at is not None]
        mandatory = sorted((t for t in active if _due(t) <= horizon), key=_due)
        manual = self._repo.list_todos()

        entries = [TodoEntry("wajib", task=t) for t in mandatory]
        if manual:
            room = max(0, MAX_ITEMS - len(entries))
            entries.extend(TodoEntry("manual", todo=m) for m in manual[:room])
        else:
            taken = {t.id for t in mandatory}
            others = sorted((t for t in active if t.id not in taken), key=_due)
            room = max(FALLBACK_ITEMS, len(mandatory)) - len(entries)
            entries.extend(TodoEntry("dekat", task=t) for t in others[:room])

        marked = self._repo.sync_done_on(self._date_string())
        sink = sorted(
            (t for t in tasks if t.is_completed and t.id in marked),
            key=lambda t: _due(t) if t.due_at else datetime.max.replace(tzinfo=JAKARTA),
        )
        for task in sink:
            kind = "wajib" if task.due_at is not None and _due(task) <= horizon else "dekat"
            entries.append(TodoEntry(kind, task=task))

        # Mandatory rows are untouchable; overflow pushes out the bottom manual
        # rows first, then yesterday-checked sync rows.
        while len(entries) > MAX_ITEMS:
            for index in range(len(entries) - 1, -1, -1):
                if entries[index].kind == "manual":
                    del entries[index]
                    break
            else:
                break
        while len(entries) > MAX_ITEMS:
            for index in range(len(entries) - 1, -1, -1):
                if entries[index].completed and entries[index].todo is None:
                    del entries[index]
                    break
            else:
                break
        return entries

    def refresh(self) -> None:
        self._today = self._date_string()
        self._repo.purge_before(self._today)
        for row in self._rows:
            self.list_layout.removeWidget(row)
            # removeWidget leaves the widget parented and painting at its old
            # geometry until deleteLater runs, on top of the fresh rows.
            row.hide()
            row.setParent(None)
            row.deleteLater()
        self._rows = []
        entries = self.get_visible_todos()
        if not entries:
            empty = QLabel("Belum ada to-do. Tekan + untuk menambah item.")
            empty.setObjectName("todayInfo")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setWordWrap(True)
            empty.setMinimumWidth(1)
            empty.setFixedHeight(40)
            self.list_layout.addWidget(empty)
            self._rows.append(empty)
        else:
            for entry in entries:
                row = _TodoRow(self, entry)
                self.list_layout.addWidget(row)
                self._rows.append(row)
        self.count_label.setText(f"{len(entries)}/{MAX_ITEMS}")
        now = datetime.now(JAKARTA)
        horizon = now + timedelta(days=1)
        wajib = sum(
            1
            for t in self._service.list_tasks()
            if not t.is_completed and t.due_at is not None and _due(t) <= horizon
        )
        self.add_button.setEnabled(len(self._repo.list_todos()) < MAX_ITEMS - wajib)

    # --- input & actions -----------------------------------------------------------

    def eventFilter(self, watched, event) -> bool:
        if (
            watched is self.input
            and event.type() == QEvent.Type.KeyPress
            and event.key() == Qt.Key.Key_Escape
        ):
            self._hide_input()
            return True
        return super().eventFilter(watched, event)

    def _show_input(self) -> None:
        self.inline_row.setVisible(True)
        self.input.clear()
        self.input.setFocus()

    def _hide_input(self) -> None:
        self.inline_row.setVisible(False)

    def _commit_input(self) -> None:
        text = self.input.text().strip()
        if text:
            self._repo.add(text, self._date_string())
        self._hide_input()
        self.refresh()

    def _delete_todo(self, todo: ManualTodo) -> None:
        self._repo.delete(todo.id)
        self.refresh()

    def _toggle_entry(self, entry: TodoEntry) -> None:
        if entry.todo is not None:
            self._repo.set_completed(entry.todo.id, not entry.todo.completed, self._date_string())
            self.refresh()
        else:
            self._on_toggle_task(entry.task)

    @staticmethod
    def _date_string() -> str:
        return datetime.now(JAKARTA).date().isoformat()

    def _check_date(self) -> None:
        today = self._date_string()
        if today != self._today:
            self._today = today
            self.refresh()