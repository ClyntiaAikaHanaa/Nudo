"""UI tests for the local LLM (Ollama) toggle and its mutual exclusion with Gemini."""

from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QAbstractAnimation, QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from app.ai.ollama_service import FOREIGN_SERVER_MESSAGE, ServerStartupError
from app.ai.recommendations import ActivityRecommendation
from app.config import LOCAL_LLM_KEY, OLLAMA_IDLE_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY
from app.ui.main_window import (
    DEFAULT_SUGGESTION_SLOT_MINUTES,
    INDONESIAN_DAYS,
    LOCAL_MODE_STOPPED_MESSAGE,
    LLMWorker,
    OllamaModelsWorker,
    RecommendationWorker,
    ScheduleEntry,
    build_application,
)

LLM_ENV_KEYS = (LOCAL_LLM_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY, OLLAMA_IDLE_KEY)
JAKARTA = ZoneInfo("Asia/Jakarta")


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_llm_env():
    """Keep the provider keys these windows write into os.environ from leaking out.

    A later Qt test file that builds a window would otherwise start real worker
    threads it never waits for, and those abort the interpreter on exit.
    """
    saved = {key: os.environ.get(key) for key in LLM_ENV_KEYS}
    for key in LLM_ENV_KEYS:
        os.environ.pop(key, None)
    yield
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


class FakeOllamaProvider:
    """Stands in for OllamaProvider so no local server is needed."""

    def __init__(self, base_url: str = "http://127.0.0.1:11434", model: str = "qwen3.5-0.8b") -> None:
        self.base_url = base_url
        self.model = model
        self.configured = True
        self.unloaded: list[str] = []

    def list_models(self) -> list[str]:
        return [self.model, "qwen3.5-0.8b"]

    def generate(self, prompt: str) -> str:
        return "jawaban lokal"

    def unload(self, model: str) -> None:
        self.unloaded.append(model)


class FakeServer:
    """Stands in for OllamaServer so no process is spawned during UI tests."""

    def __init__(self, base_url: str, log_path=None) -> None:
        self.base_url = base_url
        self.log_path = log_path
        self.owned = False
        self.ensure_calls = 0
        self.stop_calls = 0

    def ensure_running(self) -> None:
        self.ensure_calls += 1
        self.owned = True

    def stop(self) -> None:
        self.stop_calls += 1
        self.owned = False


class StructuredRecommendationProvider:
    """Ollama-shaped provider that records the temperature and system rulebook it gets."""

    def __init__(self) -> None:
        self.json_calls = 0
        self.normal_calls = 0
        self.temperatures: list[float] = []
        self.systems: list[str] = []
        self.prompts: list[str] = []

    def generate_json(self, prompt, schema=None, temperature=0.2, system=""):
        self.json_calls += 1
        self.temperatures.append(temperature)
        self.systems.append(system)
        self.prompts.append(prompt)
        return """[
            {"duration_minutes": 20, "title": "Main game", "reason": "Jeda"},
            {"duration_minutes": 20, "title": "Lanjutkan hobi", "reason": "Santai"},
            {"duration_minutes": 15, "title": "Istirahat", "reason": "Pulih"}
        ]"""

    def generate(self, prompt, system=""):
        self.normal_calls += 1
        return "harusnya tidak dipakai"


def open_settings_window(qapp, tmp_path, monkeypatch):
    """Build the window on the AI settings tab; .env writes are recorded, not done."""
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "app.ui.main_window.update_env_value",
        lambda path, key, value: calls.append((key, value)),
    )
    monkeypatch.setattr("app.ui.main_window.OllamaProvider", FakeOllamaProvider)
    monkeypatch.setattr("app.ui.main_window.OllamaServer", FakeServer)
    _, window = build_application(tmp_path / "ui_local_llm.sqlite3")
    window._persisted = calls
    window.show()
    window._select_page(5)  # Pengaturan page
    window.settings_tabs.setCurrentIndex(1)
    qapp.processEvents()
    return window


