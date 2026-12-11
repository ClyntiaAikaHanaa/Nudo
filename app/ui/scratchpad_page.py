"""The Catatan Kilat page: a distraction-free editor left, the saved notes right.

Only widgets live here. Every row comes from
``app.repositories.scratchpad_repository``, so the page never opens the
database itself and the drawer can be refreshed in place.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from PyQt6.QtCore import Qt, QSize, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import (
    QFont,
    QKeySequence,
    QShortcut,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextListFormat,
)
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QWIDGETSIZE_MAX,
)

from app.models.scratch_note import ScratchNote
from app.repositories.scratchpad_repository import ScratchpadRepository
from app.ui import message_dialog, theme
from app.ui.card_pop_anim import _PopProxyWidget, animate_card_pop_in
from app.ui.smooth_scroll import SmoothScrollArea
from app.ui.swipe_toast import SwipeToast

ASSETS = Path(__file__).resolve().parents[2] / "assets"

MONTHS = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")

HEADING_LEVEL = 2

# Roles the save-choice card answers with. Batal keeps QDialog.Rejected's number
# so Esc and the title-bar cross land on it.
_SAVE_CANCEL = 0
_SAVE_AS_NEW = 2
_SAVE_OVERWRITE = 3


def _is_rich(konten: str) -> bool:
    """Rows saved by the rich editor are HTML; the ones written before it stay plain."""
    return konten.lstrip().startswith("<")


def plain_text(konten: str) -> str:
    """Notes saved from the rich editor carry Qt HTML; rows written plain stay plain."""
    if not _is_rich(konten):
        return konten
    document = QTextDocument()
    document.setHtml(konten)
    return document.toPlainText()


def _points(px: int, widget: QWidget) -> float:
    """The rich text engine only takes point sizes, so a size written in pixels has
    to go through the DPI of the screen the editor is actually drawn on."""
    screen = widget.screen()
    dpi = screen.logicalDotsPerInch() if screen is not None else 96.0
    return px * 72 / dpi


def _glyph(icon_name: str, color: str, size: int) -> QLabel:
    label = QLabel()
    label.setFixedSize(size, size)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    theme.paint_svg_glyph(label, str(ASSETS / icon_name), color, size)
    return label


def relative_stamp(moment: datetime, now: datetime | None = None) -> str:
    """The mockup's 'Baru saja' / 'Kemarin, 14:20' / '2 Nov, 08:15' ladder."""
    now = now or datetime.now()
    if now - moment < timedelta(minutes=1):
        return "Baru saja"
    if moment.date() == now.date():
        return f"Hari ini, {moment:%H:%M}"
    if moment.date() == (now - timedelta(days=1)).date():
        return f"Kemarin, {moment:%H:%M}"
    return f"{moment.day} {MONTHS[moment.month - 1]}, {moment:%H:%M}"


