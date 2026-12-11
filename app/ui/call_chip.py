import math
import time
from typing import Callable, Optional

try:
    from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QTimer, QVariantAnimation
    from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
    from PySide6.QtWidgets import QWidget
except ImportError:
    from PyQt6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QTimer, QVariantAnimation
    from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
    from PyQt6.QtWidgets import QWidget


HOLD_AT = 0.90
SHAKE_KEYFRAMES = [0.0, -1.0, 1.0, -0.66, 0.66, -0.33, 0.0]


def _fmt_ms(ms: float) -> str:
    if ms < 10000.0:
        return f"{round(ms)} ms"
    return f"{ms / 1000.0:.1f} s"


def _glyph_of(status: str) -> str:
    if status == "done":
        return "check"
    if status == "error":
        return "retry"
    return "tool"


class CallChip(QWidget):
    """
    Native Python port dari CallChip:
    - Sweep progress fill otomatis hingga 90% (HOLD_AT) saat 'running', penuh 100% saat 'done'
    - Live elapsed timer (ms -> s) di sisi kanan
    - Transisi ikon vertikal halus (dokumen -> centang -> retry)
    - Efek damped horizontal shake + wash merah & klik-untuk-retry saat 'error'
    """

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        name: str = "PDF",
        argument: str = "",
        status: str = "idle",  # "idle" | "running" | "done" | "error"
        expected_ms: int = 2500,
        height: int = 36,
        radius: int = 10,
        surface_color: str = "#1B1C18",
        ink_color: str = "#F2EFE9",
        progress_color: str = "#D6BE96",
        progress_opacity: float = 0.14,
        done_color: str = "#22c55e",
        error_color: str = "#ef4444",
        wash_opacity: float = 0.16,
        shake_px: float = 6.0,
        show_timer: bool = True,
        on_retry: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedHeight(height)

        self._name = name
        self._argument = argument
        self._status = status
        self._expected_ms = max(200, expected_ms)
        self._radius = float(radius)
        self._surface = QColor(surface_color)
        self._ink = QColor(ink_color)
        self._progress_col = QColor(progress_color)
        self._progress_opacity = progress_opacity
        self._done_col = QColor(done_color)
        self._error_col = QColor(error_color)
        self._wash_opacity = wash_opacity
        self._shake_px = shake_px
        self._show_timer = show_timer
        self._on_retry = on_retry

        self._fraction = 0.0
        self._elapsed_ms = 0.0
        self._started_at = 0.0
        self._shake_offset = 0.0
        self._pressed = False

        self._cur_glyph = _glyph_of(status)
        self._prev_glyph: Optional[str] = None
        self._glyph_t = 1.0

        # Animasi progress sweep
        self._fill_anim = QVariantAnimation(self)
        self._fill_anim.valueChanged.connect(self._on_fill_val)

        # Animasi roll glyph ikon
        self._glyph_anim = QVariantAnimation(self)
        self._glyph_anim.setDuration(220)
        self._glyph_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._glyph_anim.valueChanged.connect(self._on_glyph_val)

        # Animasi horizontal shake saat error
        self._shake_anim = QVariantAnimation(self)
        self._shake_anim.setDuration(450)
        self._shake_anim.setStartValue(0.0)
        self._shake_anim.setEndValue(1.0)
        self._shake_anim.valueChanged.connect(self._on_shake_val)
        self._shake_anim.finished.connect(self._on_shake_done)

        # Timer 60fps untuk live clock
        self._clock_timer = QTimer(self)
        self._clock_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._clock_timer.setInterval(16)
        self._clock_timer.timeout.connect(self._on_clock_tick)

        if status != "idle":
            self.set_status(status, animate=False)

    def set_accent_color(self, hex_color: str) -> None:
        self._progress_col = QColor(hex_color)
        self.update()

    def set_step(self, name: str, argument: str) -> None:
        """Perbarui label tahap & nama file saat proses berjalan tanpa me-reset timer."""
        self._name = name
        self._argument = argument
        self.update()

    def set_status(
        self,
        status: str,
        name: Optional[str] = None,
        argument: Optional[str] = None,
        expected_ms: Optional[int] = None,
        animate: bool = True,
        reset_timer: bool = True,
    ) -> None:
        if name is not None:
            self._name = name
        if argument is not None:
            self._argument = argument
        if expected_ms is not None:
            self._expected_ms = max(200, expected_ms)

        prev_status = self._status
        self._status = status

        # Transisi ikon jika berubah
        next_glyph = _glyph_of(status)
        if next_glyph != self._cur_glyph:
            self._prev_glyph = self._cur_glyph
            self._cur_glyph = next_glyph
            if animate:
                self._glyph_anim.stop()
                self._glyph_anim.setStartValue(0.0)
                self._glyph_anim.setEndValue(1.0)
                self._glyph_anim.start()
            else:
                self._glyph_t = 1.0

        # Atur kursor jika error & retry tersedia
        if status == "error" and self._on_retry is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            self.unsetCursor()

        if status == "running":
            self._shake_anim.stop()
            self._shake_offset = 0.0
            if reset_timer or prev_status != "running":
                self._elapsed_ms = 0.0
                self._started_at = time.perf_counter()
                self._clock_timer.start()
                self._animate_fill(0.0, HOLD_AT, self._expected_ms, QEasingCurve.Type.OutCubic, animate)
            else:
                self.update()

        elif status == "done":
            if self._clock_timer.isActive():
                self._elapsed_ms = (time.perf_counter() - self._started_at) * 1000.0
                self._clock_timer.stop()
            self._animate_fill(self._fraction, 1.0, 240, QEasingCurve.Type.OutCubic, animate)

        elif status == "error":
            if self._clock_timer.isActive():
                self._elapsed_ms = (time.perf_counter() - self._started_at) * 1000.0
                self._clock_timer.stop()
            self._fill_anim.stop()
            if animate and self._shake_px > 0:
                self._shake_anim.stop()
                self._shake_anim.start()
            self.update()

        else:  # "idle"
            self._clock_timer.stop()
            self._fill_anim.stop()
            self._shake_anim.stop()
            self._fraction = 0.0
            self._elapsed_ms = 0.0
            self._shake_offset = 0.0
            self.update()

    def _animate_fill(
        self, start: float, end: float, duration_ms: int, curve: QEasingCurve.Type, animate: bool
    ) -> None:
        self._fill_anim.stop()
        if not animate:
            self._fraction = end
            self.update()
            return
        self._fill_anim.setStartValue(float(start))
        self._fill_anim.setEndValue(float(end))
        self._fill_anim.setDuration(max(50, duration_ms))
        self._fill_anim.setEasingCurve(curve)
        self._fill_anim.start()

    def _on_fill_val(self, val) -> None:
        self._fraction = float(val)
        self.update()

    def _on_glyph_val(self, val) -> None:
        self._glyph_t = float(val)
        self.update()

    def _on_shake_val(self, val) -> None:
        t = float(val)
        n = len(SHAKE_KEYFRAMES) - 1
        pos = t * n
        idx = min(n - 1, int(pos))
        frac = pos - idx
        # Smoothstep interpolation antar keyframe
        s = frac * frac * (3.0 - 2.0 * frac)
        k = SHAKE_KEYFRAMES[idx] * (1.0 - s) + SHAKE_KEYFRAMES[idx + 1] * s
        self._shake_offset = k * self._shake_px
        self.update()

    def _on_shake_done(self) -> None:
        self._shake_offset = 0.0
        self.update()

    def _on_clock_tick(self) -> None:
        if self._status != "running":
            self._clock_timer.stop()
            return
        self._elapsed_ms = (time.perf_counter() - self._started_at) * 1000.0
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._status == "error" and self._on_retry:
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._pressed:
            self._pressed = False
            self.update()
            if self.rect().contains(event.position().toPoint()) and self._status == "error" and self._on_retry:
                self._on_retry()
        super().mouseReleaseEvent(event)

    def _draw_glyph(self, painter: QPainter, kind: str, cx: float, cy: float, size: float, alpha: float) -> None:
        if alpha <= 0.01:
            return
        painter.save()
        painter.setOpacity(alpha)
        r = size * 0.5

        if kind == "check":
            col = QColor(self._done_col)
            pen = QPen(col, 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            path = QPainterPath()
            path.moveTo(cx - r * 0.62, cy + r * 0.05)
            path.lineTo(cx - r * 0.15, cy + r * 0.52)
            path.lineTo(cx + r * 0.68, cy - r * 0.45)
            painter.drawPath(path)

        elif kind == "retry":
            col = QColor(self._error_col)
            pen = QPen(col, 1.75, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            arc_rect = QRectF(cx - r * 0.65, cy - r * 0.65, r * 1.3, r * 1.3)
            painter.drawArc(arc_rect, 45 * 16, 285 * 16)
            # Panah kecil di ujung arc
            ax = cx + r * 0.46
            ay = cy - r * 0.46
            painter.drawLine(QPointF(ax, ay), QPointF(ax - r * 0.34, ay))
            painter.drawLine(QPointF(ax, ay), QPointF(ax, ay + r * 0.34))

        else:  # "tool" -> ikon dokumen PDF
            col = QColor(self._progress_col)
            pen = QPen(col, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            w = r * 1.15
            h = r * 1.45
            fold = w * 0.36
            x0, y0 = cx - w * 0.5, cy - h * 0.5
            x1, y1 = cx + w * 0.5, cy + h * 0.5
            doc = QPainterPath()
            doc.moveTo(x0, y0)
            doc.lineTo(x1 - fold, y0)
            doc.lineTo(x1, y0 + fold)
            doc.lineTo(x1, y1)
            doc.lineTo(x0, y1)
            doc.closeSubpath()
            painter.drawPath(doc)
            painter.drawLine(QPointF(x1 - fold, y0), QPointF(x1 - fold, y0 + fold))
            painter.drawLine(QPointF(x1 - fold, y0 + fold), QPointF(x1, y0 + fold))

        painter.restore()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Sisakan ruang horizontal 6px agar efek shake tidak terpotong batas widget
        margin_x = abs(self._shake_px) if self._shake_px > 0 else 0.0
        rect = QRectF(
            margin_x + self._shake_offset + 0.5,
            0.5,
            max(20.0, self.width() - (margin_x * 2.0) - 1.0),
            self.height() - 1.0,
        )

        if self._pressed:
            rect.adjust(1.0, 0.5, -1.0, -0.5)

        clip = QPainterPath()
        clip.addRoundedRect(rect, self._radius, self._radius)
        painter.setClipPath(clip)

        # 1. Surface dasar
        painter.fillPath(clip, self._surface)

        # 2. Progress fill / status wash
        if self._fraction > 0.001:
            if self._status == "done":
                fill_col = QColor(self._done_col)
                fill_col.setAlphaF(self._wash_opacity)
            elif self._status == "error":
                fill_col = QColor(self._error_col)
                fill_col.setAlphaF(self._wash_opacity)
            else:
                fill_col = QColor(self._progress_col)
                fill_col.setAlphaF(self._progress_opacity)

            fill_rect = QRectF(rect.left(), rect.top(), rect.width() * self._fraction, rect.height())
            painter.fillRect(fill_rect, fill_col)

        # 3. Border tipis sesuai status
        painter.setClipping(False)
        if self._status == "done":
            bcol = QColor(self._done_col)
            bcol.setAlpha(95)
        elif self._status == "error":
            bcol = QColor(self._error_col)
            bcol.setAlpha(115)
        else:
            bcol = QColor(255, 255, 255, 24)
        painter.setPen(QPen(bcol, 1.0))
        painter.drawRoundedRect(rect, self._radius, self._radius)

        # 4. Konten dalam chip (Ikon + Nama + Argumen + Timer)
        pad_x = 12.0
        cy = rect.center().y()
        icon_box = 15.0
        icon_cx = rect.left() + pad_x + icon_box * 0.5

        # Roll vertikal ikon saat status berubah
        if self._glyph_t < 1.0 and self._prev_glyph:
            dy = (1.0 - self._glyph_t) * 10.0
            self._draw_glyph(painter, self._prev_glyph, icon_cx, cy - (10.0 - dy), icon_box, 1.0 - self._glyph_t)
            self._draw_glyph(painter, self._cur_glyph, icon_cx, cy + dy, icon_box, self._glyph_t)
        else:
            self._draw_glyph(painter, self._cur_glyph, icon_cx, cy, icon_box, 1.0)

        # Font setup
        font_px = max(11, round(self.height() * 0.34))
        f_name = QFont("Segoe UI", -1)
        f_name.setPixelSize(font_px)
        f_name.setWeight(QFont.Weight.DemiBold)

        f_arg = QFont("Consolas", -1)
        f_arg.setStyleHint(QFont.StyleHint.Monospace)
        f_arg.setPixelSize(max(10, font_px - 1))

        # Hitung lebar timer di sisi kanan
        right_edge = rect.right() - pad_x
        timer_w = 0.0
        timer_text = ""
        if self._show_timer:
            timer_text = "—" if (self._status == "idle" and self._elapsed_ms <= 0) else _fmt_ms(self._elapsed_ms)
            painter.setFont(f_arg)
            fm_t = QFontMetrics(f_arg)
            timer_w = float(fm_t.horizontalAdvance(timer_text)) + 10.0
            t_col = QColor(self._ink)
            t_col.setAlpha(135)
            painter.setPen(t_col)
            painter.drawText(
                QRectF(right_edge - timer_w, rect.top(), timer_w, rect.height()),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                timer_text,
            )

        # Gambar nama tahap (mis. "Konversi" / "Selesai" / "Gagal")
        cursor_x = icon_cx + icon_box * 0.5 + 9.0
        painter.setFont(f_name)
        fm_n = QFontMetrics(f_name)
        name_w = float(fm_n.horizontalAdvance(self._name))
        n_col = QColor(self._ink)
        n_col.setAlpha(235)
        painter.setPen(n_col)
        painter.drawText(
            QRectF(cursor_x, rect.top(), name_w + 2.0, rect.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._name,
        )

        # Gambar argumen (nama file / progres langkah) dengan auto-elide
        arg_left = cursor_x + name_w + 8.0
        arg_avail = (right_edge - timer_w) - arg_left - 4.0
        if self._argument and arg_avail > 16.0:
            painter.setFont(f_arg)
            fm_a = QFontMetrics(f_arg)
            elided = fm_a.elidedText(self._argument, Qt.TextElideMode.ElideMiddle, int(arg_avail))
            a_col = QColor(self._ink)
            a_col.setAlpha(130)
            painter.setPen(a_col)
            painter.drawText(
                QRectF(arg_left, rect.top(), arg_avail, rect.height()),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                elided,
            )