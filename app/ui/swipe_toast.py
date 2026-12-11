import time
from typing import Callable, List, Optional, Tuple

try:
    from PySide6.QtCore import (
        QEasingCurve,
        QEvent,
        QObject,
        QPoint,
        QRectF,
        Qt,
        QTimer,
        QVariantAnimation,
    )
    from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
    from PySide6.QtWidgets import (
        QHBoxLayout,
        QLabel,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )
except ImportError:
    from PyQt6.QtCore import (
        QEasingCurve,
        QEvent,
        QObject,
        QPoint,
        QRectF,
        Qt,
        QTimer,
        QVariantAnimation,
    )
    from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
    from PyQt6.QtWidgets import (
        QHBoxLayout,
        QLabel,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )


DEAD_ZONE = 3.0
RESIST_PX = 24.0
FLICK_VELOCITY = 0.11  # px/ms


def _rubberband(over: float, dim: float = RESIST_PX, c: float = 0.55) -> float:
    return (over * dim * c) / (dim + c * abs(over))


def _velocity_of(hist: List[Tuple[float, float]]) -> float:
    if len(hist) < 2:
        return 0.0
    t0, y0 = hist[0]
    t1, y1 = hist[-1]
    now_ms = time.perf_counter() * 1000.0
    if now_ms - t1 > 100.0:
        return 0.0
    return (y1 - y0) / max(1.0, t1 - t0)


