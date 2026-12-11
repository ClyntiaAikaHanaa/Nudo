"""The chat answer bubble and its copy control."""

from __future__ import annotations

import pytest
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication

from app.ui.main_window import ChatBubble, ChatCopyButton


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


def test_the_ai_bubble_copies_the_raw_answer_through_its_glyph_button(qapp):
    bubble = ChatBubble("AI", "jadwal **hari ini**")
    try:
        buttons = bubble.findChildren(ChatCopyButton)
        assert len(buttons) == 1
        button = buttons[0]
        assert button.text() == "Salin"
        assert not button.icon().isNull(), "assets/copy.png should tint into the button"

        button.click()

        assert QApplication.clipboard().text() == "jadwal **hari ini**"
    finally:
        sip.delete(bubble)


def test_your_own_bubble_carries_nothing_to_copy(qapp):
    bubble = ChatBubble("Anda", "jadwal hari ini")
    try:
        assert bubble.findChildren(ChatCopyButton) == []
    finally:
        sip.delete(bubble)