def discard(window):
    """closeEvent drains the workers; free the C++ object while QApplication is alive."""
    window.close()
    sip.delete(window)


@pytest.fixture()
def llm_window(qapp, tmp_path, monkeypatch, request):
    """Window with the local LLM off, which is the default when .env says nothing."""
    window = open_settings_window(qapp, tmp_path, monkeypatch)
    request.addfinalizer(lambda: discard(window))
    return window


def test_local_llm_toggle_is_off_and_gemini_owns_the_chat_by_default(llm_window):
    assert llm_window.local_llm_enabled is False
    assert llm_window.local_llm_toggle.isChecked() is False
    assert llm_window.gemini_card.property("dimmed") is False
    assert llm_window.ollama_panel.isEnabled() is False
    assert llm_window.gemini_panel.isEnabled() is True
    assert "Belum diaktifkan" in llm_window.ollama_status_badge.text()


def test_clicking_the_pill_switch_takes_over_the_chat_and_greys_gemini(qapp, llm_window):
    QTest.qWait(llm_window.pages.DURATION_MS + 40)
    QTest.mouseClick(llm_window.local_llm_toggle, Qt.MouseButton.LeftButton)
    qapp.processEvents()

    assert llm_window.local_llm_enabled is True
    assert llm_window.local_llm_toggle.isChecked() is True
    assert llm_window.gemini_card.property("dimmed") is True
    assert llm_window.gemini_panel.isEnabled() is False

    QTest.mouseClick(llm_window.local_llm_toggle, Qt.MouseButton.LeftButton)
    qapp.processEvents()

    assert llm_window.local_llm_enabled is False
    assert llm_window.gemini_card.property("dimmed") is False
    assert llm_window.gemini_panel.isEnabled() is True


def test_enabling_local_llm_mutes_gemini_and_persists_choice(qapp, llm_window):
    llm_window._set_local_llm_enabled(True)
    qapp.processEvents()

    assert llm_window.local_llm_enabled is True
    assert llm_window.gemini_panel.isEnabled() is False
    assert "Dinonaktifkan" in llm_window.gemini_status_badge.text()
    assert llm_window.provider_value.text() == "Ollama (lokal)"
    assert llm_window.chat_demo_note.text().startswith("●  Ollama lokal aktif")
    assert (LOCAL_LLM_KEY, "true") in llm_window._persisted
    assert llm_window.ai_provider is llm_window.ollama_provider


def test_turning_local_llm_back_off_restores_gemini(llm_window):
    llm_window._set_local_llm_enabled(True)
    assert llm_window.local_llm_enabled is True

    llm_window._set_local_llm_enabled(False)

    assert llm_window.gemini_panel.isEnabled() is True
    assert llm_window.ollama_panel.isEnabled() is False
    assert (LOCAL_LLM_KEY, "false") in llm_window._persisted


def test_saving_gemini_key_disables_local_llm(llm_window):
    llm_window._set_local_llm_enabled(True)

    llm_window.gemini_key_input.setText("dummy-gemini-key-1234")
    llm_window._save_gemini_key()

    assert llm_window.local_llm_enabled is False
    assert llm_window.provider_value.text() == "Google Gemini"
    assert llm_window.gemini_panel.isEnabled() is True
    assert (LOCAL_LLM_KEY, "false") in llm_window._persisted
    assert llm_window.ai_provider is llm_window.gemini_provider


def test_saved_local_llm_choice_is_restored_on_next_start(qapp, tmp_path, monkeypatch):
    first = open_settings_window(qapp, tmp_path, monkeypatch)
    first._set_local_llm_enabled(True)
    qapp.processEvents()
    discard(first)
    assert (LOCAL_LLM_KEY, "true") in first._persisted

    monkeypatch.setenv(LOCAL_LLM_KEY, "true")
    second = open_settings_window(qapp, tmp_path, monkeypatch)
    try:
        assert second.local_llm_enabled is True
        assert second.local_llm_toggle.isChecked() is True
        assert second.gemini_panel.isEnabled() is False
        assert second.provider_value.text() == "Ollama (lokal)"
    finally:
        discard(second)


