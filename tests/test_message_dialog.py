"""The confirmation cards must answer in the app's own theme and language."""

from __future__ import annotations

from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication, QDialog, QPushButton

from app.ui import message_dialog, theme


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


def app_sources():
    root = Path(theme.__file__).parent.parent
    return sorted(root.rglob("*.py"))


def test_no_corner_of_the_app_still_asks_in_a_native_box():
    """A native box ignores the palette, the type ladder and Indonesian button labels."""
    offenders = [str(path) for path in app_sources() if "QMessageBox" in path.read_text(encoding="utf-8")]
    assert offenders == []


def test_a_destructive_card_cannot_be_fired_by_accidental_enter(qapp):
    dialog = message_dialog.MessageDialog(
        None,
        "Konfirmasi Hapus",
        "Hapus acara 'Basis Data' dari jadwal?",
        "danger",
        [("Batal", "secondary", QDialog.DialogCode.Rejected.value), ("Ya, hapus", "danger", QDialog.DialogCode.Accepted.value)],
        QDialog.DialogCode.Rejected.value,
    )
    default = [button for button in dialog.findChildren(QPushButton) if button.isDefault()]
    assert [button.objectName() for button in default] == ["secondary"]


def test_escape_and_the_cross_answer_the_same_as_batal(qapp):
    dialog = message_dialog.MessageDialog(
        None,
        "Hapus Lokasi",
        "Apakah Anda yakin ingin menghapus lokasi 'Kantin'?",
        "question",
        [("Batal", "secondary", QDialog.DialogCode.Rejected.value), ("Ya, hapus", "primary", QDialog.DialogCode.Accepted.value)],
        QDialog.DialogCode.Accepted.value,
    )
    dialog.reject()
    assert dialog.result() == QDialog.DialogCode.Rejected


def test_confirm_only_reports_yes_for_the_affirmative_button(qapp, monkeypatch):
    monkeypatch.setattr(message_dialog.MessageDialog, "exec", lambda self: QDialog.DialogCode.Rejected)
    assert message_dialog.confirm(None, "Pulihkan Jadwal", "Timpa jadwal saat ini?", destructive=True) is False

    monkeypatch.setattr(message_dialog.MessageDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    assert message_dialog.confirm(None, "Pulihkan Jadwal", "Timpa jadwal saat ini?", destructive=True) is True


def test_a_one_button_card_still_knows_how_to_close(qapp):
    dialog = message_dialog.MessageDialog(
        None, "Pratinjau", "Tidak ada jadwal yang terbaca.", "info",
        [("Tutup", "primary", QDialog.DialogCode.Accepted.value)],
        QDialog.DialogCode.Accepted.value,
    )
    dialog.reject()
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_the_card_is_painted_from_the_active_theme_and_replays_on_a_switch(qapp):
    theme.set_active(theme.DEFAULT_PALETTE, theme.MODE_DARK)
    dialog = message_dialog.MessageDialog(
        None, "Lokasi Berhasil Disimpan", "Lokasi siap digunakan.", "info",
        [("Tutup", "primary", QDialog.DialogCode.Accepted.value)],
        QDialog.DialogCode.Accepted.value,
    )
    try:
        dark_sheet = dialog.styleSheet()
        assert "${" not in dark_sheet

        theme.set_active("neon-listrik", "light")
        theme.repolish(dialog)
        light_sheet = dialog.styleSheet()
        assert "${" not in light_sheet
        assert light_sheet != dark_sheet
        assert theme.tokens_for("neon-listrik", "light").bg.strip("#").lower() in light_sheet.lower()
    finally:
        theme.set_active(theme.DEFAULT_PALETTE, theme.MODE_DARK)
