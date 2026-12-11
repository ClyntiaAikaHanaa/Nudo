"""Ollama local LLM adapter used by the chat worker.

Endpoints (native Ollama REST API):
  POST {base}/api/chat    one-shot completion, streaming disabled
  GET  {base}/api/tags    lists models the server can load
  GET  {base}/api/version health check

Security note: prompts, model output and full request bodies never appear in
error messages — only the server address and the model name, which are local.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen3.5-0.8b"

# Local inference on a laptop can be slow; the Qt worker has its own watchdog.
REQUEST_TIMEOUT_SECONDS = 180.0
# An unload is housekeeping on the UI thread, so it must never become a freeze.
UNLOAD_TIMEOUT_SECONDS = 2.0


def _chat_messages(prompt: str, system: str = "") -> list[dict[str, str]]:
    """Split the request so the permanent rules arrive as a system turn."""
    messages = []
    if system.strip():
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    return messages


# Ollama answers HTTP 400 without running a single token when the request does not
# fit the model window, so the window is asked for per request instead of trusting
# whatever default the server was started with.
MIN_CONTEXT_TOKENS = 4096
MAX_CONTEXT_TOKENS = 16384
# Measured on the local model: 8.7k characters of prompt + context = 2.9k tokens,
# so ~3 characters per token. 2.6 keeps a little headroom instead of a rejected call.
CHARS_PER_TOKEN = 2.6


def _context_window(text: str, reply_tokens: int) -> int:
    """Return a num_ctx that holds this prompt and a reasonable answer."""
    needed = int(len(text) / CHARS_PER_TOKEN) + int(reply_tokens) + 256
    needed = min(MAX_CONTEXT_TOKENS, max(MIN_CONTEXT_TOKENS, needed))
    return ((needed + 511) // 512) * 512


class OllamaProviderError(RuntimeError):
    """Safe provider error that keeps prompt content out of the UI and logs."""

    def __init__(self, message: str, category: str = "unknown") -> None:
        super().__init__(message)
        self.category = category


class OllamaProvider:
    """Synchronous REST adapter intended to run outside the Qt UI thread."""

    default_model = DEFAULT_OLLAMA_MODEL

    def __init__(
        self,
        base_url: str = DEFAULT_OLLAMA_URL,
        model: str = DEFAULT_OLLAMA_MODEL,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        retries: int = 2,
        backoff_seconds: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.base_url = (base_url or DEFAULT_OLLAMA_URL).strip().rstrip("/")
        self.model = (model or DEFAULT_OLLAMA_MODEL).strip()
        self.timeout = timeout
        self.retries = max(1, retries)
        self.backoff_seconds = max(0.0, backoff_seconds)
        self.sleep_fn = sleep_fn
        self.client_factory = client_factory or self._default_client

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model)

    @staticmethod
    def _default_client() -> Any:
        """Client that ignores system proxy variables for a localhost server."""
        return httpx.Client(trust_env=False)

    # ------------------------------------------------------------------ #
    # Public API                                                           #
    # ------------------------------------------------------------------ #

    def generate(self, prompt: str, system: str = "") -> str:
        """Return the assistant reply for a prompt."""
        data = self._request(
            "POST",
            "/api/chat",
            json={
                "model": self.model,
                "messages": _chat_messages(prompt, system),
                "stream": False,
                # Without this, thinking models spend the whole budget on "thinking"
                # and leave "content" empty; other models ignore the flag.
                "think": False,
                "options": {"num_ctx": _context_window(system + prompt, 1024)},
            },
        )
        message = data.get("message") or {}
        text = str(message.get("content", "") or data.get("response", "")).strip()
        if not text:
            raise OllamaProviderError(
                f"Model '{self.model}' mengembalikan respons kosong.",
                "empty",
            )
        return text

    def generate_json(
        self,
        prompt: str,
        max_tokens: int = 384,
        schema: dict | None = None,
        temperature: float = 0.2,
        system: str = "",
    ) -> str:
        """Return a short JSON response for structured tasks such as recommendations."""
        response_format: str | dict = schema or "json"
        data = self._request(
            "POST",
            "/api/chat",
            json={
                "model": self.model,
                "messages": _chat_messages(prompt, system),
                "stream": False,
                "format": response_format,
                "think": False,
                "options": {
                    "temperature": temperature,
                    "num_predict": max(128, int(max_tokens)),
                    "num_ctx": _context_window(system + prompt, max_tokens),
                },
            },
        )
        message = data.get("message") or {}
        text = str(message.get("content", "") or data.get("response", "")).strip()
        if not text:
            raise OllamaProviderError(
                f"Model '{self.model}' mengembalikan respons JSON kosong.",
                "empty",
            )
        return text

    def list_models(self) -> list[str]:
        """Return the model names available on the server."""
        data = self._request("GET", "/api/tags")
        return [
            self.strip_latest(str(item.get("name", "")))
            for item in data.get("models", [])
            if str(item.get("name", "")).strip()
        ]

    def unload(self, model: str) -> None:
        """Drop a loaded model instead of letting it sit out the server's keep_alive.

        An empty message list with keep_alive=0 is what `ollama stop` sends. Failure
        is ignored on purpose: the model simply stays resident, which is what would
        have happened without this call at all.
        """
        name = self.strip_latest(model)
        if not name:
            return
        try:
            with self.client_factory() as client:
                client.request(
                    "POST",
                    f"{self.base_url}/api/chat",
                    json={"model": name, "messages": [], "keep_alive": 0},
                    timeout=UNLOAD_TIMEOUT_SECONDS,
                )
        except httpx.HTTPError:
            return

    @staticmethod
    def strip_latest(name: str) -> str:
        """/api/tags appends ':latest', which Ollama also accepts without it."""
        trimmed = name.strip()
        return trimmed[: -len(":latest")] if trimmed.endswith(":latest") else trimmed

    def missing_models(self, names: list[str]) -> list[str]:
        """Return which of the wanted model names the server does not have."""
        available = {self.strip_latest(name) for name in self.list_models()}
        return [name for name in names if self.strip_latest(name) not in available]

    # ------------------------------------------------------------------ #
    # Internal helpers                                                     #
    # ------------------------------------------------------------------ #

    def _request(self, method: str, path: str, json: dict | None = None) -> dict:
        url = f"{self.base_url}{path}"
        last_error: Exception | None = None
        for attempt in range(self.retries):
            try:
                with self.client_factory() as client:
                    response = client.request(method, url, json=json, timeout=self.timeout)
                if response.status_code == 404:
                    raise OllamaProviderError(
                        f"Model '{self.model}' belum tersedia di server Ollama. "
                        "Impor file GGUF-nya terlebih dahulu.",
                        "model",
                    )
                if response.status_code >= 400 and response.status_code < 500:
                    response.raise_for_status()
                if response.status_code >= 500:
                    raise _RetryableHTTP(response.status_code)
                response.raise_for_status()
                return response.json()
            except OllamaProviderError:
                raise
            except httpx.ConnectError:
                raise OllamaProviderError(
                    f"Server Ollama tidak dapat dihubungi di {self.base_url}. "
                    "Jalankan 'ollama serve' lalu coba lagi.",
                    "offline",
                ) from None
            except (_RetryableHTTP, httpx.TimeoutException) as error:
                last_error = error
                if attempt + 1 < self.retries:
                    self.sleep_fn(self.backoff_seconds * (attempt + 1))
                    continue
            except httpx.HTTPStatusError as error:
                raise OllamaProviderError(
                    f"Ollama menolak permintaan (HTTP {error.response.status_code}).",
                    f"HTTP {error.response.status_code}",
                ) from None
            except httpx.HTTPError as error:
                last_error = error
                if attempt + 1 < self.retries:
                    self.sleep_fn(self.backoff_seconds * (attempt + 1))
                    continue
        if isinstance(last_error, _RetryableHTTP):
            raise OllamaProviderError(
                f"Server Ollama sedang sibuk (HTTP {last_error.status_code}). Coba lagi.",
                f"HTTP {last_error.status_code}",
            ) from last_error
        if isinstance(last_error, httpx.TimeoutException):
            raise OllamaProviderError(
                f"Model '{self.model}' melebihi batas waktu "
                f"{int(self.timeout)} detik. Coba model yang lebih ringan.",
                "timeout",
            ) from last_error
        raise OllamaProviderError(
            f"Ollama gagal dihubungi ({type(last_error).__name__}). "
            f"Periksa server di {self.base_url}.",
            type(last_error).__name__,
        ) from last_error


class _RetryableHTTP(Exception):
    """Server-side status that is worth retrying once."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