class NoteCard(QFrame):
    """One saved note; its two actions exist only while the pointer is on it."""

    clicked = pyqtSignal(object)
    promote_requested = pyqtSignal(int, str)
    delete_requested = pyqtSignal(int)

    def __init__(self, note: ScratchNote, parent=None) -> None:
        super().__init__(parent)
        self.note = note
        self.setObjectName("scratchNote")
        self.setProperty("hovered", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        body = QVBoxLayout()
        body.setContentsMargins(theme.SPACING["s_inner"], theme.SPACING["s_inner"], theme.SPACING["s_inner"], theme.SPACING["s_inner"])
        body.setSpacing(theme.SPACING["s_inline"])

        title = QLabel(note.display_title)
        title.setObjectName("scratchNoteTitle")
        if not note.judul.strip():
            title.setProperty("empty", True)
        body.addWidget(title)

        self.preview = QLabel(plain_text(note.konten))
        self.preview.setObjectName("scratchNotePreview")
        self.preview.setWordWrap(True)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        body.addWidget(self.preview)

        rule = QFrame()
        rule.setObjectName("scratchNoteRule")
        rule.setFixedHeight(1)
        body.addWidget(rule)

        footer = QHBoxLayout()
        footer.setSpacing(theme.SPACING["s_inner"])
        stamp = QLabel(relative_stamp(note.created_at))
        stamp.setObjectName("scratchNoteTime")
        footer.addWidget(stamp)
        footer.addStretch()

        self.actions = QWidget()
        self.actions.setObjectName("scratchNoteActions")
        actions = QHBoxLayout(self.actions)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(theme.SPACING["s_inner"])
        promote = QPushButton("Jadikan Tugas")
        promote.setObjectName("scratchPromote")
        promote.setIconSize(QSize(10, 10))
        theme.paint_glyph_icon(promote, str(ASSETS / "arrow-transfer-diagonal-3.svg"), "${accent}", 10)
        promote.clicked.connect(
            lambda: self.promote_requested.emit(self.note.id, plain_text(self.note.konten))
        )
        delete = QPushButton("Hapus")
        delete.setObjectName("scratchDelete")
        delete.clicked.connect(lambda: self.delete_requested.emit(self.note.id))
        actions.addWidget(promote)
        actions.addWidget(delete)
        # Hidden until the pointer enters the card: the mockup's group-hover.
        self.actions.setVisible(False)
        footer.addWidget(self.actions)
        body.addLayout(footer)
        outer.addLayout(body, 1)

    def mousePressEvent(self, event) -> None:
        """The card body is the open button; the hover actions take their own presses."""
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.note)
        super().mousePressEvent(event)

    def showEvent(self, event) -> None:
        """Cap the preview at two lines once the styled font is known.

        Wrapping depends on the width the layout finally gives the label, so a
        cap computed before polish would count the wrong number of lines.
        """
        super().showEvent(event)
        if self.preview.maximumHeight() == QWIDGETSIZE_MAX:
            self.preview.setMaximumHeight(self.preview.fontMetrics().lineSpacing() * 2)

    def enterEvent(self, event) -> None:
        self.setProperty("hovered", True)
        theme.repolish(self)
        self.actions.setVisible(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.setProperty("hovered", False)
        theme.repolish(self)
        self.actions.setVisible(False)
        super().leaveEvent(event)


class ScratchpadPanel(QWidget):
    """View for the Catatan Kilat page: editor on the left, drawer on the right."""

    promote_requested = pyqtSignal(str)

    def __init__(self, repository: ScratchpadRepository, parent=None) -> None:
        super().__init__(parent)
        self.repository = repository
        # The row the editor is currently holding, and whether anything has been
        # typed over it since. Simpan needs both to know what it is writing.
        self.loaded_note: ScratchNote | None = None
        self._dirty = False
        # A deleted note stays in storage until its toast closes without undo.
        self._pending_delete: tuple[ScratchNote, int] | None = None
        self._active_toast: SwipeToast | None = None

        columns = QHBoxLayout(self)
        columns.setSpacing(theme.SPACING["s_gap"])
        columns.setContentsMargins(0, 0, 0, 0)

        left = QVBoxLayout()
        left.setSpacing(0)
        left.addWidget(self._build_editor(), 1)
        columns.addLayout(left, 2)

        right = QVBoxLayout()
        right.setSpacing(theme.SPACING["s_inner"])
        right.addLayout(self._build_drawer_heading())
        right.addWidget(self._build_drawer(), 1)
        # A rail, not a share: the drawer keeps one readable width whatever the
        # window is doing, so the editor gets every pixel the page can spare.
        columns.addLayout(right, 0)

        shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        shortcut.activated.connect(self.save_note)

        self.refresh()

    # --- the blocks --------------------------------------------------------------

    def _build_editor(self) -> QFrame:
        card = QFrame()
        card.setObjectName("scratchEditor")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # The title is written in the document's own type, not in a field: a note
        # should not look like a form while it is being typed.
        title_box = QVBoxLayout()
        title_box.setContentsMargins(theme.SPACING["s_gap"], theme.SPACING["s_gap"], theme.SPACING["s_gap"], theme.SPACING["s_inline"])
        self.title_input = QLineEdit()
        self.title_input.setObjectName("scratchTitle")
        self.title_input.setPlaceholderText("Beri judul catatan ini...")
        title_box.addWidget(self.title_input)
        layout.addLayout(title_box)

        # Format sits above the page the way every other editor does it, which
        # leaves the whole height below it to the note itself.
        layout.addWidget(self._build_format_bar())

        body_box = QVBoxLayout()
        body_box.setContentsMargins(theme.SPACING["s_gap"], theme.SPACING["s_block"], theme.SPACING["s_gap"], theme.SPACING["s_block"])
        self.body_input = QTextEdit()
        self.body_input.setObjectName("scratchBody")
        self.body_input.setPlaceholderText("Mulai mengetik di sini...")
        body_box.addWidget(self.body_input, 1)
        layout.addLayout(body_box, 1)

        bar = QFrame()
        bar.setObjectName("scratchActionBar")
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(theme.SPACING["s_block"], theme.SPACING["s_inner"], theme.SPACING["s_block"], theme.SPACING["s_inner"])
        bar_layout.setSpacing(theme.SPACING["s_inner"])
        bar_layout.addStretch()

        clear = QPushButton("Bersihkan")
        clear.setObjectName("scratchClear")
        clear.clicked.connect(self.clear_editor)
        bar_layout.addWidget(clear)

        save = QPushButton("Simpan")
        save.setObjectName("scratchSave")
        save.setMinimumHeight(36)
        # Minimum (the button default) grows into the bar's leftover space and
        # turns Simpan into a slab; Maximum keeps it at its icon+text sizeHint.
        save.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        save.setIconSize(QSize(14, 14))
        theme.paint_glyph_icon(save, str(ASSETS / "floppy-disk.svg"), "${ink}", 14)
        save.clicked.connect(self.save_note)
        bar_layout.addWidget(save)

        self.body_input.currentCharFormatChanged.connect(self._sync_format_buttons)
        self.body_input.cursorPositionChanged.connect(self._sync_format_buttons)
        self.title_input.textChanged.connect(self._mark_dirty)
        self.body_input.textChanged.connect(self._mark_dirty)
        layout.addWidget(bar)
        return card

    def _build_format_bar(self) -> QFrame:
        """A strip rather than a floating pill: one hairline, and the buttons line
        up on the same left edge as the title and the text."""
        bar = QFrame()
        bar.setObjectName("scratchFormatBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(theme.SPACING["s_gap"], theme.SPACING["s_inline"], theme.SPACING["s_gap"], theme.SPACING["s_inline"])
        row.setSpacing(2)
        self.format_buttons: dict[str, QPushButton] = {}
        for kind, text in (("bold", "B"), ("italic", "I"), ("underline", "U")):
            button = self._format_button(kind, text)
            font = button.font()
            if kind == "bold":
                font.setBold(True)
            elif kind == "italic":
                font.setItalic(True)
            else:
                font.setUnderline(True)
            button.setFont(font)
            row.addWidget(button)
        row.addWidget(self._format_rule())
        row.addWidget(self._format_button("heading", "H2"))
        row.addWidget(self._format_rule())
        for kind, icon in (("bullet", "list-bullets.svg"), ("numbered", "list-numbers.svg")):
            button = self._format_button(kind, "")
            button.setIconSize(QSize(16, 16))
            theme.paint_glyph_icon(button, str(ASSETS / icon), "${muted}", 16)
            row.addWidget(button)
        row.addStretch()
        return bar

    def _format_button(self, kind: str, text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(f"scratchFmt{kind.capitalize()}")
        button.setCheckable(True)
        # Keeping focus in the editor preserves the selection the format applies to.
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(lambda checked=False, k=kind: self._toggle_format(k))
        self.format_buttons[kind] = button
        return button

    def _format_rule(self) -> QFrame:
        rule = QFrame()
        rule.setObjectName("scratchFormatRule")
        rule.setFixedSize(1, 16)
        return rule

    def _build_drawer_heading(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(theme.SPACING["s_inline"])
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(_glyph("inbox-tray-1.svg", "${muted}", 16))
        self.drawer_title = QLabel("TERSIMPAN (0)")
        self.drawer_title.setObjectName("scratchHeading")
        row.addWidget(self.drawer_title)
        row.addStretch()
        return row

    def _build_drawer(self) -> QScrollArea:
        scroll = SmoothScrollArea()
        scroll.setObjectName("scratchDrawer")
        scroll.setWidgetResizable(True)
        scroll.setFixedWidth(360)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.drawer_content = QWidget()
        self.drawer_content.setObjectName("scratchDrawerContent")
        self.drawer_layout = QVBoxLayout(self.drawer_content)
        self.drawer_layout.setContentsMargins(0, 0, 4, 0)
        self.drawer_layout.setSpacing(theme.SPACING["s_inner"])
        scroll.setWidget(self.drawer_content)
        self.drawer_scroll = scroll
        return scroll

    # --- behaviour ---------------------------------------------------------------

    def _toggle_format(self, kind: str) -> None:
        if kind in ("bullet", "numbered"):
            self._toggle_list(
                QTextListFormat.Style.ListDisc
                if kind == "bullet"
                else QTextListFormat.Style.ListDecimal
            )
            return
        if kind == "heading":
            self._toggle_heading()
            return
        current = self.body_input.currentCharFormat()
        fmt = QTextCharFormat()
        if kind == "bold":
            heavy = current.fontWeight() >= QFont.Weight.Bold
            fmt.setFontWeight(QFont.Weight.Normal if heavy else QFont.Weight.Bold)
        elif kind == "italic":
            fmt.setFontItalic(not current.fontItalic())
        else:
            fmt.setFontUnderline(not current.fontUnderline())
        self.body_input.mergeCurrentCharFormat(fmt)

    def _toggle_list(self, style: QTextListFormat.Style) -> None:
        cursor = self.body_input.textCursor()
        current = cursor.currentList()
        if current is None or current.format().style() != style:
            list_format = QTextListFormat()
            list_format.setStyle(style)
            cursor.createList(list_format)
        else:
            # QTextList.remove() takes one block, so a selection that spans
            # several lines has to be walked or the other lines keep their bullets.
            for position in self._scope_positions(cursor):
                block = self.body_input.document().findBlock(position)
                listed = block.textList()
                if listed is not None:
                    listed.remove(block)
        self._sync_format_buttons()

    def _toggle_heading(self) -> None:
        """Heading 2 is a block style, and Qt only writes the <h2> tag without
        growing the text, so the ladder's heading size rides along on the block."""
        document = self.body_input.document()
        blocks = [
            document.findBlock(position)
            for position in self._scope_positions(self.body_input.textCursor())
        ]
        is_heading = all(block.blockFormat().headingLevel() == HEADING_LEVEL for block in blocks)
        if is_heading:
            # Going back to a paragraph means writing the editor's own size over
            # the fragments: a merge cannot un-set a property it does not carry.
            base = document.defaultFont()
            points = (
                base.pointSizeF()
                if base.pointSizeF() > 0
                else _points(base.pixelSize(), self.body_input)
            )
        else:
            points = _points(int(theme.TYPE_SCALE["fs_heading"].removesuffix("px")), self.body_input)
        char_format = QTextCharFormat()
        char_format.setFontPointSize(points)
        for block in blocks:
            work = QTextCursor(document)
            work.setPosition(block.position())
            work.setPosition(block.position() + block.length() - 1, QTextCursor.MoveMode.KeepAnchor)
            block_format = QTextBlockFormat()
            block_format.setHeadingLevel(0 if is_heading else HEADING_LEVEL)
            work.setBlockFormat(block_format)
            # The characters already written need the size too: the heading level
            # alone only decides the tag the note is saved with.
            work.mergeCharFormat(char_format)
        self._sync_format_buttons()

    def _scope_positions(self, cursor: QTextCursor) -> list[int]:
        """The blocks a toolbar click acts on: those the selection covers, else the caret's."""
        document = self.body_input.document()
        start, end = cursor.selectionStart(), cursor.selectionEnd()
        if start == end:
            return [cursor.block().position()]
        positions: list[int] = []
        block = document.findBlock(start)
        while block.isValid() and block.position() < end:
            positions.append(block.position())
            block = block.next()
        return positions

    def _sync_format_buttons(self) -> None:
        fmt = self.body_input.currentCharFormat()
        states = {
            "bold": fmt.fontWeight() >= QFont.Weight.Bold,
            "italic": fmt.fontItalic(),
            "underline": fmt.fontUnderline(),
            "heading": self.body_input.textCursor().blockFormat().headingLevel() == HEADING_LEVEL,
        }
        current = self.body_input.textCursor().currentList()
        style = current.format().style() if current is not None else None
        states["bullet"] = style == QTextListFormat.Style.ListDisc
        states["numbered"] = style == QTextListFormat.Style.ListDecimal
        for kind, button in self.format_buttons.items():
            button.setChecked(states[kind])

    def clear_editor(self) -> None:
        self.title_input.clear()
        self.body_input.clear()
        # clear() leaves the last input char format behind, so the note after a
        # bold one would start bold with B still lit.
        self.body_input.setCurrentCharFormat(QTextCharFormat())
        self.loaded_note = None
        self._dirty = False
        self._sync_format_buttons()
        self.title_input.setFocus()

    def _mark_dirty(self) -> None:
        self._dirty = True

    def _has_draft(self) -> bool:
        return bool(self.title_input.text().strip() or self.body_input.toPlainText().strip())

    def _open_note(self, note: ScratchNote) -> None:
        """Clicking a saved note brings it back into the editor. A draft that was
        typed and never saved goes to the drawer first, so the click cannot eat it."""
        kept_draft = self._dirty and self._has_draft()
        if kept_draft:
            self.repository.add(judul=self.title_input.text(), konten=self.body_input.toHtml())
        self.title_input.setText(note.judul)
        if _is_rich(note.konten):
            self.body_input.setHtml(note.konten)
        else:
            self.body_input.setPlainText(note.konten)
        # Loading is not typing: the editor now mirrors the row exactly.
        self.loaded_note = note
        self._dirty = False
        self._sync_format_buttons()
        if kept_draft:
            self.refresh()

    def ask_save_choice(self, note: ScratchNote) -> str:
        """Ask whether a retitled note overwrites the row it was opened from.
        Returns ``"update"``, ``"new"`` or ``"cancel"``."""
        dialog = message_dialog.MessageDialog(
            self,
            "Judul catatan berubah",
            "Judul yang kamu tulis berbeda dari catatan yang kamu buka. "
            "Perbarui catatan itu, atau simpan sebagai catatan baru?",
            "question",
            [
                ("Batal", "secondary", _SAVE_CANCEL),
                ("Simpan sebagai baru", "primary", _SAVE_AS_NEW),
                # A rewrite throws the old text away, so it wears the destructive skin
                # and never sits under Enter.
                ("Timpa catatan ini", "danger", _SAVE_OVERWRITE),
            ],
            _SAVE_AS_NEW,
        )
        return {
            _SAVE_AS_NEW: "new",
            _SAVE_OVERWRITE: "update",
        }.get(dialog.exec(), "cancel")

    def save_note(self) -> None:
        if not self._has_draft():
            return
        judul = self.title_input.text()
        konten = self.body_input.toHtml()
        target = self.loaded_note
        if target is not None and judul.strip() != target.judul:
            choice = self.ask_save_choice(target)
            if choice == "cancel":
                return
            if choice == "new":
                target = None
        if target is None:
            saved = self.repository.add(judul=judul, konten=konten)
        else:
            self.repository.update(target.id, judul=judul, konten=konten)
            saved = None
        self.clear_editor()
        self.refresh(pop_note_id=saved.id if saved is not None else None)

    def refresh(self, pop_note_id: int | None = None) -> None:
        pending_id = self._pending_delete[0].id if self._pending_delete is not None else None
        notes = [note for note in self.repository.list_recent() if note.id != pending_id]
        self.drawer_title.setText(f"TERSIMPAN ({len(notes)})")
        while self.drawer_layout.count():
            item = self.drawer_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                if isinstance(widget, _PopProxyWidget):
                    # A stale proxy whose animation finishes after the rebuild
                    # would re-insert its card at index 0 and shuffle the drawer.
                    for anim in widget.findChildren(QVariantAnimation):
                        anim.stop()
                widget.deleteLater()
        if not notes:
            empty = QLabel("Belum ada catatan tersimpan.")
            empty.setObjectName("scratchDrawerEmpty")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.drawer_layout.addWidget(empty)
        for position, note in enumerate(notes):
            card = NoteCard(note)
            card.clicked.connect(self._open_note)
            card.promote_requested.connect(lambda _id, konten: self.promote_requested.emit(konten))
            card.delete_requested.connect(self._delete)
            if pop_note_id is not None and note.id == pop_note_id and position == 0:
                # Polish and cap the preview before the snapshot, the way showEvent
                # would once the card is on screen.
                card.ensurePolished()
                if card.preview.maximumHeight() == QWIDGETSIZE_MAX:
                    card.preview.setMaximumHeight(card.preview.fontMetrics().lineSpacing() * 2)
                animate_card_pop_in(self.drawer_layout, card, insert_index=0)
            else:
                self.drawer_layout.addWidget(card)
        self.drawer_layout.addStretch()
        if pop_note_id is not None:
            self.drawer_scroll.verticalScrollBar().setValue(0)

    def _delete(self, note_id: int) -> None:
        notes = self.repository.list_recent()
        index = next((i for i, note in enumerate(notes) if note.id == note_id), None)
        if index is None:
            return
        note = notes[index]
        if self._pending_delete is not None:
            # A second delete commits the first note before its toast is replaced.
            previous, _ = self._pending_delete
            self._pending_delete = None
            self.repository.delete(previous.id)
            if self._active_toast is not None:
                toast, self._active_toast = self._active_toast, None
                toast.dismiss("close", instant=True)
        self._pending_delete = (note, index)
        if self.loaded_note is not None and self.loaded_note.id == note_id:
            # The row the editor mirrors is gone; Simpan has nothing left to update.
            self.loaded_note = None
        self.refresh()
        self._show_delete_toast(note)

    def _show_delete_toast(self, note: ScratchNote) -> None:
        title = note.display_title
        description = title if len(title) <= 32 else title[:29].rstrip() + "…"

        def on_action() -> None:
            if self._pending_delete is not None and self._pending_delete[0].id == note.id:
                self._pending_delete = None
            self.refresh()
            if self.loaded_note is None and not self._has_draft():
                self._open_note(note)

        def on_close(reason: str) -> None:
            if self._active_toast is toast:
                self._active_toast = None
            if reason == "action":
                return
            if self._pending_delete is not None and self._pending_delete[0].id == note.id:
                self._pending_delete = None
                self.repository.delete(note.id)

        toast = SwipeToast(
            self.window(),
            title="Catatan dihapus",
            description=description,
            action_label="Urungkan",
            on_action=on_action,
            on_close=on_close,
            fuse_color=theme.active().accent or "#D6BE96",
            duration_ms=4500,
        )
        self._active_toast = toast
