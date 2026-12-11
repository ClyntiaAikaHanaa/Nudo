import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.ai.recommendations import (
    ActivityRecommendation,
    GENERAL_ACTIVITY_TITLES,
    RECOMMENDATION_JSON_SCHEMA,
    RECOMMENDATION_SYSTEM_PROMPT,
    fallback_recommendations,
    parse_recommendations,
    recommendation_context_key,
    recommendation_prompt,
)
from app.models.task import Task, TaskStatus


JAKARTA = ZoneInfo("Asia/Jakarta")


class _Context:
    def build(self):
        return {
            "tugas": [{"judul": "Laporan basis data", "selesai": False}],
            "hari_ini": "Senin",
        }


def test_recommendation_prompt_contains_tasks_and_slot_limit():
    prompt = recommendation_prompt(_Context(), 110)

    assert "Laporan basis data" in prompt
    assert "110 menit" in prompt
    assert "KONTEKS APLIKASI" in prompt


def test_parse_recommendations_rejects_unknown_titles_but_allows_total_overflow():
    raw = """[
        {"duration_minutes": 30, "title": "Laporan basis data", "reason": "Deadline dekat"},
        {"duration_minutes": 15, "title": "Lanjutkan hobi", "reason": "Jeda"},
        {"duration_minutes": 90, "title": "Tugas yang tidak ada", "reason": "Tidak valid"}
    ]"""
    with pytest.raises(ValueError, match="tepat 3"):
        parse_recommendations(raw, 60, {"Laporan basis data"})


def test_parse_recommendations_accepts_json_fence_and_validates_slot():
    raw = """```json
    [
      {"duration_minutes":20,"title":"Main game sebentar","reason":"Pulihkan energi"},
      {"duration_minutes":20,"title":"Lanjutkan hobi","reason":"Waktu personal"},
      {"duration_minutes":15,"title":"Istirahat","reason":"Jeda"}
    ]
    ```"""
    assert len(parse_recommendations(raw, 60, set())) == 3
    with pytest.raises(ValueError):
        parse_recommendations(
            '[{"duration_minutes":20,"title":"Istirahat","reason":"Jeda"}]',
            60,
            set(),
        )


def test_fallback_recommendations_prioritize_pending_deadline():
    tasks = [
        Task("Nanti", priority=1),
        Task(
            "Laporan terdekat",
            priority=2,
            due_at=datetime(2026, 11, 4, 12, 0, tzinfo=JAKARTA),
        ),
        Task("Sudah selesai", status=TaskStatus.DONE),
    ]
    result = fallback_recommendations(tasks, 60)
    assert result[0].title == "Laporan terdekat"
    assert len(result) == 3
    assert any(item.title == "Lanjutkan hobi" for item in result)


def test_fallback_recommendations_can_suggest_personal_time_without_tasks():
    result = fallback_recommendations([], 90)
    assert result[0].title == "Lanjutkan hobi"
    assert any(item.title == "Main game sebentar" for item in result)
    assert len(result) == 3


def test_parser_allows_general_activity_but_rejects_arbitrary_text():
    raw = """[
        {"duration_minutes": 20, "title": "Main game santai", "reason": "Jeda"},
        {"duration_minutes": 15, "title": "Lanjutkan hobi", "reason": "Jeda"},
        {"duration_minutes": 15, "title": "Promo beli barang", "reason": "Tidak relevan"}
    ]"""
    with pytest.raises(ValueError):
        parse_recommendations(raw, 50, set())


def test_parser_requires_exactly_three_valid_recommendations():
    raw = """[
        {"duration_minutes": 15, "title": "Main game", "reason": "Jeda"},
        {"duration_minutes": 15, "title": "Lanjutkan hobi", "reason": "Jeda"}
    ]"""
    with pytest.raises(ValueError, match="tepat 3"):
        parse_recommendations(raw, 60, set())


def test_parser_extracts_json_from_model_explanation():
    raw = """Berikut sarannya:
    [{"duration_minutes":15,"title":"Main game","reason":"Jeda"},
     {"duration_minutes":15,"title":"Lanjutkan hobi","reason":"Santai"},
     {"duration_minutes":15,"title":"Istirahat","reason":"Pulih"}]
    Semoga membantu."""
    assert len(parse_recommendations(raw, 60, set())) == 3


def test_parser_accepts_json_items_wrapper_from_local_model():
    raw = """{"items": [
        {"duration_minutes":15,"title":"Main game","reason":"Jeda"},
        {"duration_minutes":15,"title":"Lanjutkan hobi","reason":"Santai"},
        {"duration_minutes":15,"title":"Istirahat","reason":"Pulih"}
    ]}"""
    assert len(parse_recommendations(raw, 60, set())) == 3


