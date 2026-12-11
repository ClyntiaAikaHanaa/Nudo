"""Local environment configuration helpers."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

FEED_ENV_KEY = "SMARTPLANER_MOODLE_ICAL_URL"
GEMINI_KEY = "SMARTPLANER_GEMINI_API_KEY"
HERE_KEY = "SMARTPLANER_HERE_API_KEY"
TRAVEL_MODE_KEY = "SMARTPLANER_TRAVEL_MODE"
PREP_MINUTES_KEY = "SMARTPLANER_PREP_MINUTES"
TRAVEL_BUFFER_KEY = "SMARTPLANER_TRAVEL_BUFFER"
ARRIVAL_BUFFER_KEY = "SMARTPLANER_ARRIVAL_BUFFER"
LAST_TRAVEL_REFRESH_KEY = "SMARTPLANER_LAST_TRAVEL_REFRESH"
SYNC_INTERVAL_KEY = "SMARTPLANER_SYNC_INTERVAL_HOURS"
SYNC_WINDOW_KEY = "SMARTPLANER_SYNC_WINDOW_DAYS"
OLLAMA_URL_KEY = "SMARTPLANER_OLLAMA_URL"
OLLAMA_MODEL_KEY = "SMARTPLANER_OLLAMA_MODEL"
OLLAMA_IDLE_KEY = "SMARTPLANER_OLLAMA_IDLE_MINUTES"
LOCAL_LLM_KEY = "SMARTPLANER_LOCAL_LLM_ENABLED"
THEME_KEY = "SMARTPLANER_THEME"
THEME_MODE_KEY = "SMARTPLANER_THEME_MODE"
BACKGROUND_EFFECT_KEY = "SMARTPLANER_BACKGROUND_EFFECT"
PDF_MODE_KEY = "SMARTPLANER_PDF_MODE"
PDF_TARGET_KEY = "SMARTPLANER_PDF_TARGET_MB"


def env_flag(value: str | None, default: bool = False) -> bool:
    """Read a boolean out of a .env value without inventing a new vocabulary."""
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "ya", "on"}


def env_minutes(value: str | None, default: int, low: int = 1, high: int = 60) -> int:
    """Read an idle threshold in minutes, clamped so a typo cannot disable it silently."""
    try:
        minutes = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(low, min(high, minutes))


def env_float(value: str | None, default: float) -> float:
    """Read a number out of a .env value, falling back when it is not one."""
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def normalize_secret(value: str) -> str:
    """Normalize a pasted secret without logging or displaying it."""
    return value.strip().strip("\"'").replace("\r", "").replace("\n", "").strip()


def validate_ical_url(value: str) -> str:
    """Validate and normalize a public HTTP(S) iCalendar feed URL."""
    url = value.strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("URL kalender harus menggunakan http:// atau https://.")
    if any(char.isspace() for char in url):
        raise ValueError("URL kalender tidak boleh mengandung spasi.")
    return url


def mask_url(url: str) -> str:
    """Mask most URL characters for safe display."""
    if not url:
        return "Belum dikonfigurasi"
    if len(url) <= 18:
        return "••••••••"
    return f"{url[:12]}…{url[-6:]}"


def mask_secret(value: str) -> str:
    """Display only a harmless suffix of a secret."""
    if not value:
        return "Belum dikonfigurasi"
    return f"••••••••{value[-4:]}" if len(value) > 4 else "••••••••"


def load_env_file(path: str | Path) -> dict[str, str]:
    """Read simple KEY=VALUE entries without logging or exposing values."""
    env_path = Path(path)
    if not env_path.exists():
        return {}
    values: dict[str, str] = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip().strip("\"'")
    return values


def update_env_value(path: str | Path, key: str, value: str) -> None:
    """Update or append one env key while preserving all other entries."""
    env_path = Path(path)
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    replacement = f"{key}={value}"
    replaced = False
    output: list[str] = []
    for line in lines:
        if line.lstrip().startswith(f"{key}="):
            output.append(replacement)
            replaced = True
        else:
            output.append(line)
    if not replaced:
        if output and output[-1] != "":
            output.append("")
        output.append(replacement)
    env_path.write_text("\n".join(output) + "\n", encoding="utf-8")
