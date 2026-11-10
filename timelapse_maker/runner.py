from __future__ import annotations

from collections import deque
from collections.abc import Callable
import os
import subprocess
import threading


ProgressCallback = Callable[[int, int | None], None]
LogCallback = Callable[[str], None]
STDERR_TAIL_LINES = 200


def parse_progress_line(line: str) -> tuple[str, str] | None:
    if "=" not in line:
        return None
    key, value = line.strip().split("=", 1)
    return key.strip(), value.strip()


class FFmpegRunner:
    def __init__(self) -> None:
        self.process: subprocess.Popen[str] | None = None
        self._cancelled = threading.Event()
        self._watchdog_process: subprocess.Popen[str] | None = None
        self._watchdog_lock = threading.Lock()

    def cancel(self) -> None:
        self._cancelled.set()
        process = self.process
        if process is None:
            return
        with self._watchdog_lock:
            if process.poll() is not None or self._watchdog_process is process:
                return
            self._watchdog_process = process
        process.terminate()
        try:
            threading.Thread(target=_kill_after_timeout, args=(process,), daemon=False).start()
        except RuntimeError:
            if process.poll() is None:
                process.kill()

    def run(
        self,
        command: list[str],
        total_frames: int | None = None,
        on_progress: ProgressCallback | None = None,
        on_log: LogCallback | None = None,
    ) -> int:
        if self._cancelled.is_set():
            return -15
        command = _with_progress(command)
        creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            creationflags=creation_flags,
        )
        if self._cancelled.is_set():
            self.cancel()

        assert self.process.stdout is not None
        stderr_lines: deque[str] = deque(maxlen=STDERR_TAIL_LINES)
        stderr_thread = threading.Thread(target=_drain, args=(self.process.stderr, stderr_lines), daemon=True)
        stderr_thread.start()

        for line in self.process.stdout:
            parsed = parse_progress_line(line)
            if parsed is None:
                continue
            key, value = parsed
            if key == "frame" and value.isdigit() and on_progress:
                on_progress(int(value), total_frames)
            elif key == "progress" and value == "end" and on_progress and total_frames:
                on_progress(total_frames, total_frames)
            if self._cancelled.is_set():
                break

        if self._cancelled.is_set() and self.process.poll() is None:
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()

        return_code = self.process.wait()
        stderr_thread.join(timeout=1)
        stderr = "".join(stderr_lines)
        if stderr.strip() and (return_code != 0 or on_log):
            if on_log:
                on_log(stderr.strip())
        return return_code


def _with_progress(command: list[str]) -> list[str]:
    try:
        index = command.index("-i")
    except ValueError:
        return [command[0], "-progress", "pipe:1", *command[1:]]
    return [*command[:index], "-progress", "pipe:1", *command[index:]]


def _drain(stream: object, lines: deque[str]) -> None:
    if stream is None:
        return
    for line in stream:
        lines.append(line)


def _kill_after_timeout(process: subprocess.Popen[str]) -> None:
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
