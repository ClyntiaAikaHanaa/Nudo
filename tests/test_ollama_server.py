"""Unit tests for the background `ollama serve` lifecycle owner."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable

import pytest

from app.ai.ollama_service import (
    FOREIGN_SERVER_MESSAGE,
    OllamaServer,
    ServerStartupError,
    kill_process_tree,
)

EXE = "C:/fake/ollama.exe"


class FakeProcess:
    """Stands in for subprocess.Popen's return value."""

    def __init__(self, exit_code: int | None = None) -> None:
        self.pid = 4242
        self.exit_code = exit_code
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self.exit_code

    def terminate(self) -> None:
        self.terminated = True
        self.exit_code = 0

    def kill(self) -> None:
        self.killed = True
        self.exit_code = -9


def build_server(
    *,
    responding: list[bool],
    process: FakeProcess | None = None,
    spawn_error=None,
    tree_kill: Callable[[int], bool] = lambda pid: False,
):
    """Server with the two outside worlds - the process table and the HTTP probe - faked.

    The probe returns the answers in order and keeps repeating the last one, and the
    injected clock makes waiting free for the test but real for the application. The
    tree killer defaults to "unavailable", which is how a non-Windows host behaves.
    """
    spawned: list[list] = []
    sleeps: list[float] = []
    answers = list(responding)

    def probe(_base_url: str) -> bool:
        return answers.pop(0) if len(answers) > 1 else answers[0]

    def popen_factory(command, **kwargs):
        spawned.append(command)
        if spawn_error is not None:
            raise spawn_error
        return process

    server = OllamaServer(
        "http://127.0.0.1:11434",
        popen_factory=popen_factory,
        probe=probe,
        sleep_fn=lambda seconds: sleeps.append(seconds),
        ready_timeout=2.0,
        tree_kill=tree_kill,
    )
    server.exe_path = EXE
    return server, spawned, sleeps


def test_a_cold_start_spawns_headless_serve_and_waits_for_the_probe():
    process = FakeProcess()
    server, spawned, sleeps = build_server(responding=[False, False, True], process=process)

    server.ensure_running()

    assert spawned == [[EXE, "serve"]]
    assert sleeps == [0.5]
    assert server.owned is True

    server.stop()

    assert process.terminated is True
    assert server.owned is False


def test_a_server_we_already_brought_up_is_reused_without_a_second_process():
    process = FakeProcess()
    server, spawned, _ = build_server(responding=[False, True], process=process)
    server.ensure_running()

    server.ensure_running()

    assert spawned == [[EXE, "serve"]]
    assert server.owned is True


def test_someone_elses_server_is_refused_not_adopted():
    server, spawned, _ = build_server(responding=[True], process=FakeProcess())

    with pytest.raises(ServerStartupError) as caught:
        server.ensure_running()

    assert caught.value.category == "foreign"
    assert FOREIGN_SERVER_MESSAGE in str(caught.value)
    assert spawned == []
    assert server.owned is False


def test_a_missing_executable_says_so_instead_of_spawning_anything():
    server, spawned, _ = build_server(responding=[False])
    server.exe_path = None

    with pytest.raises(ServerStartupError) as caught:
        server.ensure_running()

    assert caught.value.category == "missing"
    assert spawned == []


def test_a_child_that_dies_while_booting_is_reported_and_not_left_owned():
    process = FakeProcess()
    process.exit_code = 1
    server, _, _ = build_server(responding=[False], process=process)

    with pytest.raises(ServerStartupError) as caught:
        server.ensure_running()

    assert caught.value.category == "startup"
    assert server.owned is False


def test_a_server_that_never_answers_is_killed_instead_of_left_running():
    process = FakeProcess()
    process.terminate = lambda: None
    server, _, _ = build_server(responding=[False], process=process)

    with pytest.raises(ServerStartupError) as caught:
        server.ensure_running()

    assert caught.value.category == "startup"
    assert process.killed is True


def test_stop_only_touches_the_process_this_server_started():
    process = FakeProcess()
    server, _, _ = build_server(responding=[False, True], process=process)
    server.ensure_running()

    neighbour = OllamaServer("http://127.0.0.1:11434")
    neighbour.stop()

    assert process.terminated is False
    assert neighbour.owned is False

    server.stop()

    assert process.terminated is True
    assert server.owned is False


def test_stopping_kills_the_runner_that_holds_the_loaded_model():
    """terminate() alone leaves llama-server.exe behind holding several GB of VRAM."""
    process = FakeProcess()
    killed: list[int] = []

    def tree_kill(pid: int) -> bool:
        killed.append(pid)
        return True

    server, _, _ = build_server(
        responding=[False, True], process=process, tree_kill=tree_kill
    )
    server.ensure_running()

    server.stop()

    assert killed == [process.pid]
    assert process.terminated is False
    assert server.owned is False


def test_a_host_without_taskkill_still_terminates_its_own_child():
    process = FakeProcess()
    server, _, _ = build_server(responding=[False, True], process=process)
    server.ensure_running()

    server.stop()

    assert process.terminated is True


@pytest.mark.skipif(os.name != "nt", reason="taskkill is a Windows tool")
def test_the_tree_kill_sweeps_every_descendant_without_showing_a_window(monkeypatch):
    captured: dict = {}

    class Result:
        returncode = 0

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured.update(kwargs)
        return Result()

    monkeypatch.setattr("app.ai.ollama_service.subprocess.run", fake_run)

    assert kill_process_tree(4242) is True

    assert captured["command"] == ["taskkill", "/PID", "4242", "/T", "/F"]
    assert captured["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert captured["startupinfo"].wShowWindow == subprocess.SW_HIDE


@pytest.mark.skipif(os.name != "nt", reason="taskkill is a Windows tool")
def test_a_taskkill_that_reports_failure_defers_to_the_plain_terminate(monkeypatch):
    class Result:
        returncode = 1

    monkeypatch.setattr("app.ai.ollama_service.subprocess.run", lambda command, **kwargs: Result())

    assert kill_process_tree(4242) is False


def test_a_refused_spawn_becomes_a_chat_safe_error():
    server, _, _ = build_server(responding=[False], spawn_error=OSError("access denied"))

    with pytest.raises(ServerStartupError) as caught:
        server.ensure_running()

    assert caught.value.category == "startup"


@pytest.mark.skipif(os.name != "nt", reason="the console flags are a Windows concern")
def test_the_child_is_spawned_with_a_hidden_console_so_nothing_flashes():
    """DETACHED_PROCESS made every llama-server.exe allocate its own window."""
    captured: dict = {}

    def popen_factory(command, **kwargs):
        captured["command"] = command
        captured.update(kwargs)
        return FakeProcess()

    server = OllamaServer(
        "http://127.0.0.1:11434",
        popen_factory=popen_factory,
        probe=lambda _url: False,
        sleep_fn=lambda _seconds: None,
        ready_timeout=0.5,
    )
    server.exe_path = EXE

    with pytest.raises(ServerStartupError):
        server.ensure_running()

    flags = captured["creationflags"]
    assert flags & subprocess.CREATE_NO_WINDOW
    assert not flags & subprocess.DETACHED_PROCESS
    assert captured["startupinfo"].wShowWindow == subprocess.SW_HIDE
