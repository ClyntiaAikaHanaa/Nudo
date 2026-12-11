import os

from app.config import (
    FEED_ENV_KEY,
    HERE_KEY,
    env_minutes,
    load_env_file,
    mask_url,
    update_env_value,
    validate_ical_url,
)
from main import _load_local_env


def test_validate_and_mask_ical_url_without_exposing_full_value():
    url = "https://moodle.example.test/calendar/export.ics?token=fixture"

    assert validate_ical_url(url) == url
    masked = mask_url(url)
    assert masked != url
    assert "token=fixture" not in masked


def test_invalid_ical_url_is_rejected():
    for value in ("", "ftp://example.test/feed.ics", "not a url"):
        try:
            validate_ical_url(value)
        except ValueError:
            pass
        else:
            raise AssertionError("Expected URL validation failure")


def test_env_update_preserves_other_values(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text("OTHER_SETTING=keep\nSMARTPLANER_MOODLE_ICAL_URL=old\n", encoding="utf-8")

    update_env_value(env_path, FEED_ENV_KEY, "https://example.test/new.ics")
    values = load_env_file(env_path)

    assert values["OTHER_SETTING"] == "keep"
    assert values[FEED_ENV_KEY] == "https://example.test/new.ics"


def test_a_blank_exported_variable_still_loads_the_stored_key(tmp_path, monkeypatch):
    """Windows or the IDE can export a name as an empty string; that must not hide
    the value saved in .env, or the settings field opens blank on every launch."""
    env_path = tmp_path / ".env"
    env_path.write_text(f"{HERE_KEY}=stored-key\nOTHER_SETTING=keep\n", encoding="utf-8")
    monkeypatch.setenv(HERE_KEY, "")

    _load_local_env(env_path)

    assert os.environ[HERE_KEY] == "stored-key"
    assert os.environ["OTHER_SETTING"] == "keep"


def test_a_real_process_variable_outranks_the_stored_one(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text(f"{HERE_KEY}=stored-key\n", encoding="utf-8")
    monkeypatch.setenv(HERE_KEY, "from-the-shell")

    _load_local_env(env_path)

    assert os.environ[HERE_KEY] == "from-the-shell"


def test_env_minutes_clamps_a_typo_into_the_allowed_range():
    assert env_minutes(None, default=5) == 5
    assert env_minutes("", default=5) == 5
    assert env_minutes("tujuh", default=5) == 5
    assert env_minutes("0", default=5) == 1
    assert env_minutes("900", default=5) == 60
    assert env_minutes(" 12 ", default=5) == 12
