from __future__ import annotations

import sys

from PyQt6.QtCore import QEasingCurve, QEvent, QPoint, QPointF, QRect, QTimer, Qt, QVariantAnimation
from PyQt6.QtGui import QPainter, QPalette, QPixmap
from PyQt6.QtWidgets import QApplication, QStackedWidget, QWidget


def _reduced_motion() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    enabled = ctypes.c_int()
    result = ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    return bool(result and not enabled.value)


class _RevealLayer(QWidget):
    DISTANCE = 100

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.pixmap = QPixmap()
        self.background = QPixmap()
        self.progress = 0.0
        self.hide()

    def set_progress(self, progress: float) -> None:
        self.progress = progress
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        if not self.background.isNull():
            painter.drawPixmap(self.rect(), self.background)
        else:
            painter.fillRect(self.rect(), self.palette().color(QPalette.ColorRole.Window))
        painter.setOpacity(self.progress)
        painter.drawPixmap(QPointF(0, self.DISTANCE * (1 - self.progress)), self.pixmap)
        painter.end()


class PageRevealStack(QStackedWidget):
    DURATION_MS = 800

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layer = _RevealLayer(self)
        self._pending_reveal = False
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(self.DURATION_MS)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setEasingCurve(QEasingCurve.Type.OutQuart)
        self._animation.valueChanged.connect(self._layer.set_progress)
        self._animation.finished.connect(self.finish_reveal)
        self._capture_timer = QTimer(self)
        self._capture_timer.setSingleShot(True)
        self._capture_timer.timeout.connect(self._start_reveal)
        self.currentChanged.connect(self.reveal_current)

    def reveal_current(self) -> None:
        self.finish_reveal()
        if self.currentWidget() is None or _reduced_motion():
            return
        self._pending_reveal = True
        if self.isVisible():
            self._queue_reveal()

    def _queue_reveal(self) -> None:
        self._pending_reveal = False
        self._layer.setGeometry(self.contentsRect())
        self._layer.set_progress(0.0)
        self._layer.show()
        self._layer.raise_()
        QApplication.instance().installEventFilter(self)
        self._capture_timer.start(0)

    def _start_reveal(self) -> None:
        page = self.currentWidget()
        if not self.isVisible() or page is None:
            self.finish_reveal()
            return
        self._layer.setGeometry(page.geometry())
        background = getattr(self.window(), "bg_ascii", None)
        if background is not None:
            self._layer.background = self._capture_background(background)
            self._layer.pixmap = self._capture_page(page)
        else:
            self._layer.background = QPixmap()
            # A snapshot preserves nested card shadows without adding a parent graphics effect.
            self._layer.pixmap = page.grab()
        self._animation.start()

    def _capture_background(self, background) -> QPixmap:
        offset = self._layer.mapTo(background, QPoint(0, 0))
        dpr = background.devicePixelRatioF()
        rect = QRect(
            round(offset.x() * dpr),
            round(offset.y() * dpr),
            round(self._layer.width() * dpr),
            round(self._layer.height() * dpr),
        )
        return background.grab().copy(rect)

    def _capture_page(self, page: QWidget) -> QPixmap:
        dpr = page.devicePixelRatioF()
        snapshot = QPixmap(page.size() * dpr)
        snapshot.setDevicePixelRatio(dpr)
        snapshot.fill(Qt.GlobalColor.transparent)
        painter = QPainter(snapshot)
        page.render(painter, QPoint(0, 0), flags=QWidget.RenderFlag.DrawChildren)
        painter.end()
        return snapshot

    def finish_reveal(self) -> None:
        self._pending_reveal = False
        self._capture_timer.stop()
        self._animation.stop()
        self._layer.hide()
        self._layer.pixmap = QPixmap()
        self._layer.background = QPixmap()
        QApplication.instance().removeEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        if isinstance(obj, QWidget) and obj.window() is self.window():
            page = self.currentWidget()
            on_page = obj is self or (page is not None and (obj is page or page.isAncestorOf(obj)))
            if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
                self.finish_reveal()
                # Qt hit-tests before event filters; a moving snapshot cannot safely activate that target.
                if on_page:
                    return True
            elif event.type() in (QEvent.Type.MouseMove, QEvent.Type.HoverMove) and on_page:
                self.finish_reveal()
            elif event.type() in (
                QEvent.Type.Wheel,
                QEvent.Type.KeyPress,
                QEvent.Type.ShortcutOverride,
                QEvent.Type.ContextMenu,
                QEvent.Type.DragEnter,
            ):
                self.finish_reveal()
        return super().eventFilter(obj, event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._pending_reveal:
            self._queue_reveal()

    def hideEvent(self, event) -> None:
        self.finish_reveal()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        if not self._layer.isHidden():
            self.finish_reveal()
        super().resizeEvent(event)

    def changeEvent(self, event) -> None:
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange) and not self._layer.isHidden():
            self.finish_reveal()
        super().changeEvent(event)
