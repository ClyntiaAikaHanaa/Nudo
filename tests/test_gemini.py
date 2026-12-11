import os

from app.ai.gemini import GeminiProvider, GeminiProviderError
from app.config import mask_secret, normalize_secret, update_env_value


class FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeModels:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.calls: list[tuple[str, str]] = []
        self.system_instructions: list[object] = []

    def generate_content(self, *, model: str, contents, config=None, **kwargs) -> FakeResponse:
        self.calls.append((model, contents))
        self.system_instructions.append(getattr(config, "system_instruction", None))
        return self.response


class FakeClient:
    def __init__(self, response: FakeResponse) -> None:
        self.models = FakeModels(response)


def test_gemini_sdk_success_uses_configured_model_and_restores_proxy(monkeypatch):
    fake = FakeClient(FakeResponse("Jawaban dummy"))
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.test")
    monkeypatch.setenv("HTTPS_PROXY", "https://proxy.test")

    provider = GeminiProvider(
        "dummy-key",
        model="dummy-model",
        client_factory=lambda key: fake,
        backoff_seconds=0,
    )

    assert provider.generate("Halo") == "Jawaban dummy"
    assert fake.models.calls == [("dummy-model", "Halo")]
    assert fake.models.system_instructions == [None]
    assert os.environ["HTTP_PROXY"] == "http://proxy.test"
    assert os.environ["HTTPS_PROXY"] == "https://proxy.test"


def test_gemini_sends_the_rulebook_as_a_system_instruction(monkeypatch):
    fake = FakeClient(FakeResponse("[]"))
    provider = GeminiProvider(
        "dummy-key",
        model="dummy-model",
        client_factory=lambda key: fake,
        backoff_seconds=0,
    )

    provider.generate("data hari ini", system="aturan sistem")

    assert fake.models.calls == [("dummy-model", "data hari ini")]
    assert fake.models.system_instructions == ["aturan sistem"]


def test_gemini_retries_three_times_without_real_sleep(monkeypatch):
    class FakeServerError(Exception):
        code = 503

    monkeypatch.setattr("app.ai.gemini.ServerError", FakeServerError)
    attempts = {"count": 0}
    sleeps: list[float] = []

    def failing_client(key: str):
        attempts["count"] += 1
        raise FakeServerError("busy")

    provider = GeminiProvider(
        "dummy-key",
        client_factory=failing_client,
        sleep_fn=sleeps.append,
    )
    try:
        provider.generate("Halo")
    except GeminiProviderError as error:
        assert error.category == "HTTP 503"
        assert "dummy-key" not in str(error)
    else:
        raise AssertionError("Expected safe retry error")
    assert attempts["count"] == 3
    assert sleeps == [5.0, 5.0]


def test_gemini_missing_key_and_malformed_response_are_safe():
    try:
        GeminiProvider("").generate("Halo")
    except GeminiProviderError as error:
        assert "key" in str(error).lower()
    else:
        raise AssertionError("Expected missing key error")

    provider = GeminiProvider(
        "dummy-key",
        client_factory=lambda key: FakeClient(FakeResponse("")),
        retries=1,
        backoff_seconds=0,
    )
    try:
        provider.generate("Halo")
    except GeminiProviderError as error:
        assert "dummy-key" not in str(error)
    else:
        raise AssertionError("Expected empty response error")


def test_gemini_request_accepts_context_prompt_and_safe_status_categories(monkeypatch):
    fake = FakeClient(FakeResponse("Jawaban berbasis konteks"))
    provider = GeminiProvider(
        "dummy-key",
        model="dummy-model",
        client_factory=lambda key: fake,
        backoff_seconds=0,
    )
    context_prompt = (
        "Kamu adalah asisten SmartPlanner.\nKONTEKS APLIKASI (JSON):"
        '{"tugas":[{"judul":"Status tugas"}]}\nPERTANYAAN PENGGUNA (DATA):Status tugas'
    )

    assert provider.generate(context_prompt) == "Jawaban berbasis konteks"
    assert "KONTEKS APLIKASI" in fake.models.calls[0][1]

    class BadRequest(Exception):
        code = 400

    monkeypatch.setattr("app.ai.gemini.ServerError", BadRequest)
    bad_provider = GeminiProvider("dummy-key", client_factory=lambda key: (_ for _ in ()).throw(BadRequest("secret detail")), retries=1)
    try:
        bad_provider.generate(context_prompt)
    except GeminiProviderError as error:
        assert error.category == "HTTP 400"
        assert "secret" not in str(error)
        assert "dummy-key" not in str(error)
    else:
        raise AssertionError("Expected safe categorized error")


def test_gemini_common_failures_are_categorized_without_details(monkeypatch):
    for code in (401, 429, 503):
        class CodedError(Exception):
            pass

        CodedError.code = code
        monkeypatch.setattr("app.ai.gemini.ServerError", CodedError)
        provider = GeminiProvider(
            "dummy-key",
            client_factory=lambda key, error=CodedError(f"secret-{code}"): (_ for _ in ()).throw(error),
            retries=1,
        )
        try:
            provider.generate("context")
        except GeminiProviderError as error:
            assert error.category == f"HTTP {code}"
            assert f"secret-{code}" not in str(error)
        else:
            raise AssertionError("Expected categorized API failure")

    class TimeoutError(Exception):
        pass

    provider = GeminiProvider(
        "dummy-key",
        client_factory=lambda key: (_ for _ in ()).throw(TimeoutError("secret timeout")),
        retries=1,
    )
    try:
        provider.generate("context")
    except GeminiProviderError as error:
        assert error.category == "timeout"
        assert "secret" not in str(error)
    else:
        raise AssertionError("Expected timeout failure")


def test_429_stops_without_excessive_retries(monkeypatch):
    class RateLimit(Exception):
        code = 429

    monkeypatch.setattr("app.ai.gemini.ClientError", RateLimit)
    attempts = {"count": 0}
    sleeps: list[float] = []

    def rate_limited(key: str):
        attempts["count"] += 1
        raise RateLimit("quota secret")

    provider = GeminiProvider("dummy-key", client_factory=rate_limited, sleep_fn=sleeps.append)
    try:
        provider.generate("context")
    except GeminiProviderError as error:
        assert error.category == "HTTP 429"
        assert "quota secret" not in str(error)
        assert "dummy-key" not in str(error)
    else:
        raise AssertionError("Expected quota error")
    assert attempts["count"] == 1
    assert sleeps == []


def test_key_normalization_and_model_env(monkeypatch):
    monkeypatch.setenv("SMARTPLANER_GEMINI_MODEL", "account-model")

    provider = GeminiProvider("  'dummy-key\n123'  ")

    assert provider.api_key == "dummy-key123"
    assert provider.model == "account-model"
    assert normalize_secret("  'dummy-key\n123'  ") == "dummy-key123"


def test_key_masking_and_env_update(tmp_path):
    env_path = tmp_path / ".env"
    update_env_value(env_path, "OTHER", "keep")
    update_env_value(env_path, "SMARTPLANER_GEMINI_API_KEY", "dummy-key-1234")

    assert mask_secret("dummy-key-1234") == "••••••••1234"
    assert "OTHER=keep" in env_path.read_text(encoding="utf-8")