def enable_local(window):
    """Activate the provider without launching a worker, so the badge reflects the state."""
    window.local_llm_enabled = True
    window._apply_ai_provider_state()
    return window


def test_model_list_from_server_populates_combo(llm_window):
    enable_local(llm_window)
    llm_window._ollama_models_ready(["qwen3.5-0.8b", "gemma3"], "")

    items = [llm_window.ollama_model_combo.itemText(i) for i in range(llm_window.ollama_model_combo.count())]
    assert items == ["qwen3.5-0.8b", "gemma3"]
    assert "Server lokal aktif · 2 model" in llm_window.ollama_status_badge.text()

    llm_window._on_ollama_model_picked("gemma3")
    assert llm_window.ollama_provider.model == "gemma3"
    assert (OLLAMA_MODEL_KEY, "gemma3") in llm_window._persisted


def test_missing_model_is_flagged_without_losing_the_connection(llm_window):
    enable_local(llm_window)
    llm_window._ollama_models_ready(["gemma3"], "")

    assert "belum ada di server" in llm_window.ollama_status_badge.text()
    assert llm_window.ollama_model_combo.itemText(0) == "qwen3.5-0.8b"


def test_unreachable_server_shows_short_badge_with_detail_tooltip(llm_window):
    enable_local(llm_window)
    llm_window._ollama_models_ready([], "Server Ollama tidak dapat dihubungi di http://x. Jalankan 'ollama serve'.")

    assert "Server tidak terjangkau" in llm_window.ollama_status_badge.text()
    assert "ollama serve" in llm_window.ollama_status_badge.toolTip()


def test_saved_ollama_settings_replace_provider_and_env(llm_window):
    llm_window.ollama_url_input.setText("http://192.168.1.5:11434")
    llm_window._save_ollama_settings()

    assert llm_window.ollama_provider.base_url == "http://192.168.1.5:11434"
    assert llm_window.ollama_url_input.text() == "http://192.168.1.5:11434"
    assert (OLLAMA_URL_KEY, "http://192.168.1.5:11434") in llm_window._persisted


def test_a_rejected_foreign_server_is_explained_instead_of_a_crash(llm_window):
    enable_local(llm_window)
    llm_window._ollama_models_ready([], FOREIGN_SERVER_MESSAGE)

    assert "Server lain sedang jalan" in llm_window.ollama_status_badge.text()
    assert "siklus hidupnya" in llm_window.ollama_status_badge.toolTip()


