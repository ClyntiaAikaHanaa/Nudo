"""Unit tests for the Ollama local LLM adapter."""

from __future__ import annotations

import httpx
import pytest

from app.ai.ollama import DEFAULT_OLLAMA_MODEL, DEFAULT_OLLAMA_URL, OllamaProvider, OllamaProviderError
from app.config import LOCAL_LLM_KEY, OLLAMA_MODEL_KEY, OLLAMA_URL_KEY, env_flag


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("boom", request=None, response=self)

    def json(self) -> dict:
        return self._payload


class FakeClient:
    """Stand-in for httpx.Client that records requests and replays replies."""

    def __init__(self, replies: list) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str, dict | None]] = []

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None

    def close(self) -> None:
        return None

    def request(self, method: str, url: str, json=None, timeout=None) -> FakeResponse:
        self.calls.append((method, url, json))
        reply = self.replies.pop(0) if self.replies else FakeResponse({})
        if isinstance(reply, Exception):
            raise reply
        return reply


def make_provider(replies: list, **kwargs) -> tuple[OllamaProvider, FakeClient]:
    client = FakeClient(replies)
    provider = OllamaProvider(
        model="qwen3.5-4b",
        client_factory=lambda: client,
        sleep_fn=lambda seconds: None,
        **kwargs,
    )
    return provider, client


def test_generate_posts_chat_payload_and_returns_content():
    provider, client = make_provider([FakeResponse({"message": {"content": "  Halo  "}, "done": True})])

    assert provider.generate("pertanyaan") == "Halo"
    method, url, payload = client.calls[0]
    assert (method, url) == ("POST", f"{DEFAULT_OLLAMA_URL}/api/chat")
    assert payload["model"] == "qwen3.5-4b"
    assert payload["stream"] is False
    assert payload["think"] is False
    assert payload["messages"] == [{"role": "user", "content": "pertanyaan"}]


def test_default_model_is_available_chat_model():
    assert DEFAULT_OLLAMA_MODEL == "qwen3.5-0.8b"


def test_generate_json_requests_bounded_json_output():
    provider, client = make_provider(
        [FakeResponse({"message": {"content": '[{"title":"Istirahat"}]'}})]
    )

    assert provider.generate_json("saran") == '[{"title":"Istirahat"}]'

    method, url, payload = client.calls[0]
    assert (method, url) == ("POST", f"{DEFAULT_OLLAMA_URL}/api/chat")
    assert payload["format"] == "json"
    assert payload["think"] is False
    assert payload["options"] == {"temperature": 0.2, "num_predict": 384, "num_ctx": 4096}


def test_generate_json_accepts_a_schema_format():
    schema = {"type": "array", "minItems": 3}
    provider, client = make_provider(
        [FakeResponse({"message": {"content": "[]"}})]
    )

    provider.generate_json("saran", schema=schema)

    assert client.calls[0][2]["format"] == schema


def test_generate_json_sends_the_temperature_it_is_given():
    provider, client = make_provider(
        [FakeResponse({"message": {"content": "[]"}})]
    )

    provider.generate_json("saran", temperature=0.9)

    assert client.calls[0][2]["options"]["temperature"] == 0.9


def test_generate_json_asks_for_a_window_that_really_holds_the_request():
    provider, client = make_provider(
        [FakeResponse({"message": {"content": "[]"}})] * 3
    )

    provider.generate_json("saran singkat")
    assert client.calls[0][2]["options"]["num_ctx"] == 4096

    provider.generate_json("x" * 10_000, system="y" * 10_000)
    window = client.calls[1][2]["options"]["num_ctx"]
    assert 4096 < window < 16_384
    assert window % 512 == 0

    provider.generate_json("x" * 100_000)
    assert client.calls[2][2]["options"]["num_ctx"] == 16_384


def test_generate_json_puts_the_rulebook_in_a_system_turn():
    provider, client = make_provider(
        [FakeResponse({"message": {"content": "[]"}})]
    )

    provider.generate_json("data hari ini", system="aturan sistem")

    assert client.calls[0][2]["messages"] == [
        {"role": "system", "content": "aturan sistem"},
        {"role": "user", "content": "data hari ini"},
    ]


def test_generate_keeps_a_single_user_turn_without_a_system_prompt():
    provider, client = make_provider(
        [FakeResponse({"message": {"content": "halo"}})]
    )

    provider.generate("tanya")

    assert client.calls[0][2]["messages"] == [{"role": "user", "content": "tanya"}]


