from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QLabel

from app.ui.main_window import ClampedLabel, MainWindow


def shown(widget, app):
    """Give a widget its real size without putting a window on the desktop.

    A hidden widget never receives the resize event that ClampedLabel measures on,
    so the offscreen attribute plus one event pass is what makes the clamp run.
    """
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    widget.resize(240, 200)
    widget.show()
    app.processEvents()
    return widget


def test_long_recommendation_text_wraps_inside_row():
    app = QApplication.instance() or QApplication([])
    row = MainWindow._today_suggestion_row(
        "45",
        "Tugas dengan judul yang sangat panjang agar menguji pembungkusan teks",
        "Alasan rekomendasi yang sangat panjang harus turun ke baris berikutnya "
        "tanpa melebar keluar dari kartu.",
    )

    labels = {label.objectName(): label for label in row.findChildren(QLabel)}

    assert labels["todaySugTitle"].wordWrap() is True
    assert labels["todayInfo"].wordWrap() is True
    assert row.sizePolicy().horizontalPolicy().name == "Expanding"


def test_a_long_reason_pays_the_rest_of_the_card_with_an_ellipsis():
    app = QApplication.instance() or QApplication([])
    reason = " ".join(f"kata{index}" for index in range(120))

    label = shown(ClampedLabel(reason, max_lines=3), app)

    assert label.text().endswith("…")
    assert len(label.text()) < len(reason)
    assert label.text().removesuffix("…").split(" ")[-1].startswith("kata")
    assert label.toolTip() == reason


def test_a_short_reason_is_shown_whole():
    app = QApplication.instance() or QApplication([])
    reason = "Deadline hari Kamis, sekali duduk langsung beres."

    label = shown(ClampedLabel(reason, max_lines=3), app)

    assert label.text() == reason
