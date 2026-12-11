"""Own the lifecycle of a background `ollama serve` process.

SmartPlaner starts the server only when an AI feature is used, and stops it
again once the chat has been idle long enough, so no model sits in memory and
no console window or tray icon appears. A server the user started themselves is
never adopted or killed: the app refuses to run against it and says why.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

DEFAULT_IDLE_MINUTES = 5
READY_TIMEOUT_SECONDS = 25.0
PROBE_TIMEOUT_SECONDS = 2.0
POLL_INTERVAL_SECONDS = 0.5
STOP_TIMEOUT_SECONDS = 5.0

FOREIGN_SERVER_MESSAGE = (
    "Server Ollama lain sedang berjalan. Hentikan dulu (tutup Ollama di tray atau "
    "matikan 'ollama serve') supaya SmartPlaner bisa mengatur siklus hidupnya."
)


class ServerStartupError(RuntimeError):
    """Safe message explaining why the local server could not be used."""

    def __init__(self, message: str, category: str = "unknown") -> None:
        super().__init__(message)
        self.category = category


def find_ollama_executable() -> str | None:
    """Locate ollama.exe, preferring the per-user install over a PATH lookup."""
    local_app_data = os.getenv("LOCALAPPDATA")
    if local_app_data:
        candidate = Path(local_app_data) / "Programs" / "Ollama" / "ollama.exe"
        if candidate.exists():
            return str(candidate)
    return shutil.which("ollama")


def windowless_console() -> tuple[int, Any]:
    """Options that keep a child process, and its children, off the screen.

    CREATE_NO_WINDOW rather than DETACHED_PROCESS: a detached child has no console
    at all, so every `llama-server.exe` it later spawns allocates its own and
    flashes on screen.
    """
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    startupinfo = None
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
    return flags, startupinfo


def kill_process_tree(pid: int) -> bool:
    """Kill a spawned server *and* the runners it loaded models into.

    TerminateProcess only reaches `ollama serve`, so a `llama-server.exe` holding
    several gigabytes of VRAM is orphaned and nothing will ever clean it up.
    Returns False where taskkill is unavailable, so the caller can fall back to
    terminating the child it started.
    """
    if os.name != "nt":
        return False
    flags, startupinfo = windowless_console()
    try:
        result = subprocess.run(
            ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            startupinfo=startupinfo,
            timeout=STOP_TIMEOUT_SECONDS,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


class OllamaServer:
    """Start, watch and stop the `ollama serve` child process."""

    def __init__(
        self,
        base_url: str,
        exe_path: str | None = None,
        popen_factory: Callable[..., Any] = subprocess.Popen,
        probe: Callable[[str], bool] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        ready_timeout: float = READY_TIMEOUT_SECONDS,
        log_path: str | Path | None = None,
        tree_kill: Callable[[int], bool] = kill_process_tree,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.exe_path = exe_path if exe_path and Path(exe_path).exists() else find_ollama_executable()
        self.popen_factory = popen_factory
        self.probe = probe or self._probe
        self.sleep_fn = sleep_fn
        self.ready_timeout = ready_timeout
        self.log_path = Path(log_path) if log_path else None
        self.tree_kill = tree_kill
        self._process: Any | None = None

    @property
    def owned(self) -> bool:
        """True while this instance is the one that started the server."""
        return self._process is not None and self._process.poll() is None

    def is_responding(self) -> bool:
        return bool(self.probe(self.base_url))

    def ensure_running(self) -> None:
        """Bring the server up, or raise with a message safe to show in the chat."""
        if self.is_responding():
            if not self.owned:
                raise ServerStartupError(FOREIGN_SERVER_MESSAGE, "foreign")
            return
        if self._process is not None and self._process.poll() is not None:
            self._process = None
        if not self.owned:
            if not self.exe_path:
                raise ServerStartupError(
                    "ollama.exe tidak ditemukan. Pasang Ollama, atau isi alamat server manual "
                    "jika kamu menjalankannya sendiri.",
                    "missing",
                )
            self._spawn()
        # A live child that has not answered yet is still booting: wait, never spawn a second one.
        for _ in range(max(1, int(self.ready_timeout / POLL_INTERVAL_SECONDS))):
            if self.is_responding():
                return
            if self._process is not None and self._process.poll() is not None:
                break
            self.sleep_fn(POLL_INTERVAL_SECONDS)
        self.stop()
        raise ServerStartupError(
            "Server Ollama gagal dinyalakan. Coba jalankan 'ollama serve' sekali manual "
            "untuk melihat errornya.",
            "startup",
        )

    def stop(self) -> None:
        """Terminate the process this instance started, plus everything under it."""
        process, self._process = self._process, None
        if process is None or process.poll() is not None:
            return
        if not self.tree_kill(process.pid):
            process.terminate()
        for _ in range(int(STOP_TIMEOUT_SECONDS / 0.25)):
            if process.poll() is not None:
                return
            self.sleep_fn(0.25)
        process.kill()

    def _spawn(self) -> None:
        stdout: Any = subprocess.DEVNULL
        handle = None
        if self.log_path is not None:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                handle = self.log_path.open("wb")
                stdout = handle
            except OSError:
                handle = None
                stdout = subprocess.DEVNULL
        flags, startupinfo = windowless_console()
        try:
            self._process = self.popen_factory(
                [self.exe_path, "serve"],
                stdout=stdout,
                stderr=subprocess.STDOUT,
                creationflags=flags,
                startupinfo=startupinfo,
            )
        except OSError as error:
            raise ServerStartupError(
                "Server Ollama gagal dinyalakan. Coba jalankan 'ollama serve' sekali manual "
                "untuk melihat errornya.",
                "startup",
            ) from error
        finally:
            if handle is not None:
                handle.close()

    @staticmethod
    def _probe(base_url: str) -> bool:
        try:
            with httpx.Client(trust_env=False) as client:
                return client.get(
                    f"{base_url}/api/version", timeout=PROBE_TIMEOUT_SECONDS
                ).status_code == 200
        except httpx.HTTPError:
            return False