def test_startup_does_not_wake_the_server_or_load_a_model(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv(LOCAL_LLM_KEY, "true")
    window = open_settings_window(qapp, tmp_path, monkeypatch)
    try:
        assert window.local_llm_enabled is True
        assert window.ollama_server.ensure_calls == 0
        assert window.ollama_models_worker is None
        assert "Menunggu pemakaian pertama" in window.ollama_status_badge.text()
    finally:
        discard(window)


def test_model_refresh_brings_the_server_up_and_starts_the_idle_count(qapp, llm_window):
    enable_local(llm_window)
    llm_window._refresh_ollama_models()

    assert llm_window.ollama_models_worker is not None
    assert llm_window.ollama_models_worker.wait(10_000) is True
    qapp.processEvents()

    assert llm_window.ollama_server.ensure_calls == 1
    assert llm_window._local_idle_timer.isActive() is True
    assert llm_window._local_idle_timer.interval() == llm_window.ollama_idle_minutes * 60_000


def test_the_server_is_started_before_the_model_is_asked(llm_window):
    server = FakeServer("http://127.0.0.1:11434")
    answers = []
    worker = LLMWorker(FakeOllamaProvider(), "apa jadwal hari ini", "Ollama", llm_window, server=server)
    worker.finished_response.connect(lambda text, ok: answers.append((text, ok)))

    worker.run()

    assert server.ensure_calls == 1
    assert answers == [("jawaban lokal", True)]


def test_a_server_that_cannot_start_is_reported_without_losing_the_chat(llm_window):
    class RefusingServer(FakeServer):
        def ensure_running(self) -> None:
            self.ensure_calls += 1
            raise ServerStartupError(FOREIGN_SERVER_MESSAGE, "foreign")

    answers = []
    worker = LLMWorker(FakeOllamaProvider(), "halo", "Ollama", llm_window, server=RefusingServer("http://x"))
    worker.finished_response.connect(lambda text, ok: answers.append((text, ok)))

    worker.run()

    assert answers == [(FOREIGN_SERVER_MESSAGE, False)]


def test_recommendation_worker_retries_once_when_local_model_returns_invalid_json():
    class FlakyProvider:
        def __init__(self):
            self.prompts = []
            self.systems = []

        def generate(self, prompt, system=""):
            self.prompts.append(prompt)
            self.systems.append(system)
            if len(self.prompts) == 1:
                return "bukan JSON"
            return """[
                {"duration_minutes": 20, "title": "Main game", "reason": "Jeda"},
                {"duration_minutes": 20, "title": "Lanjutkan hobi", "reason": "Santai"},
                {"duration_minutes": 15, "title": "Istirahat", "reason": "Pulih"}
            ]"""

    provider = FlakyProvider()
    answers = []
    worker = RecommendationWorker(
        provider,
        "prompt awal",
        set(),
        60,
        "Ollama",
        system="aturan sistem",
    )
    worker.finished_recommendations.connect(
        lambda items, error, name: answers.append((items, error, name))
    )

    worker.run()

    assert len(provider.prompts) == 2
    assert "PERBAIKI RESPONS SEBELUMNYA" in provider.prompts[1]
    assert provider.systems == ["aturan sistem", "aturan sistem"]
    assert len(answers[0][0]) == 3
    assert answers[0][1:] == ("", "Ollama")


def test_recommendation_worker_uses_structured_local_generation_when_available():
    provider = StructuredRecommendationProvider()
    answers = []
    worker = RecommendationWorker(provider, "prompt", set(), 60, "Ollama")
    worker.finished_recommendations.connect(
        lambda items, error, name: answers.append((items, error, name))
    )

    worker.run()

    assert provider.json_calls == 1
    assert provider.normal_calls == 0
    assert provider.temperatures == [0.2]
    assert len(answers[0][0]) == 3


def test_a_rotated_request_asks_the_model_for_a_warmer_sample():
    provider = StructuredRecommendationProvider()
    answers = []
    worker = RecommendationWorker(
        provider, "prompt", set(), 60, "Ollama", temperature=0.9
    )
    worker.finished_recommendations.connect(
        lambda items, error, name: answers.append((items, error, name))
    )

    worker.run()

    assert provider.temperatures == [0.9]
    assert len(answers[0][0]) == 3


def test_saran_lain_click_reasks_with_the_shown_titles_and_locks_the_card(
    qapp, llm_window, monkeypatch
):
    """The button has to send a genuinely different request, not read the cache."""
    requests: list[tuple[str, float, str]] = []

    class StubWorker:
        class _Signal:
            def connect(self, *args, **kwargs):
                pass

        finished_recommendations = _Signal()
        finished = _Signal()

        def __init__(
            self,
            provider,
            prompt,
            task_titles,
            slot_minutes,
            provider_name,
            server=None,
            local_still_wanted=None,
            temperature=0.2,
            system="",
            parent=None,
        ):
            requests.append((prompt, temperature, system))

        def isRunning(self):
            return False

        def start(self):
            pass

    monkeypatch.setattr("app.ui.main_window.RecommendationWorker", StubWorker)
    llm_window._set_local_llm_enabled(True)
    llm_window._select_page(0)
    llm_window._render_suggestions(
        [ActivityRecommendation(20, "Laporan basis data", "Deadline hari Kamis")],
        "Saran AI · Ollama",
    )
    qapp.processEvents()
    QTest.qWait(llm_window.pages.DURATION_MS + 40)

    QTest.mouseClick(llm_window._suggestion_other_button, Qt.MouseButton.LeftButton)
    qapp.processEvents()

    prompt, temperature, system = requests[0]
    assert temperature == 0.9
    assert "jangan dipakai lagi: Laporan basis data" in prompt
    assert "Maksimal 2 item tugas, minimal 1 item non-tugas" in system
    assert llm_window._suggestion_other_button.isEnabled() is False
    assert llm_window._suggestion_skeleton is not None
    assert llm_window._skeleton_timer.isActive() is True

    llm_window._recommendation_thread_finished()

    assert llm_window._suggestion_other_button.isEnabled() is True
    assert llm_window._suggestion_skeleton is None


def test_every_suggestion_finish_path_clears_the_skeleton(qapp, llm_window, monkeypatch):
    """A placeholder left behind reads as a request that never ended."""
    llm_window._select_page(0)
    shown = [
        ActivityRecommendation(20, "Main game", "Jeda"),
        ActivityRecommendation(20, "Lanjutkan hobi", "Santai"),
        ActivityRecommendation(15, "Istirahat", "Pulih"),
    ]
    monkeypatch.setattr(
        llm_window.recommendation_repository,
        "get_latest",
        lambda: (shown, "Ollama", "qwen3.5-0.8b"),
    )

    def finish(items, error):
        llm_window._set_suggestion_busy(True)
        assert llm_window.suggestions_container.count() == 1
        assert llm_window._suggestion_fit_info.isVisible() is False
        llm_window._recommendations_finished(items, error, "Ollama")
        llm_window._recommendation_thread_finished()
        assert llm_window._suggestion_skeleton is None
        assert llm_window._skeleton_timer.isActive() is False
        assert llm_window._suggestion_fit_info.isVisible() is True
        assert llm_window.suggestions_container.count() == 3

    finish(shown, "")
    finish([], "AI_RESPONSE_INVALID: Tidak ada tepat 3 rekomendasi valid")
    monkeypatch.setattr(llm_window.recommendation_repository, "get_latest", lambda: None)
    finish([], "server offline")


def test_the_prompt_offers_the_slot_the_card_actually_shows(qapp, llm_window, monkeypatch):
    """The model plans against the break on screen, not a length fixed at startup."""
    prompts: list[str] = []

    class StubWorker:
        class _Signal:
            def connect(self, *args, **kwargs):
                pass

        finished_recommendations = _Signal()
        finished = _Signal()

        def __init__(self, provider, prompt, task_titles, slot_minutes, provider_name, **kwargs):
            prompts.append(prompt)

        def isRunning(self):
            return False

        def start(self):
            pass

    monkeypatch.setattr("app.ui.main_window.RecommendationWorker", StubWorker)
    llm_window._set_local_llm_enabled(True)
    today = INDONESIAN_DAYS[datetime.now(JAKARTA).weekday()]
    llm_window.schedule = [ScheduleEntry(today, "Kelas panjang", 480, 720, "Gedung B")]
    llm_window._rebuild_today_schedule_rows()

    assert llm_window._suggestion_slot_minutes == DEFAULT_SUGGESTION_SLOT_MINUTES

    llm_window.schedule = [
        ScheduleEntry(today, "Kelas pagi", 480, 540, "Gedung B"),
        ScheduleEntry(today, "Kelas siang", 660, 720, "Gedung C"),
    ]
    llm_window._rebuild_today_schedule_rows()
    qapp.processEvents()
    llm_window._request_ai_recommendations()

    assert llm_window._suggestion_slot_minutes == 120
    assert "120 menit" in prompts[0]


def test_the_pill_knob_slides_across_the_track(llm_window):
    """The switch has to move the knob, not only recolour the track.

    Qt's single global animation timer stops ticking once earlier tests in the
    same run have built and closed other main windows, so the timeline is
    advanced by hand instead of waiting for wall-clock ticks.
    """
    toggle = llm_window.local_llm_toggle
    knob = toggle.thumb
    off = QPoint(toggle.EDGE, (toggle.PILL_HEIGHT - toggle.THUMB_SIZE) // 2)
    on = QPoint(toggle.PILL_WIDTH - toggle.EDGE - toggle.THUMB_SIZE, off.y())
    assert knob.pos() == off

    toggle.setChecked(True)
    assert toggle._slide.state() == QAbstractAnimation.State.Running
    assert toggle._slide.startValue() == off
    assert toggle._slide.endValue() == on
    toggle._slide.setCurrentTime(toggle._slide.duration())
    assert knob.pos() == on

    toggle.setChecked(False)
    assert toggle._slide.endValue() == off
    toggle._slide.setCurrentTime(toggle._slide.duration())
    assert knob.pos() == off


def test_the_pill_leaves_room_for_a_round_knob(qapp, tmp_path, monkeypatch):
    """Qt squares off a corner once its radius passes half the widget, so a knob
    that fills the track cannot be round; the switch has to be inset."""
    monkeypatch.setenv(LOCAL_LLM_KEY, "true")
    window = open_settings_window(qapp, tmp_path, monkeypatch)
    try:
        toggle = window.local_llm_toggle
        assert toggle.thumb.x() == toggle.PILL_WIDTH - toggle.EDGE - toggle.THUMB_SIZE
        assert 2 * toggle.EDGE == toggle.PILL_HEIGHT - toggle.THUMB_SIZE
    finally:
        discard(window)


def test_choosing_a_row_from_the_model_dropdown_saves_it_without_killing_the_app(llm_window):
    """`activated` hands PyQt6 slots the row index, which used to abort the app."""
    combo = llm_window.ollama_model_combo
    combo.blockSignals(True)
    combo.clear()
    combo.addItems(["qwen3.5-4b", "qwen3.5-0.8b"])
    combo.setCurrentText("qwen3.5-4b")
    combo.blockSignals(False)

    combo.textActivated.emit("qwen3.5-4b")

    assert llm_window.ollama_provider.model == "qwen3.5-4b"
    assert (OLLAMA_MODEL_KEY, "qwen3.5-4b") in llm_window._persisted

    combo.activated.emit(1)

    assert llm_window.ollama_provider.model == "qwen3.5-4b"


def test_switching_models_empties_the_replaced_one_from_vram(llm_window):
    """Ollama would otherwise keep both models resident for its own keep_alive."""
    previous = llm_window.ollama_provider
    llm_window.ollama_server.owned = True

    llm_window.ollama_model_combo.textActivated.emit("qwen3.5-4b")

    assert previous.unloaded == ["qwen3.5-0.8b"]
    assert llm_window.ollama_provider.model == "qwen3.5-4b"


def test_a_model_switch_without_a_server_we_started_knocks_on_no_door(llm_window):
    previous = llm_window.ollama_provider
    llm_window.ollama_server.owned = False

    llm_window.ollama_model_combo.textActivated.emit("qwen3.5-0.8b")

    assert previous.unloaded == []


def test_picking_the_model_already_in_use_changes_nothing(llm_window):
    previous = llm_window.ollama_provider
    llm_window.ollama_server.owned = True

    llm_window.ollama_model_combo.textActivated.emit("qwen3.5-0.8b")

    assert llm_window.ollama_provider is previous
    assert previous.unloaded == []
    assert (OLLAMA_MODEL_KEY, "qwen3.5-0.8b") not in llm_window._persisted


def test_saved_recommendations_restore_after_vision_model_rename(llm_window, monkeypatch):
    llm_window.local_llm_enabled = True
    legacy_key = llm_window._recommendation_cache_keys()[1]
    saved = object()
    calls = []

    def get(key):
        calls.append(key)
        return (saved, "Ollama", "qwen3.5-0.8b") if key == legacy_key else None

    monkeypatch.setattr(llm_window.recommendation_repository, "get", get)
    rendered = []
    monkeypatch.setattr(
        llm_window,
        "_render_suggestions",
        lambda recommendations, source: rendered.append((recommendations, source)),
    )

    llm_window._restore_saved_recommendations()

    assert calls[-1] == legacy_key
    assert rendered == [(saved, "Saran tersimpan · Ollama · qwen3.5-0.8b")]


def test_recommendation_failure_keeps_latest_saved_cache(llm_window, monkeypatch):
    saved = object()
    monkeypatch.setattr(
        llm_window.recommendation_repository,
        "get_latest",
        lambda: (saved, "Ollama", "qwen3.5-0.8b"),
    )
    rendered = []
    monkeypatch.setattr(
        llm_window,
        "_render_suggestions",
        lambda recommendations, source: rendered.append((recommendations, source)),
    )

    llm_window._recommendations_finished(
        [],
        "AI_RESPONSE_INVALID: format respons AI tidak valid",
        "Ollama",
    )

    assert rendered == [(saved, "Saran tersimpan · Ollama · qwen3.5-0.8b")]


def test_a_chat_queued_before_the_switch_off_never_wakes_the_server(llm_window):
    server = FakeServer("http://127.0.0.1:11434")
    answers = []
    worker = LLMWorker(
        FakeOllamaProvider(),
        "halo",
        "Ollama",
        llm_window,
        server=server,
        local_still_wanted=lambda: False,
    )
    worker.finished_response.connect(lambda text, ok: answers.append((text, ok)))

    worker.run()

    assert server.ensure_calls == 0
    assert answers == [(LOCAL_MODE_STOPPED_MESSAGE, False)]


def test_a_model_refresh_queued_before_the_switch_off_never_wakes_the_server(llm_window):
    server = FakeServer("http://127.0.0.1:11434")
    results = []
    worker = OllamaModelsWorker(
        FakeOllamaProvider(),
        llm_window,
        server=server,
        local_still_wanted=lambda: False,
    )
    worker.finished_models.connect(lambda models, error: results.append((models, error)))

    worker.run()

    assert server.ensure_calls == 0
    assert results == [([], LOCAL_MODE_STOPPED_MESSAGE)]


def test_an_aborted_refresh_leaves_the_model_list_and_the_badge_alone(llm_window):
    combo = llm_window.ollama_model_combo
    listed = [combo.itemText(row) for row in range(combo.count())]
    llm_window.local_llm_enabled = False

    llm_window._ollama_models_ready([], LOCAL_MODE_STOPPED_MESSAGE)

    assert [combo.itemText(row) for row in range(combo.count())] == listed
    assert "Belum diaktifkan" in llm_window.ollama_status_badge.text()


def test_idle_minutes_are_clamped_persisted_and_reapplied(llm_window):
    assert llm_window.ollama_idle_slider.minimum() == 1
    assert llm_window.ollama_idle_slider.maximum() == 60
    assert llm_window.ollama_idle_slider.value() == 5
    assert llm_window.ollama_idle_minutes == 5
    assert llm_window.ollama_idle_value.text() == "5 mnt"
    # The slider is filled in before its signal is connected, so building the
    # window must not look like the user changed anything.
    assert (OLLAMA_IDLE_KEY, "5") not in llm_window._persisted

    llm_window.ollama_idle_slider.setValue(12)

    assert llm_window.ollama_idle_minutes == 12
    assert llm_window.ollama_idle_value.text() == "12 mnt"
    assert (OLLAMA_IDLE_KEY, "12") in llm_window._persisted


def test_idle_timeout_stops_only_the_server_we_started(llm_window):
    enable_local(llm_window)
    llm_window.ollama_server.owned = True

    llm_window._local_idle_elapsed()

    assert llm_window.ollama_server.stop_calls == 1
    assert llm_window.ollama_server.owned is False
    assert "dimatikan karena tidak dipakai" in llm_window.ollama_status_badge.text()


def test_turning_local_llm_off_stops_the_running_server(llm_window):
    llm_window._set_local_llm_enabled(True)
    llm_window.ollama_server.owned = True

    llm_window._set_local_llm_enabled(False)

    assert llm_window.ollama_server.stop_calls == 1
    assert llm_window._local_idle_timer.isActive() is False
