"""Themed stand-ins for the native message boxes, which ignore the palette entirely."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.ui import theme

# glyph, colour, backing colour — the badge reads as one token pair, not a Windows icon
_KINDS: dict[str, tuple[str, str, str]] = {
    "question": ("?", "${accent}", "${accent_deep_bg}"),
    "info": ("✦", "${info}", "${info_deep_bg}"),
    "warning": ("!", "${warn}", "${warn_deep_bg}"),
    "danger": ("✕", "${danger}", "${danger_deep_bg}"),
}

_ACCEPTED = int(QDialog.DialogCode.Accepted)
_REJECTED = int(QDialog.DialogCode.Rejected)


class MessageDialog(QDialog):
    """A card-sized question or notice that speaks the active theme."""

    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        message: str,
        kind: str,
        actions: list[tuple[str, str, int]],
        default_role: int,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(420)
        self.setMaximumWidth(560)
        self._cancel_role = next((role for _, _, role in actions if role != default_role), default_role)
        self.setPalette(theme.build_palette())
        theme.paint(self, "QDialog { background: ${bg}; }")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)

        glyph, color, backing = _KINDS[kind]
        head = QHBoxLayout()
        head.setSpacing(12)
        badge = QLabel(glyph)
        badge.setFixedSize(36, 36)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        theme.paint(
            badge,
            "background: " + backing + "; color: " + color + "; border-radius: ${r_circle};"
            " font-size: 16px; font-weight: 700;",
        )
        head.addWidget(badge)

        title_lbl = QLabel(title)
        theme.paint(title_lbl, "color: ${text}; font-size: ${fs_heading}; font-weight: 700;")
        head.addWidget(title_lbl, 1)
        layout.addLayout(head)

        body = QLabel(message)
        body.setWordWrap(True)
        theme.paint(body, "color: ${muted}; font-size: ${fs_body};")
        layout.addWidget(body)

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addStretch()
        for label, object_name, role in actions:
            button = QPushButton(label)
            button.setObjectName(object_name)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setDefault(role == default_role)
            button.clicked.connect(lambda _=False, value=role: self.done(value))
            row.addWidget(button)
        layout.addLayout(row)

    def reject(self) -> None:
        """Esc and the title-bar X answer the same way as the backing-out button."""
        self.done(self._cancel_role)


def confirm(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    yes: str = "Ya",
    no: str = "Batal",
    destructive: bool = False,
) -> bool:
    """Ask the user; True only when they press the affirmative button."""
    return (
        MessageDialog(
            parent,
            title,
            message,
            "danger" if destructive else "question",
            [
                (no, "secondary", _REJECTED),
                (yes, "danger" if destructive else "primary", _ACCEPTED),
            ],
            # Enter must never fire a deletion.
            _REJECTED if destructive else _ACCEPTED,
        ).exec()
        == QDialog.DialogCode.Accepted
    )


def inform(parent: QWidget | None, title: str, message: str, *, kind: str = "info") -> None:
    MessageDialog(parent, title, message, kind, [("Tutup", "primary", _ACCEPTED)], _ACCEPTED).exec()


def warn(parent: QWidget | None, title: str, message: str) -> None:
    inform(parent, title, message, kind="warning")
