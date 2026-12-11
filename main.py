"""Launch SmartPlaner."""

import os
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QSurfaceFormat
from PyQt6.QtWidgets import QApplication

from app.config import load_env_file, normalize_secret
from app.ui.main_window import build_application


def _load_local_env(env_path: Path | None = None) -> None:
    """Load simple KEY=VALUE entries without exposing secrets in the repository."""
    for key, value in load_env_file(env_path or Path(__file__).parent / ".env").items():
        # A variable that Windows or the IDE exported as blank would otherwise hide
        # the stored value, and the settings field would open empty every launch.
        if os.environ.get(key):
            continue
        os.environ[key] = normalize_secret(value) if "KEY" in key else value


def main() -> int:
    _load_local_env()
    # Configure desktop OpenGL and double buffering with VSync before QApplication initialization
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseDesktopOpenGL)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    surface_format = QSurfaceFormat()
    surface_format.setSwapBehavior(QSurfaceFormat.SwapBehavior.DoubleBuffer)
    surface_format.setSwapInterval(1)
    QSurfaceFormat.setDefaultFormat(surface_format)

    data_dir = Path(__file__).parent / "data"
    data_dir.mkdir(exist_ok=True)
    application, window = build_application(data_dir / "smartplaner.sqlite3")
    window.show()
    return application.exec()


if __name__ == "__main__":
        raise SystemExit(main())