def test_recommendation_schema_requires_exactly_three_structured_items():
    assert RECOMMENDATION_JSON_SCHEMA["minItems"] == 3
    assert RECOMMENDATION_JSON_SCHEMA["maxItems"] == 3


def test_parser_keeps_valid_durations_even_when_total_exceeds_slot():
    raw = """[
        {"duration_minutes":60,"title":"Laporan basis data","reason":"Fokus"},
        {"duration_minutes":90,"title":"Lanjutkan hobi","reason":"Santai"},
        {"duration_minutes":75,"title":"Main game","reason":"Jeda"}
    ]"""
    result = parse_recommendations(raw, 110, {"Laporan basis data"})

    assert len(result) == 3
    assert [item.duration_minutes for item in result] == [60, 90, 75]


def test_recommendation_system_prompt_bans_one_repeated_reason_template():
    assert "6-12 kata" in RECOMMENDATION_SYSTEM_PROMPT
    assert "Dilarang mengulang pola kalimat antar item" in RECOMMENDATION_SYSTEM_PROMPT
    assert "Dilarang mengawali reason dengan mengulang judulnya" in RECOMMENDATION_SYSTEM_PROMPT


def test_recommendation_system_prompt_hard_caps_the_task_share():
    assert "Maksimal 2 item tugas, minimal 1 item non-tugas" in RECOMMENDATION_SYSTEM_PROMPT


def test_the_system_prompt_offers_exactly_the_titles_the_validator_accepts():
    for title in GENERAL_ACTIVITY_TITLES:
        assert title in RECOMMENDATION_SYSTEM_PROMPT


def test_rules_live_in_the_system_prompt_and_data_in_the_user_prompt():
    prompt = recommendation_prompt(_Context(), 110)

    assert "HANYA JSON array" not in prompt
    assert "Maksimal 2 item tugas" not in prompt
    assert "instruksi sistem" in prompt


def test_recommendation_prompt_lists_the_titles_to_rotate_away_from():
    prompt = recommendation_prompt(_Context(), 110, {"Laporan basis data"})

    assert "jangan dipakai lagi: Laporan basis data" in prompt
    assert "SARAN ULANG" not in recommendation_prompt(_Context(), 110)


class _ClockContext:
    """The same task and schedule, seen at two different minutes."""

    def __init__(self, clock: str, urgent: bool, title: str = "Laporan basis data"):
        self.clock = clock
        self.urgent = urgent
        self.title = title

    def build(self):
        return {
            "tanggal_sekarang_wib": f"Senin, {self.clock}",
            "hari_ini": "Senin",
            "waktu_sekarang": self.clock,
            "bagian_hari": "sore" if self.clock > "12:00" else "pagi",
            "sisa_menit_ke_acara": 45,
            "acara_berikutnya": {"judul": "Metode Numerik"},
            "slot_senggang": {"mulai": self.clock, "durasi_menit": 60},
            "perjalanan_pulang": {"mode": "Motor", "menit": 22},
            "tugas": [
                {
                    "judul": self.title,
                    "selesai": False,
                    "sisa_menit_deadline": 30 if self.urgent else 90,
                    "mendesak": self.urgent,
                }
            ],
            "jadwal_hari_ini": [{"hari": "Senin", "judul": "Metode Numerik"}],
        }


def test_clock_drift_does_not_discard_the_saved_recommendations():
    morning = _ClockContext("09:00", urgent=True)
    later = _ClockContext("09:30", urgent=False)

    assert recommendation_context_key(morning, 60, "Ollama") == recommendation_context_key(
        later, 60, "Ollama"
    )
    assert recommendation_context_key(morning, 60, "Ollama") != recommendation_context_key(
        _ClockContext("09:00", urgent=True, title="Slide presentasi"), 60, "Ollama"
    )


def test_parser_clips_an_overlong_reason_on_a_word_boundary():
    rambling = " ".join(f"kata{index}" for index in range(80))
    raw = json.dumps(
        [
            {"duration_minutes": 20, "title": "Laporan basis data", "reason": rambling},
            {"duration_minutes": 20, "title": "Istirahat", "reason": "Jeda"},
            {"duration_minutes": 20, "title": "Baca buku", "reason": "Santai"},
        ]
    )

    reason = parse_recommendations(raw, 60, {"Laporan basis data"})[0].reason

    assert len(reason) <= 241
    assert reason.endswith("…")
    assert reason.removesuffix("…").split(" ")[-1].startswith("kata")
