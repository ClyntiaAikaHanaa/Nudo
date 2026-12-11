try:
    from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QVariantAnimation
    from PySide6.QtGui import QPainter, QPixmap
    from PySide6.QtWidgets import QVBoxLayout, QWidget
except ImportError:
    from PyQt6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QVariantAnimation
    from PyQt6.QtGui import QPainter, QPixmap
    from PyQt6.QtWidgets import QVBoxLayout, QWidget


class _PopProxyWidget(QWidget):
    """Widget sementara yang merender animasi spring scale + fade + ekspansi tinggi."""

    def __init__(self, pixmap: QPixmap, target_w: int, target_h: int, parent: QWidget = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._pixmap = pixmap
        self._target_w = max(1, target_w)
        self._target_h = max(1, target_h)
        self._progress = 0.0
        self.setFixedHeight(0)

    def set_progress(self, value: float) -> None:
        self._progress = float(value)
        # Tinggi slot mengembang mulus (clamped agar tidak melebihi target_h saat overshoot)
        h_factor = max(0.0, min(1.0, self._progress * 1.15))
        self.setFixedHeight(round(self._target_h * h_factor))
        self.update()

    def paintEvent(self, event) -> None:
        if self._pixmap.isNull() or self.height() <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # Opacity fade-in cepat di 65% awal durasi
        opacity = max(0.0, min(1.0, self._progress / 0.65))
        painter.setOpacity(opacity)

        # Skala pop dari 0.90 -> 1.0 (dengan sedikit overshoot alami dari OutBack)
        scale = 0.90 + (0.10 * self._progress)
        draw_w = self._target_w * scale
        draw_h = self._target_h * scale
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        target_rect = QRectF(
            QPointF(cx - draw_w / 2.0, cy - draw_h / 2.0),
            QPointF(cx + draw_w / 2.0, cy + draw_h / 2.0),
        )
        painter.drawPixmap(target_rect, self._pixmap, QRectF(self._pixmap.rect()))


def animate_card_pop_in(
    list_layout: QVBoxLayout,
    card_widget: QWidget,
    insert_index: int = 0,
    duration_ms: int = 280,
) -> None:
    """
    Memasukkan `card_widget` ke dalam `list_layout` pada `insert_index`
    dengan animasi pop-in (scale + fade + dorongan vertikal halus).
    """
    parent_container = list_layout.parentWidget()
    if parent_container is None:
        list_layout.insertWidget(insert_index, card_widget)
        return

    # Hitung lebar aktual kolom kartu agar hasil grab() proporsional
    margins = list_layout.contentsMargins()
    avail_w = parent_container.width() - margins.left() - margins.right()
    if avail_w <= 20:
        avail_w = max(240, card_widget.sizeHint().width())

    card_widget.setFixedWidth(avail_w)
    card_widget.adjustSize()
    target_h = max(48, card_widget.sizeHint().height())
    card_widget.resize(avail_w, target_h)

    # Ambil snapshot tekstur kartu sebelum ditampilkan
    pixmap = card_widget.grab()

    # Reset batas lebar agar card tetap responsif saat window di-resize nanti
    card_widget.setMinimumWidth(0)
    card_widget.setMaximumWidth(16777215)
    card_widget.hide()

    proxy = _PopProxyWidget(pixmap, avail_w, target_h, parent_container)
    list_layout.insertWidget(insert_index, proxy)

    anim = QVariantAnimation(proxy)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setDuration(duration_ms)
    curve = QEasingCurve(QEasingCurve.Type.OutBack)
    curve.setOvershoot(1.25)
    anim.setEasingCurve(curve)
    anim.valueChanged.connect(proxy.set_progress)

    def _finalize() -> None:
        idx = list_layout.indexOf(proxy)
        list_layout.removeWidget(proxy)
        proxy.deleteLater()
        target_idx = idx if idx >= 0 else insert_index
        list_layout.insertWidget(target_idx, card_widget)
        card_widget.show()

    anim.finished.connect(_finalize)
    anim.start()