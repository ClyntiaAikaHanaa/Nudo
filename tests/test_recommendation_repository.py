from app.ai.recommendations import ActivityRecommendation, recommendation_context_key
from app.repositories.recommendation_repository import RecommendationRepository


class _Context:
    def __init__(self, value):
        self.value = value

    def build(self):
        return {"tanggal_sekarang_wib": "berubah", "tugas": [self.value]}


def test_recommendations_round_trip(tmp_path):
    repository = RecommendationRepository(tmp_path / "recommendations.sqlite3")
    items = [
        ActivityRecommendation(30, "Laporan", "Fokus"),
        ActivityRecommendation(45, "Lanjutkan hobi", "Santai"),
        ActivityRecommendation(20, "Main game", "Jeda"),
    ]

    repository.save("context", items, "Ollama", "qwen3.5-0.8b")

    assert repository.get("context") == (items, "Ollama", "qwen3.5-0.8b")


def test_get_latest_ignores_provider_and_model(tmp_path):
    repository = RecommendationRepository(tmp_path / "recommendations.sqlite3")
    items = [
        ActivityRecommendation(30, "Laporan", "Fokus"),
        ActivityRecommendation(45, "Lanjutkan hobi", "Santai"),
        ActivityRecommendation(20, "Main game", "Jeda"),
    ]

    repository.save("old-context", items, "Gemini", "gemini-2.5-flash")

    assert repository.get_latest() == (items, "Gemini", "gemini-2.5-flash")


def test_context_key_ignores_current_time_but_changes_task_context():
    first = recommendation_context_key(_Context("A"), 110, "Ollama", "model")
    second = recommendation_context_key(_Context("A"), 110, "Ollama", "model")
    changed = recommendation_context_key(_Context("B"), 110, "Ollama", "model")
    different_model = recommendation_context_key(_Context("A"), 110, "Gemini", "other-model")

    assert first == second
    assert first == different_model
    assert first != changed