class SwipeToast(QWidget):
    """
    Native Python port dari SwipeToast:
    - Slide-in / slide-out halus dari bawah layar
    - Countdown fuse bar di tepi bawah (pause saat hover / drag)
    - Drag ke bawah untuk dismiss (flick / > swipe_distance), tarik ke atas dengan rubberband & spring snap-back
    - Tombol aksi (mis. 'Urungkan') & tombol tutup / tombol Escape
    """

    def __init__(
        self,
        parent: QWidget,
        title: str = "Catatan dihapus",
        description: str = "",
        action_label: str = "Urungkan",
        on_action: Optional[Callable[[], None]] = None,
        on_close: Optional[Callable[[str], None]] = None,
        bg_color: str = "#1C1D19",
        ink_color: str = "#F2EFE9",
        fuse_color: str = "#D6BE96",
        width: int = 372,
        radius: int = 12,
        duration_ms: int = 4500,
        swipe_distance: float = 40.0,
        pause_on_hover: bool = True,
        close_button: bool = True,
    ):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)

        self._on_action = on_action
        self._on_close = on_close
        self._bg_color = QColor(bg_color)
        self._bg_color.setAlpha(242)
        self._ink_color = QColor(ink_color)
        self._fuse_color = QColor(fuse_color)
        self._radius = float(radius)
        self._duration_ms = max(0, duration_ms)
        self._swipe_distance = swipe_distance
        self._pause_on_hover = pause_on_hover

        self._phase = "open"  # "open" | "closing" | "gone"
        self._y_offset = 44.0
        self._elapsed_ms = 0.0
        self._last_tick = time.perf_counter()
        self._hover = False
        self._interacting = False

        # Drag state
        self._drag_active = False
        self._drag_moved = False
        self._drag_start_y = 0.0
        self._drag_grab = 0.0
        self._drag_hist: List[Tuple[float, float]] = []

        self.setFixedWidth(width)
        self._build_ui(title, description, action_label, close_button)
        self.adjustSize()

        # Animasi posisi Y (entrance, exit, spring snap-back)
        self._y_anim = QVariantAnimation(self)
        self._y_anim.valueChanged.connect(self._on_y_anim_value)
        self._y_anim.finished.connect(self._on_y_anim_finished)

        # Timer 60fps untuk fuse bar
        self._fuse_timer = QTimer(self)
        self._fuse_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._fuse_timer.setInterval(16)
        self._fuse_timer.timeout.connect(self._on_fuse_tick)

        if parent is not None:
            parent.installEventFilter(self)

        self._reposition()
        self.show()
        self.raise_()
        self._animate_y(start=44.0, end=0.0, duration=320, curve=QEasingCurve.Type.OutCubic)
        if self._duration_ms > 0:
            self._fuse_timer.start()

    def _build_ui(self, title: str, description: str, action_label: str, close_button: bool) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(14, 11, 12, 13)
        root.setSpacing(10)

        # Indikator ikon kecil bulat
        badge = QLabel("✕", self)
        badge.setFixedSize(22, 22)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(
            f"""
            background-color: rgba(255, 255, 255, 0.07);
            color: {self._fuse_color.name()};
            border-radius: 11px;
            font-size: 10px;
            font-weight: 700;
            """
        )
        root.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)

        # Teks judul & deskripsi catatan
        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)

        lbl_title = QLabel(title, self)
        lbl_title.setStyleSheet(
            f"color: {self._ink_color.name()}; font-size: 12.5px; font-weight: 600; background: transparent;"
        )
        text_col.addWidget(lbl_title)

        if description:
            lbl_desc = QLabel(description, self)
            lbl_desc.setStyleSheet(
                "color: rgba(242, 239, 233, 0.58); font-size: 11.5px; background: transparent;"
            )
            lbl_desc.setMaximumWidth(190)
            text_col.addWidget(lbl_desc)

        root.addLayout(text_col, 1)

        # Tombol aksi ('Urungkan')
        if action_label:
            btn_action = QPushButton(action_label, self)
            btn_action.setCursor(Qt.CursorShape.PointingHandCursor)
            r, g, b, _ = self._fuse_color.getRgb()
            btn_action.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: rgba({r}, {g}, {b}, 0.16);
                    color: {self._fuse_color.name()};
                    border: 1px solid rgba({r}, {g}, {b}, 0.35);
                    border-radius: 7px;
                    padding: 5px 11px;
                    font-size: 11.5px;
                    font-weight: 600;
                }}
                QPushButton:hover {{
                    background-color: rgba({r}, {g}, {b}, 0.26);
                }}
                """
            )
            btn_action.clicked.connect(self._trigger_action)
            root.addWidget(btn_action, 0, Qt.AlignmentFlag.AlignVCenter)

        # Tombol tutup (X)
        if close_button:
            btn_close = QPushButton("✕", self)
            btn_close.setFixedSize(22, 22)
            btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_close.setStyleSheet(
                """
                QPushButton {
                    background: transparent;
                    color: rgba(242, 239, 233, 0.45);
                    border: none;
                    border-radius: 6px;
                    font-size: 11px;
                }
                QPushButton:hover {
                    background: rgba(255, 255, 255, 0.08);
                    color: rgba(242, 239, 233, 0.9);
                }
                """
            )
            btn_close.clicked.connect(lambda: self.dismiss("close"))
            root.addWidget(btn_close, 0, Qt.AlignmentFlag.AlignVCenter)

    def _reposition(self) -> None:
        p = self.parentWidget()
        if p is None:
            return
        x = max(16, (p.width() - self.width()) // 2)
        base_y = p.height() - self.height() - 24
        self.move(x, round(base_y + self._y_offset))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self._reposition()
        return False

    def _animate_y(self, start: float, end: float, duration: int, curve: QEasingCurve.Type) -> None:
        self._y_anim.stop()
        self._y_anim.setStartValue(float(start))
        self._y_anim.setEndValue(float(end))
        self._y_anim.setDuration(duration)
        ec = QEasingCurve(curve)
        if curve == QEasingCurve.Type.OutBack:
            ec.setOvershoot(1.15)
        self._y_anim.setEasingCurve(ec)
        self._y_anim.start()

    def _on_y_anim_value(self, val) -> None:
        self._y_offset = float(val)
        self._reposition()

    def _on_y_anim_finished(self) -> None:
        if self._phase == "closing":
            self._finish_close()

    def _on_fuse_tick(self) -> None:
        now = time.perf_counter()
        dt_ms = (now - self._last_tick) * 1000.0
        self._last_tick = now

        if self._phase != "open" or self._hover or self._interacting or not self.isVisible():
            return

        self._elapsed_ms += dt_ms
        if self._elapsed_ms >= self._duration_ms:
            self._elapsed_ms = float(self._duration_ms)
            self.update()
            self.dismiss("timeout")
            return
        self.update()

    def _trigger_action(self) -> None:
        if self._phase != "open":
            return
        if self._on_action:
            self._on_action()
        self.dismiss("action", instant=True)

    def dismiss(self, reason: str = "timeout", instant: bool = False) -> None:
        if self._phase != "open":
            return
        self._phase = "closing"
        self._close_reason = reason
        self._fuse_timer.stop()

        if instant:
            self._finish_close()
        else:
            exit_target = float(self.height() + 36)
            self._animate_y(start=self._y_offset, end=exit_target, duration=230, curve=QEasingCurve.Type.OutCubic)

    def _finish_close(self) -> None:
        if self._phase == "gone":
            return
        self._phase = "gone"
        self._fuse_timer.stop()
        p = self.parentWidget()
        if p is not None:
            p.removeEventFilter(self)
        if self._on_close:
            self._on_close(getattr(self, "_close_reason", "timeout"))
        self.hide()
        self.deleteLater()

    # --- Interaksi Hover, Keyboard & Swipe ---
    def enterEvent(self, event) -> None:
        if self._pause_on_hover:
            self._hover = True
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        super().leaveEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.dismiss("escape", instant=True)
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._phase == "open":
            self._y_anim.stop()
            self._drag_active = True
            self._drag_moved = False
            self._interacting = True
            self._drag_start_y = event.globalPosition().y()
            self._drag_grab = self._drag_start_y - self._y_offset
            self._drag_hist = [(time.perf_counter() * 1000.0, self._y_offset)]
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if not self._drag_active:
            super().mouseMoveEvent(event)
            return
        gy = event.globalPosition().y()
        if not self._drag_moved and abs(gy - self._drag_start_y) < DEAD_ZONE:
            return
        self._drag_moved = True
        raw = gy - self._drag_grab
        self._y_offset = raw if raw >= 0.0 else _rubberband(raw)
        self._reposition()

        self._drag_hist.append((time.perf_counter() * 1000.0, self._y_offset))
        if len(self._drag_hist) > 4:
            self._drag_hist.pop(0)

    def mouseReleaseEvent(self, event) -> None:
        if not self._drag_active:
            super().mouseReleaseEvent(event)
            return
        self._drag_active = False
        self._interacting = False
        dy = self._y_offset
        v = _velocity_of(self._drag_hist)

        if dy > 0.0 and (v > FLICK_VELOCITY or (dy >= self._swipe_distance and v >= 0.0)):
            self.dismiss("swipe", instant=False)
            return

        if self._drag_moved:
            self._animate_y(start=dy, end=0.0, duration=420, curve=QEasingCurve.Type.OutBack)
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(rect, self._radius, self._radius)
        painter.setClipPath(clip)

        # Background permukaan toast
        painter.fillPath(clip, self._bg_color)

        # Countdown fuse bar di bagian paling bawah
        if self._duration_ms > 0:
            progress = max(0.0, min(1.0, 1.0 - (self._elapsed_ms / self._duration_ms)))
            fuse_h = 2.5
            fuse_rect = QRectF(0.0, rect.bottom() - fuse_h + 0.5, rect.width() * progress, fuse_h)
            painter.fillRect(fuse_rect, self._fuse_color)

        # Garis tepi halus
        painter.setClipping(False)
        painter.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
        painter.drawRoundedRect(rect, self._radius, self._radius)