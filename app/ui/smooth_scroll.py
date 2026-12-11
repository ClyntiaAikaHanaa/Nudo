from __future__ import annotations

from math import exp

from PyQt6.QtCore import QElapsedTimer, QEvent, QObject, QTimer, Qt
from PyQt6.QtGui import QHideEvent, QWheelEvent
from PyQt6.QtWidgets import QApplication, QScrollArea, QScrollBar, QWidget


class _ScrollMotion(QObject):
    LERP = 0.1

    def __init__(self, bar: QScrollBar) -> None:
        super().__init__(bar)
        self.bar = bar
        self._position = float(bar.value())
        self._target = self._position
        self._writing = False
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        bar.valueChanged.connect(self._value_changed)
        bar.rangeChanged.connect(self._range_changed)
        bar.sliderPressed.connect(self.stop)
        bar.actionTriggered.connect(self.stop)

    def stop(self) -> None:
        self._timer.stop()
        self._position = self._target = float(self.bar.value())

    def _value_changed(self, value: int) -> None:
        if not self._writing:
            self.stop()

    def _range_changed(self, minimum: int, maximum: int) -> None:
        self._target = max(minimum, min(maximum, self._target))
        self._position = max(minimum, min(maximum, self._position))
        if self._position == self._target:
            self.stop()

    def scroll_by(self, pixels: float) -> bool:
        if not pixels or self.bar.isSliderDown():
            return False
        target = max(self.bar.minimum(), min(self.bar.maximum(), self._target + pixels))
        changed = target != self._target
        if target == self._position:
            self.stop()
            return changed
        self._target = target
        if not self._timer.isActive():
            self._clock.start()
            self._timer.start()
        return True

    def _tick(self) -> None:
        seconds = self._clock.nsecsElapsed() / 1_000_000_000
        self._clock.restart()
        self._advance(seconds)

    def _advance(self, seconds: float) -> None:
        # Time-based damping preserves Lenis's lerp feel even when a frame arrives late.
        blend = 1 - exp(-self.LERP * 60 * seconds)
        self._position += (self._target - self._position) * blend
        finished = abs(self._target - self._position) < 0.5
        if finished:
            self._position = self._target
        self._writing = True
        try:
            self.bar.setValue(round(self._position))
        finally:
            self._writing = False
        if finished:
            # Keep subpixel input between gestures instead of rounding it away.
            self._timer.stop()


class SmoothScrollArea(QScrollArea):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._horizontal_motion = _ScrollMotion(self.horizontalScrollBar())
        self._vertical_motion = _ScrollMotion(self.verticalScrollBar())
        self.horizontalScrollBar().installEventFilter(self)
        self.verticalScrollBar().installEventFilter(self)

    def scroll_by(self, *, dx: float = 0, dy: float = 0) -> bool:
        horizontal = self._horizontal_motion.scroll_by(dx)
        vertical = self._vertical_motion.scroll_by(dy)
        return horizontal or vertical

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Wheel and isinstance(obj, QScrollBar):
            self._handle_wheel(event, horizontal=obj.orientation() == Qt.Orientation.Horizontal)
            return True
        return super().eventFilter(obj, event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        self._handle_wheel(event)

    def _handle_wheel(self, event: QWheelEvent, horizontal: bool = False) -> None:
        if event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.MetaModifier
        ):
            event.ignore()
            return
        pixels = event.pixelDelta()
        if not pixels.isNull():
            dx, dy = -pixels.x(), -pixels.y()
        else:
            # Lenis normalizes line-mode wheels to 100/6 pixels per line.
            step = QApplication.wheelScrollLines() * (100 / 6)
            dx = -event.angleDelta().x() / 120 * step
            dy = -event.angleDelta().y() / 120 * step
        if (horizontal or event.modifiers() & Qt.KeyboardModifier.ShiftModifier) and not dx:
            dx, dy = dy, 0
        if self.scroll_by(dx=dx, dy=dy):
            event.accept()
        else:
            event.ignore()

    def stop_scrolling(self) -> None:
        self._horizontal_motion.stop()
        self._vertical_motion.stop()

    def ensureVisible(self, x: int, y: int, xmargin: int = 50, ymargin: int = 50) -> None:
        self.stop_scrolling()
        super().ensureVisible(x, y, xmargin, ymargin)

    def ensureWidgetVisible(self, childWidget: QWidget, xmargin: int = 50, ymargin: int = 50) -> None:
        self.stop_scrolling()
        super().ensureWidgetVisible(childWidget, xmargin, ymargin)

    def hideEvent(self, event: QHideEvent) -> None:
        self.stop_scrolling()
        super().hideEvent(event)
