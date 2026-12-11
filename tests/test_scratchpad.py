"""Catatan Kilat: the SQLite drawer, the editor, and the bridge into the task dialog.

Nothing here writes outside ``tmp_path``.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QEnterEvent, QFont, QFontMetricsF, QTextCharFormat, QTextCursor, QTextListFormat
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFrame, QLabel, QPushButton

from app.config import LOCAL_LLM_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY
from app.repositories.scratchpad_repository import ScratchpadRepository
from app.ui import message_dialog
from app.ui import scratchpad_page
from app.ui.card_pop_anim import _PopProxyWidget
from app.ui.main_window import build_application
from app.ui.scratchpad_page import NoteCard, ScratchpadPanel, plain_text, relative_stamp
from app.ui.swipe_toast import SwipeToast

LLM_ENV_KEYS = (LOCAL_LLM_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY)


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_env():
    saved = {key: os.environ.get(key) for key in LLM_ENV_KEYS}
    for key in LLM_ENV_KEYS:
        os.environ.pop(key, None)
    yield
    for key, value in saved.items():
        if key in os.environ:
            os.environ.pop(key, None)
        elif value is not None:
            os.environ[key] = value


@pytest.fixture()
def repo(tmp_path):
    return ScratchpadRepository(tmp_path / "scratch.sqlite3")


@pytest.fixture()
def panel(qapp, repo):
    widget = ScratchpadPanel(repository=repo)
    widget.resize(900, 600)
    widget.show()
    qapp.processEvents()
    yield widget
    widget.close()
    qapp.processEvents()
    sip.delete(widget)


def cards(panel: ScratchpadPanel) -> list[NoteCard]:
    # A freshly saved note pops in through a proxy widget; let the spring
    # finish so the drawer is read the way the user finally sees it.
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        widgets = [
            panel.drawer_layout.itemAt(row).widget()
            for row in range(panel.drawer_layout.count())
        ]
        if not any(isinstance(widget, _PopProxyWidget) for widget in widgets):
            break
        QApplication.processEvents()
        time.sleep(0.02)
    return [
        panel.drawer_layout.itemAt(row).widget()
        for row in range(panel.drawer_layout.count())
        if isinstance(panel.drawer_layout.itemAt(row).widget(), NoteCard)
    ]


def caret_at(panel: ScratchpadPanel, position: int) -> None:
    cursor = QTextCursor(panel.body_input.document())
    cursor.setPosition(position)
    panel.body_input.setTextCursor(cursor)


def click_card(panel: ScratchpadPanel, index: int) -> None:
    """Press the middle of a drawer card, the way the pointer opens one."""
    QTest.mouseClick(cards(panel)[index], Qt.MouseButton.LeftButton)


def line_font(panel: ScratchpadPanel, position: int) -> QFont:
    cursor = QTextCursor(panel.body_input.document().findBlock(position))
    cursor.select(QTextCursor.SelectionType.LineUnderCursor)
    return cursor.charFormat().font()


# --- the drawer -----------------------------------------------------------------


def test_notes_survive_a_reopen(tmp_path):
    first = ScratchpadRepository(tmp_path / "scratch.sqlite3")
    first.add("Ide proyek", "Bikin bot telegram pakai Ollama.")

    second = ScratchpadRepository(tmp_path / "scratch.sqlite3")
    notes = second.list_recent()

    assert [(note.judul, note.konten) for note in notes] == [
        ("Ide proyek", "Bikin bot telegram pakai Ollama.")
    ]


def test_the_newest_note_is_listed_first(repo):
    old = datetime(2026, 11, 2, 8, 15)
    new = datetime(2026, 11, 8, 14, 20)
    repo.add("Pertanyaan dosen", "Mengapa galat pemotongan terjadi?", created_at=old)
    repo.add("Link autogen", "https://github.com/microsoft/autogen", created_at=new)

    assert [note.judul for note in repo.list_recent()] == ["Link autogen", "Pertanyaan dosen"]


def test_delete_removes_the_row(repo):
    note = repo.add("Sekali pakai", "Coret setelah selesai.")

    assert repo.delete(note.id) is True
    assert repo.delete(note.id) is False
    assert repo.list_recent() == []


def test_update_rewrites_a_row_and_keeps_its_stamp(repo):
    created = datetime(2026, 11, 2, 8, 15)
    note = repo.add("Pertanyaan dosen", "Mengapa galat pemotongan terjadi?", created_at=created)

    assert repo.update(note.id, judul=" Pertanyaan dosen ", konten="Sudah terjawab.") is True
    assert repo.update(9999, judul="X", konten="Y") is False

    stored = repo.list_recent()
    assert [(row.judul, row.konten, row.created_at) for row in stored] == [
        ("Pertanyaan dosen", "Sudah terjawab.", created)
    ]


def test_the_stamp_ladder_matches_the_mockup():
    now = datetime(2026, 11, 8, 14, 20)
    assert relative_stamp(now - timedelta(seconds=20), now) == "Baru saja"
    assert relative_stamp(now - timedelta(minutes=5), now) == "Hari ini, 14:15"
    assert relative_stamp(now - timedelta(days=1, hours=2), now) == "Kemarin, 12:20"
    assert relative_stamp(datetime(2026, 11, 2, 8, 15), now) == "2 Nov, 08:15"


# --- the page -------------------------------------------------------------------


def test_saving_a_note_puts_it_at_the_top_of_the_drawer(panel):
    panel.title_input.setText("Ide Proyek AI")
    panel.body_input.setPlainText("Bikin bot telegram pakai Ollama API.")

    panel.save_note()

    assert panel.drawer_title.text() == "TERSIMPAN (1)"
    shown = cards(panel)[0]
    assert shown.note.judul == "Ide Proyek AI"
    assert shown.preview.text() == "Bikin bot telegram pakai Ollama API."
    # The editor is a scratchpad: saving empties it for the next thought.
    assert panel.title_input.text() == ""
    assert panel.body_input.toPlainText() == ""


def test_an_empty_editor_saves_nothing(panel):
    panel.save_note()

    assert panel.drawer_title.text() == "TERSIMPAN (0)"
    assert cards(panel) == []


def test_a_note_without_a_title_reads_tanpa_judul(panel):
    panel.body_input.setPlainText("https://github.com/microsoft/autogen")

    panel.save_note()

    title = cards(panel)[0].findChild(QLabel, "scratchNoteTitle")
    assert title.text() == "Tanpa judul"
    assert title.property("empty") is True


def test_the_guide_cluster_is_gone_and_the_toolbar_took_its_place(panel):
    assert panel.findChild(QLabel, "scratchGuide") is None
    assert panel.findChild(QLabel, "scratchWords") is None
    bar = panel.findChild(QFrame, "scratchFormatBar")
    assert bar is not None
    assert set(panel.format_buttons) == {"bold", "italic", "underline", "heading", "bullet", "numbered"}
    assert all(button.isCheckable() for button in panel.format_buttons.values())


def test_bold_formats_the_selection_and_the_drawer_strips_the_html(panel):
    panel.body_input.setPlainText("teks penting")
    panel.body_input.selectAll()

    panel.format_buttons["bold"].click()

    assert panel.body_input.currentCharFormat().fontWeight() >= QFont.Weight.Bold
    assert panel.format_buttons["bold"].isChecked()

    panel.save_note()

    stored = panel.repository.list_recent()[0]
    assert stored.konten.lstrip().startswith("<")
    assert cards(panel)[0].preview.text() == "teks penting"
    carried: list[str] = []
    panel.promote_requested.connect(carried.append)
    cards(panel)[0].findChild(QPushButton, "scratchPromote").click()
    assert carried == ["teks penting"]


def test_the_list_buttons_toggle_their_list_style(panel):
    panel.body_input.setPlainText("satu baris")

    panel.format_buttons["bullet"].click()
    assert panel.body_input.textCursor().currentList().format().style() == QTextListFormat.Style.ListDisc
    assert panel.format_buttons["bullet"].isChecked()

    panel.format_buttons["numbered"].click()
    assert panel.body_input.textCursor().currentList().format().style() == QTextListFormat.Style.ListDecimal
    assert panel.format_buttons["numbered"].isChecked()
    assert not panel.format_buttons["bullet"].isChecked()

    panel.format_buttons["numbered"].click()
    assert panel.body_input.textCursor().currentList() is None
    assert not panel.format_buttons["numbered"].isChecked()


def list_styles(panel: ScratchpadPanel) -> list:
    document = panel.body_input.document()
    styles: list = []
    block = document.firstBlock()
    while block.isValid():
        listed = block.textList()
        styles.append(None if listed is None else listed.format().style())
        block = block.next()
    return styles


def test_turning_a_list_off_clears_every_selected_line(panel):
    panel.body_input.setPlainText("satu\ndua\ntiga")
    panel.body_input.selectAll()
    panel.format_buttons["bullet"].click()
    assert list_styles(panel) == [QTextListFormat.Style.ListDisc] * 3

    panel.body_input.selectAll()
    panel.format_buttons["bullet"].click()

    # One QTextList.remove() only frees the caret's block; the rest must not keep bullets.
    assert list_styles(panel) == [None, None, None]
    assert not panel.format_buttons["bullet"].isChecked()


def test_switching_a_multi_line_list_to_numbered_replaces_the_style(panel):
    panel.body_input.setPlainText("satu\ndua\ntiga")
    panel.body_input.selectAll()
    panel.format_buttons["bullet"].click()

    panel.body_input.selectAll()
    panel.format_buttons["numbered"].click()
    assert list_styles(panel) == [QTextListFormat.Style.ListDecimal] * 3

    panel.body_input.selectAll()
    panel.format_buttons["numbered"].click()
    assert list_styles(panel) == [None, None, None]


def test_saving_resets_the_toolbar_and_the_next_note(panel):
    panel.body_input.setPlainText("penting")
    panel.body_input.selectAll()
    panel.format_buttons["bold"].click()

    panel.save_note()

    assert [kind for kind, button in panel.format_buttons.items() if button.isChecked()] == []
    assert panel.body_input.currentCharFormat().fontWeight() < QFont.Weight.Bold
    panel.body_input.setFocus()
    panel.body_input.insertPlainText("catatan berikutnya")
    assert "font-weight:700" not in panel.body_input.toHtml()


def test_bersihkan_resets_the_toolbar(panel):
    panel.body_input.setPlainText("miring dan berbulet")
    panel.body_input.selectAll()
    panel.format_buttons["italic"].click()
    panel.format_buttons["bullet"].click()

    panel.clear_editor()

    assert [kind for kind, button in panel.format_buttons.items() if button.isChecked()] == []


def test_the_heading_button_grows_the_line_it_sits_on(panel):
    """H₂ means Heading 2 here, so the line has to end up bigger than prose."""
    panel.body_input.setPlainText("paragraf biasa\nbaris judul")
    caret_at(panel, 15)

    panel.format_buttons["heading"].click()

    heading = panel.body_input.document().findBlock(15)
    assert heading.blockFormat().headingLevel() == 2
    prose = QFontMetricsF(panel.body_input.document().defaultFont()).height()
    assert QFontMetricsF(line_font(panel, 15)).height() > prose
    assert panel.format_buttons["heading"].isChecked()
    # The paragraph the caret left behind stays at the editor's own size.
    assert panel.body_input.document().firstBlock().blockFormat().headingLevel() == 0
    assert QFontMetricsF(line_font(panel, 0)).height() == prose


def test_turning_the_heading_off_returns_the_line_to_the_editor_font(panel):
    panel.body_input.setPlainText("baris judul")
    caret_at(panel, 0)
    panel.format_buttons["heading"].click()

    panel.format_buttons["heading"].click()

    block = panel.body_input.document().firstBlock()
    assert block.blockFormat().headingLevel() == 0
    prose = QFontMetricsF(panel.body_input.document().defaultFont()).height()
    assert QFontMetricsF(line_font(panel, 0)).height() == prose
    assert not panel.format_buttons["heading"].isChecked()


def test_the_heading_button_follows_the_caret_across_lines(panel):
    panel.body_input.setPlainText("paragraf biasa\nbaris judul")
    caret_at(panel, 15)
    panel.format_buttons["heading"].click()

    caret_at(panel, 3)
    assert not panel.format_buttons["heading"].isChecked()
    caret_at(panel, 20)
    assert panel.format_buttons["heading"].isChecked()


def test_the_heading_survives_the_saved_note(panel):
    panel.body_input.setPlainText("bab satu")
    panel.body_input.selectAll()
    panel.format_buttons["heading"].click()

    panel.save_note()

    stored = panel.repository.list_recent()[0]
    assert "<h2" in stored.konten
    assert cards(panel)[0].preview.text() == "bab satu"


def test_the_actions_wait_for_the_pointer(panel, qapp):
    panel.body_input.setPlainText("Catatan yang sensitif terhadap klik.")
    panel.save_note()
    qapp.processEvents()
    card = cards(panel)[0]

    assert card.actions.isHidden()
    assert card.property("hovered") is False

    card.enterEvent(QEnterEvent(QPointF(4, 4), QPointF(4, 4), QPointF(4, 4)))
    assert card.actions.isVisible()
    assert card.property("hovered") is True

    card.leaveEvent(QEvent(QEvent.Type.Leave))
    assert card.actions.isHidden()


def test_hapus_drops_the_card_and_the_row(panel):
    panel.body_input.setPlainText("Coret aku.")
    panel.save_note()
    card = cards(panel)[0]
    delete = card.findChild(QPushButton, "scratchDelete")

    delete.click()

    assert cards(panel) == []
    # Soft delete: the row only leaves storage when the toast closes without undo.
    assert len(panel.repository.list_recent()) == 1
    toast = panel.findChild(SwipeToast)
    assert toast is not None
    toast.dismiss("close", instant=True)
    assert panel.repository.list_recent() == []


def test_urungkan_restores_the_note_at_its_old_index(panel):
    for judul in ("pertama", "kedua", "ketiga"):
        panel.title_input.setText(judul)
        panel.body_input.setPlainText(judul)
        panel.save_note()
    before = [note.judul for note in panel.repository.list_recent()]

    cards(panel)[1].findChild(QPushButton, "scratchDelete").click()
    assert [card.note.judul for card in cards(panel)] == ["ketiga", "pertama"]

    toast = panel.findChild(SwipeToast)
    undo = next(button for button in toast.findChildren(QPushButton) if button.text() == "Urungkan")
    undo.click()

    assert [note.judul for note in panel.repository.list_recent()] == before
    assert [card.note.judul for card in cards(panel)] == before
    # The empty editor gets the restored note back.
    assert panel.loaded_note is not None
    assert panel.loaded_note.judul == "kedua"


def test_a_second_delete_commits_the_first_note(panel):
    panel.title_input.setText("satu")
    panel.body_input.setPlainText("satu")
    panel.save_note()
    panel.title_input.setText("dua")
    panel.body_input.setPlainText("dua")
    panel.save_note()

    cards(panel)[1].findChild(QPushButton, "scratchDelete").click()
    first_toast = panel.findChild(SwipeToast)
    cards(panel)[0].findChild(QPushButton, "scratchDelete").click()

    assert [note.judul for note in panel.repository.list_recent()] == ["dua"]
    assert first_toast._phase == "gone"
    toast = panel._active_toast
    assert toast is not first_toast
    toast.dismiss("timeout", instant=True)
    assert panel.repository.list_recent() == []


def test_saving_a_new_note_pops_the_card_in_at_the_top(panel):
    panel.title_input.setText("lama")
    panel.body_input.setPlainText("lama")
    panel.save_note()
    cards(panel)
    panel.drawer_scroll.verticalScrollBar().setValue(50)

    panel.title_input.setText("baru")
    panel.body_input.setPlainText("baru")
    panel.save_note()

    assert isinstance(panel.drawer_layout.itemAt(0).widget(), _PopProxyWidget)
    assert panel.drawer_scroll.verticalScrollBar().value() == 0
    assert [card.note.judul for card in cards(panel)] == ["baru", "lama"]


def test_updating_an_opened_note_does_not_pop_again(panel, qapp):
    panel.title_input.setText("Revisi makalah")
    panel.body_input.setPlainText("Isi awal.")
    panel.save_note()
    cards(panel)
    click_card(panel, 0)
    panel.body_input.setPlainText("Isi sudah dibaca ulang.")

    panel.save_note()

    assert isinstance(panel.drawer_layout.itemAt(0).widget(), NoteCard)


def test_jadikan_tugas_carries_the_konten(panel):
    panel.body_input.setPlainText("Pelajari autogen buat tugas minggu depan.")
    panel.save_note()
    card = cards(panel)[0]
    carried: list[str] = []
    panel.promote_requested.connect(carried.append)

    card.findChild(QPushButton, "scratchPromote").click()

    assert carried == ["Pelajari autogen buat tugas minggu depan."]
    # The note stays: the bridge copies, it does not consume.
    assert len(cards(panel)) == 1


# --- opening a saved note back into the editor -----------------------------------


def test_clicking_a_card_loads_it_back_into_the_editor(panel, qapp):
    panel.title_input.setText("Revisi makalah")
    panel.body_input.setPlainText("Ubah paragraf dua, tambah daftar pustaka.")
    panel.save_note()
    qapp.processEvents()

    click_card(panel, 0)

    assert panel.title_input.text() == "Revisi makalah"
    assert panel.body_input.toPlainText() == "Ubah paragraf dua, tambah daftar pustaka."
    assert panel.loaded_note is not None


def test_clicking_a_card_loads_the_rich_formatting_back(panel, qapp):
    panel.title_input.setText("Bab tiga")
    panel.body_input.setPlainText("judul bab")
    panel.body_input.selectAll()
    panel.format_buttons["heading"].click()
    panel.save_note()
    qapp.processEvents()

    click_card(panel, 0)

    assert panel.body_input.toPlainText() == "judul bab"
    assert "<h2" in panel.body_input.toHtml()
    assert panel.format_buttons["heading"].isChecked()


def test_clicking_a_card_keeps_a_draft_that_was_never_saved(panel, qapp):
    panel.title_input.setText("Catatan lama")
    panel.body_input.setPlainText("Isi lama.")
    panel.save_note()
    qapp.processEvents()

    panel.title_input.setText("Gagasan baru")
    panel.body_input.setPlainText("Isi yang belum pernah disimpan.")
    click_card(panel, 0)

    stored = panel.repository.list_recent()
    assert [note.judul for note in stored] == ["Gagasan baru", "Catatan lama"]
    assert panel.title_input.text() == "Catatan lama"
    assert panel.body_input.toPlainText() == "Isi lama."


def test_clicking_a_clean_editor_adds_no_row(panel, qapp):
    panel.body_input.setPlainText("Satu catatan.")
    panel.save_note()
    qapp.processEvents()

    click_card(panel, 0)
    click_card(panel, 0)

    assert len(panel.repository.list_recent()) == 1


def test_saving_an_opened_note_under_the_same_title_updates_the_row(panel, qapp):
    panel.title_input.setText("Revisi makalah")
    panel.body_input.setPlainText("Isi awal.")
    panel.save_note()
    qapp.processEvents()
    before = panel.repository.list_recent()[0]

    click_card(panel, 0)
    panel.body_input.setPlainText("Isi sudah dibaca ulang.")
    panel.save_note()

    stored = panel.repository.list_recent()
    assert len(stored) == 1
    assert stored[0].id == before.id
    assert plain_text(stored[0].konten) == "Isi sudah dibaca ulang."


def test_a_retyped_title_asks_before_touching_the_opened_note(panel, qapp, monkeypatch):
    panel.title_input.setText("Revisi makalah")
    panel.body_input.setPlainText("Isi awal.")
    panel.save_note()
    qapp.processEvents()
    note_id = panel.repository.list_recent()[0].id
    click_card(panel, 0)
    panel.title_input.setText("Revisi makalah bab dua")

    asked: list[int] = []
    monkeypatch.setattr(panel, "ask_save_choice", lambda note: asked.append(note.id) or "new")
    panel.save_note()

    assert asked == [note_id]
    stored = panel.repository.list_recent()
    assert [note.judul for note in stored] == ["Revisi makalah bab dua", "Revisi makalah"]
    assert plain_text(stored[1].konten) == "Isi awal."
    assert stored[1].id == note_id


def test_answering_timpa_rewrites_the_opened_row(panel, qapp, monkeypatch):
    panel.title_input.setText("Revisi makalah")
    panel.body_input.setPlainText("Isi awal.")
    panel.save_note()
    qapp.processEvents()
    note_id = panel.repository.list_recent()[0].id
    click_card(panel, 0)
    panel.title_input.setText("Revisi makalah bab dua")
    monkeypatch.setattr(panel, "ask_save_choice", lambda note: "update")

    panel.save_note()

    stored = panel.repository.list_recent()
    assert [note.judul for note in stored] == ["Revisi makalah bab dua"]
    assert stored[0].id == note_id


def test_answering_batal_leaves_the_editor_and_the_drawer_alone(panel, qapp, monkeypatch):
    panel.title_input.setText("Revisi makalah")
    panel.body_input.setPlainText("Isi awal.")
    panel.save_note()
    qapp.processEvents()
    click_card(panel, 0)
    panel.title_input.setText("Revisi makalah bab dua")
    monkeypatch.setattr(panel, "ask_save_choice", lambda note: "cancel")

    panel.save_note()

    assert panel.title_input.text() == "Revisi makalah bab dua"
    assert panel.loaded_note is not None
    assert [note.judul for note in panel.repository.list_recent()] == ["Revisi makalah"]


def test_the_save_choice_card_answers_in_three_ways(panel, monkeypatch):
    seen: dict = {}

    def fake_exec(dialog):
        buttons = dialog.findChildren(QPushButton)
        seen["labels"] = [button.text() for button in buttons]
        seen["default"] = [button.text() for button in buttons if button.isDefault()]
        seen["dialog"] = dialog
        return scratchpad_page._SAVE_CANCEL

    monkeypatch.setattr(message_dialog.MessageDialog, "exec", fake_exec)
    note = panel.repository.add("Revisi makalah", "Isi awal.")

    assert panel.ask_save_choice(note) == "cancel"
    assert seen["labels"] == ["Batal", "Simpan sebagai baru", "Timpa catatan ini"]
    # Enter may not throw the stored text away; a duplicate is the recoverable slip.
    assert seen["default"] == ["Simpan sebagai baru"]
    # Esc and the title-bar cross back out the same way Batal does.
    seen["dialog"].reject()
    assert seen["dialog"].result() == scratchpad_page._SAVE_CANCEL

    monkeypatch.setattr(
        message_dialog.MessageDialog, "exec", lambda dialog: scratchpad_page._SAVE_OVERWRITE
    )
    assert panel.ask_save_choice(note) == "update"


def test_hapus_on_the_opened_note_sends_the_next_save_to_a_new_row(panel, qapp):
    panel.body_input.setPlainText("Coret aku.")
    panel.save_note()
    qapp.processEvents()
    click_card(panel, 0)
    panel.body_input.setPlainText("Tapi aku masih mau dibaca.")

    cards(panel)[0].findChild(QPushButton, "scratchDelete").click()
    panel.save_note()

    assert panel.loaded_note is None
    panel._active_toast.dismiss("close", instant=True)
    stored = panel.repository.list_recent()
    assert [plain_text(note.konten) for note in stored] == ["Tapi aku masih mau dibaca."]


def test_the_bridge_prefills_the_task_dialog(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("app.ui.main_window.update_env_value", lambda *args, **kwargs: None)
    _, window = build_application(tmp_path / "scratch_bridge.sqlite3")
    opened: list[str] = []
    monkeypatch.setattr(
        window, "_open_task_dialog", lambda initial_description="": opened.append(initial_description)
    )
    try:
        window._select_page(3)
        qapp.processEvents()
        window.scratchpad_panel.body_input.setPlainText("Tanyakan galat deret Taylor hari Kamis.")
        window.scratchpad_panel.save_note()
        card = cards(window.scratchpad_panel)[0]

        card.findChild(QPushButton, "scratchPromote").click()

        assert opened == ["Tanyakan galat deret Taylor hari Kamis."]
    finally:
        window.close()
        qapp.processEvents()
        sip.delete(window)


def test_catatan_kilat_sits_between_tugas_and_alat_pdf(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr("app.ui.main_window.update_env_value", lambda *args, **kwargs: None)
    _, window = build_application(tmp_path / "scratch_nav.sqlite3")
    try:
        assert [button.text() for button in window.nav_buttons] == [
            "Hari ini",
            "Jadwal mingguan",
            "Tugas",
            "Catatan Kilat",
            "Alat PDF",
        ]
        # Settings moved out of the rail into the status chip's right corner.
        assert window.settings_button.parent() is window.sidebar_status
        assert window.settings_button.text() == ""
        window.settings_button.click()
        qapp.processEvents()
        assert window.pages.currentIndex() == 5
        assert window.settings_button.isChecked()
        window._select_page(3)
        qapp.processEvents()
        assert isinstance(window.pages.currentWidget().findChildren(ScratchpadPanel)[0], ScratchpadPanel)
    finally:
        window.close()
        qapp.processEvents()
        sip.delete(window)
