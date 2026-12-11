"""Google Gemini SDK adapter used by the chat worker."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

from google import genai
from google.genai import types
from google.genai.errors import ClientError, ServerError


class GeminiProviderError(RuntimeError):
    """Safe provider error without including API keys or request details."""

    def __init__(self, message: str, category: str = "unknown") -> None:
        super().__init__(message)
        self.category = category


_PROXY_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)


@contextmanager
def _proxy_cleanup():
    """Temporarily clear proxy variables and restore the process environment."""
    previous = {name: os.environ.get(name) for name in _PROXY_VARS}
    try:
        for name in _PROXY_VARS:
            os.environ.pop(name, None)
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


class GeminiProvider:
    """Synchronous SDK adapter intended to run outside the Qt UI thread."""

    default_model = "gemini-3.8-flash"

    def __init__(
        self,
        api_key: str,
        model: str | None = None,
        retries: int = 3,
        backoff_seconds: float = 10.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        client_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self.api_key = api_key.strip().strip("\"'").replace("\r", "").replace("\n", "")
        self.model = model or os.getenv("SMARTPLANER_GEMINI_MODEL", self.default_model)
        self.retries = max(1, retries)
        self.backoff_seconds = max(0.0, backoff_seconds)
        self.sleep_fn = sleep_fn
        self.client_factory = client_factory or self._default_client

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    @staticmethod
    def _default_client(api_key: str) -> Any:
        return genai.Client(api_key=api_key, http_options={"timeout": 60_000})

    def generate(self, prompt: str, system: str = "") -> str:
        if not self.configured:
            raise GeminiProviderError("API key Gemini belum dikonfigurasi.")
        config = (
            types.GenerateContentConfig(system_instruction=system)
            if system.strip()
            else None
        )
        last_error: Exception | None = None
        for attempt in range(self.retries):
            try:
                with _proxy_cleanup():
                    client = self.client_factory(self.api_key)
                    response = client.models.generate_content(
                        model=self.model,
                        contents=prompt,
                        config=config,
                    )
                text = str(getattr(response, "text", "") or "").strip()
                if not text:
                    raise GeminiProviderError("Gemini mengembalikan respons kosong.", "empty")
                return text
            except GeminiProviderError:
                raise
            except (ClientError, ServerError) as error:
                last_error = error
                code = getattr(error, "code", None)
                # HTTP 429 (rate limit) tidak di-retry, langsung berhenti
                if code == 429:
                    break
                # HTTP 503 (server busy) dan 500 (internal error) di-retry dengan backoff
                if code in (500, 503):
                    if attempt + 1 >= self.retries:
                        break
                    self.sleep_fn(self.backoff_seconds * (attempt + 1))
                    continue
                # Error lain tidak di-retry
                break
            except Exception as error:
                last_error = error
                code = getattr(error, "code", None)
                if code == 429:
                    break
                if code in (500, 503):
                    if attempt + 1 >= self.retries:
                        break
                    self.sleep_fn(self.backoff_seconds * (attempt + 1))
                    continue
                break
        code = getattr(last_error, "code", None)
        if code == 429:
            category = "HTTP 429"
            detail = "quota/rate-limit; tunggu dan cek AI Studio"
        elif code in (400, 401, 403):
            category = f"HTTP {code}"
            detail = "key/request; periksa key dan restriction"
        elif code == 404:
            category = "HTTP 404"
            detail = "model unavailable; pilih SMARTPLANER_GEMINI_MODEL"
        elif code in (500, 503):
            category = f"HTTP {code}"
            detail = "server busy; coba lagi nanti"
        elif last_error is not None and "timeout" in type(last_error).__name__.lower():
            category = "timeout"
            detail = "timeout; coba lagi nanti"
        elif last_error is not None:
            category = type(last_error).__name__
            detail = "periksa koneksi dan konfigurasi"
        else:
            category = "unknown"
            detail = "periksa koneksi dan konfigurasi"
        raise GeminiProviderError(
            f"Gemini gagal dihubungi ({category}). "
            f"{detail}.",
            category,
        )
