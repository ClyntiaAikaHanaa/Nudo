"""Shared fixtures for the SmartPlaner test suite."""

from __future__ import annotations

import pytest

from app.ui import main_window


@pytest.fixture(autouse=True)
def _never_write_the_developers_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings widgets persist through .env, which is a real file with real keys."""
    monkeypatch.setattr(main_window, "update_env_value", lambda *args, **kwargs: None)
