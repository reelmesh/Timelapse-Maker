from __future__ import annotations

import io
import subprocess
import threading
import time

import pytest

from timelapse_maker.runner import FFmpegRunner, _with_progress, parse_progress_line


def test_parse_frame_progress() -> None:
    assert parse_progress_line("frame=42\n") == ("frame", "42")


def test_parse_progress_end() -> None:
    assert parse_progress_line("progress=end\n") == ("progress", "end")


def test_ignores_non_progress_line() -> None:
    assert parse_progress_line("hello") is None


def test_progress_option_inserted_before_input() -> None:
    assert _with_progress(["ffmpeg", "-y", "-i", "in", "out"]) == ["ffmpeg", "-y", "-progress", "pipe:1", "-i", "in", "out"]


def test_runner_reports_progress_and_end(monkeypatch) -> None:
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess("frame=5\nprogress=end\n"))
    updates = []

    code = FFmpegRunner().run(["ffmpeg", "-i", "in", "out"], 10, lambda frame, total: updates.append((frame, total)))

    assert code == 0
    assert updates == [(5, 10), (10, 10)]


def test_runner_reports_non_zero_stderr(monkeypatch) -> None:
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess("", stderr="bad codec\n", returncode=1))
    logs = []

    code = FFmpegRunner().run(["ffmpeg", "-i", "in", "out"], on_log=logs.append)

    assert code == 1
    assert logs == ["bad codec"]


def test_runner_keeps_only_stderr_tail(monkeypatch) -> None:
    stderr = "".join(f"line {index}\n" for index in range(500))
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess("", stderr=stderr, returncode=1))
    logs = []

    FFmpegRunner().run(["ffmpeg", "-i", "in", "out"], on_log=logs.append)

    assert logs[0].splitlines() == [f"line {index}" for index in range(300, 500)]


def test_runner_cancels_process(monkeypatch) -> None:
    fake = BlockingProcess()
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: fake)
    runner = FFmpegRunner()
    thread = threading.Thread(target=lambda: runner.run(["ffmpeg", "-i", "in", "out"]))
    thread.start()

    time.sleep(0.01)
    runner.cancel()
    thread.join(timeout=1)

    assert fake.terminated
    assert not thread.is_alive()


def test_runner_cancelled_before_start_never_spawns_ffmpeg(monkeypatch) -> None:
    runner = FFmpegRunner()
    runner.cancel()
    monkeypatch.setattr(subprocess, "Popen", lambda *_args, **_kwargs: pytest.fail("FFmpeg should not start"))

    assert runner.run(["ffmpeg", "-i", "in", "out"]) == -15


def test_runner_cancelled_while_ffmpeg_starts_terminates_it(monkeypatch) -> None:
    runner = FFmpegRunner()
    process = BlockingProcess()

    def start_process(*_args, **_kwargs):
        runner.cancel()
        return process

    monkeypatch.setattr(subprocess, "Popen", start_process)

    assert runner.run(["ffmpeg", "-i", "in", "out"]) == -15
    assert process.terminated


def test_runner_cancel_watchdog_kills_once_when_terminate_stalls() -> None:
    runner = FFmpegRunner()
    process = StubbornProcess()
    runner.process = process

    runner.cancel()
    assert process.waiting.wait(1)
    runner.cancel()
    process.release.set()

    assert process.killed.wait(1)
    assert process.terminate_calls == 1


class FakeProcess:
    def __init__(self, stdout: str, stderr: str = "", returncode: int = 0) -> None:
        self.stdout = io.StringIO(stdout)
        self.stderr = io.StringIO(stderr)
        self.returncode = returncode

    def poll(self) -> int:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def terminate(self) -> None:
        self.returncode = -15

    def kill(self) -> None:
        self.returncode = -9


class BlockingProcess:
    def __init__(self) -> None:
        self.stdout = BlockingStdout()
        self.stderr = io.StringIO("")
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        deadline = time.time() + (timeout or 1)
        while self.returncode is None and time.time() < deadline:
            time.sleep(0.001)
        if self.returncode is None:
            raise subprocess.TimeoutExpired("ffmpeg", timeout)
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15
        self.stdout.stop()

    def kill(self) -> None:
        self.returncode = -9
        self.stdout.stop()


class BlockingStdout:
    def __init__(self) -> None:
        self._stopped = threading.Event()

    def __iter__(self):
        return self

    def __next__(self) -> str:
        if self._stopped.wait(0.01):
            raise StopIteration
        return "frame=1\n"

    def stop(self) -> None:
        self._stopped.set()


class StubbornProcess:
    def __init__(self) -> None:
        self.returncode = None
        self.terminate_calls = 0
        self.waiting = threading.Event()
        self.release = threading.Event()
        self.killed = threading.Event()

    def poll(self):
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        self.waiting.set()
        self.release.wait(1)
        if self.returncode is None:
            raise subprocess.TimeoutExpired("ffmpeg", timeout)
        return self.returncode

    def terminate(self) -> None:
        self.terminate_calls += 1

    def kill(self) -> None:
        self.returncode = -9
        self.killed.set()