def test_list_models_reads_tags_endpoint():
    provider, client = make_provider(
        [FakeResponse({"models": [{"name": "qwen3.5-4b"}, {"name": "  "}, {"name": "gemma3"}]})]
    )

    assert provider.list_models() == ["qwen3.5-4b", "gemma3"]
    assert client.calls[0][:2] == ("GET", f"{DEFAULT_OLLAMA_URL}/api/tags")


def test_list_models_strips_the_implicit_latest_suffix():
    tags = {"models": [{"name": "qwen3.5-4b:latest"}, {"name": "phi4-mini:q4"}]}
    provider, _ = make_provider([FakeResponse(tags), FakeResponse(tags)])

    assert provider.list_models() == ["qwen3.5-4b", "phi4-mini:q4"]
    assert provider.missing_models(["qwen3.5-4b:latest", "gemma3"]) == ["gemma3"]


def test_unload_empties_the_replaced_model_instead_of_waiting_out_keep_alive():
    provider, client = make_provider([FakeResponse({"models": []})])

    provider.unload("qwen3.5-4b:latest")

    method, url, payload = client.calls[0]
    assert (method, url) == ("POST", f"{DEFAULT_OLLAMA_URL}/api/chat")
    assert payload == {"model": "qwen3.5-4b", "messages": [], "keep_alive": 0}


def test_an_unload_that_cannot_reach_the_server_stays_silent():
    """Housekeeping must never surface as a failed model switch."""
    provider, client = make_provider([httpx.ConnectError("offline"), httpx.ConnectError("offline")])

    provider.unload("qwen3.5-4b")
    provider.unload("   ")

    assert len(client.calls) == 1


def test_missing_models_reports_only_absent_names():
    provider, _ = make_provider([FakeResponse({"models": [{"name": "qwen3.5-4b"}]})])

    assert provider.missing_models(["qwen3.5-4b", "qwen3.5-0.8b"]) == ["qwen3.5-0.8b"]


def test_unreachable_server_is_reported_as_offline_without_prompt_leak():
    provider, _ = make_provider([httpx.ConnectError("secret socket detail")])

    with pytest.raises(OllamaProviderError) as caught:
        provider.generate("rahasia pengguna")

    assert caught.value.category == "offline"
    assert "ollama serve" in str(caught.value)
    assert "rahasia pengguna" not in str(caught.value)
    assert "secret" not in str(caught.value)


def test_unknown_model_is_not_retried():
    provider, client = make_provider([FakeResponse({"error": "not found"}, status_code=404)])

    with pytest.raises(OllamaProviderError) as caught:
        provider.generate("halo")

    assert caught.value.category == "model"
    assert "qwen3.5-4b" in str(caught.value)
    assert len(client.calls) == 1


def test_server_busy_retries_then_fails_safely():
    sleeps: list[float] = []
    provider, client = make_provider(
        [FakeResponse({}, status_code=503), FakeResponse({}, status_code=503)],
        retries=2,
    )
    provider.sleep_fn = sleeps.append

    with pytest.raises(OllamaProviderError) as caught:
        provider.generate("halo")

    assert caught.value.category == "HTTP 503"
    assert len(client.calls) == 2
    assert sleeps == [1.0]


def test_timeout_and_empty_replies_are_categorized():
    provider, _ = make_provider([httpx.ReadTimeout("secret timeout"), httpx.ReadTimeout("secret timeout")], retries=2)
    with pytest.raises(OllamaProviderError) as caught:
        provider.generate("halo")
    assert caught.value.category == "timeout"
    assert "secret" not in str(caught.value)

    provider, _ = make_provider([FakeResponse({"message": {"content": ""}})])
    with pytest.raises(OllamaProviderError) as caught:
        provider.generate("halo")
    assert caught.value.category == "empty"


def test_defaults_and_url_normalisation():
    provider = OllamaProvider(base_url=" http://localhost:11434/ ", model="")

    assert provider.base_url == "http://localhost:11434"
    assert provider.model == DEFAULT_OLLAMA_MODEL
    assert provider.configured


def test_env_keys_and_flag_parsing():
    assert (LOCAL_LLM_KEY, OLLAMA_URL_KEY, OLLAMA_MODEL_KEY) == (
        "SMARTPLANER_LOCAL_LLM_ENABLED",
        "SMARTPLANER_OLLAMA_URL",
        "SMARTPLANER_OLLAMA_MODEL",
    )
    assert env_flag("true") and env_flag("YA") and env_flag("1")
    assert not env_flag("false") and not env_flag("") and env_flag(None, default=True)
