"""Lock contention regressions using tiny synthetic cache bytes, without decoding."""
import fcntl
from pathlib import Path
import threading
import time

import pytest

from timelapse_maker import playback
from timelapse_maker.engine import Sequence


@pytest.fixture
def synthetic_playback(tmp_path, monkeypatch):
    frames = tuple(tmp_path / f'A{i}.png' for i in range(4))
    for frame in frames:
        frame.write_bytes(b'placeholder')
    sequence = Sequence(tmp_path, 'A', '.png', 0, 1, frames)
    monkeypatch.setattr(playback, 'CHUNK_FRAMES', 2)
    monkeypatch.setattr(playback, 'playback_cache_command',
                        lambda chunk, path, **kwargs: (path, chunk.frame_count))
    return sequence


class DummyRunner:
    def __init__(self, persistent):
        self.persistent = persistent
        self._cancelled = threading.Event()
        self.calls = 0
        self.closed = False

    def run(self, command, *args, **kwargs):
        self.calls += 1
        path, count = command
        Path(path).write_bytes(playback.HEADER.pack(b'PTMCACHE', 1, 2, 2, 2, 2, count)
                              + bytes(count * 12))
        return 0

    def cancel(self):
        self._cancelled.set()

    def close(self):
        self.cancel()
        self.closed = True


@pytest.mark.parametrize('persistent', [False, True])
def test_close_releases_session_lease_while_export_holds_decode_lock(
        synthetic_playback, tmp_path, monkeypatch, persistent):
    runner = DummyRunner(persistent)
    monkeypatch.setattr('timelapse_maker.runner.playback_runner', lambda: runner)
    cache = playback.prepare_playback(synthetic_playback, tmp_path / 'cache', runner)
    entered = threading.Event()
    original = playback.playback_cache_command
    def command(*args, **kwargs):
        entered.set()
        return original(*args, **kwargs)
    monkeypatch.setattr(playback, 'playback_cache_command', command)
    finished = threading.Event()
    failures = []
    def close():
        try:
            cache.close()
        except Exception as error:
            failures.append(error)
        finally:
            finished.set()
    playback.DECODE_LOCK.acquire()
    closer = None
    try:
        cache.read(0)
        assert entered.wait(1), 'prefetch did not reach decode lock'
        closer = threading.Thread(target=close)
        closer.start()
        assert finished.wait(1), 'close waited for the export lock'
        assert not failures
        assert runner.calls == 1, 'cancelled prefetch started decoding'
        assert cache.lease is None and not Path(cache.directory.name).exists()
        with (tmp_path / 'cache/playback/.lock').open('rb') as lease:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if persistent:
            assert runner.closed
    finally:
        playback.DECODE_LOCK.release()
        if closer is not None:
            closer.join(2)
        cache.close()


def test_already_cancelled_preparation_does_not_decode_or_keep_lock(synthetic_playback, tmp_path):
    runner = DummyRunner(False)
    runner.cancel()
    with pytest.raises(ValueError, match='cancelled'):
        playback._prepare_chunk(synthetic_playback, 0, tmp_path, runner)
    assert runner.calls == 0
    assert not list(tmp_path.glob('chunk-*'))
    assert playback.DECODE_LOCK.acquire(blocking=False)
    playback.DECODE_LOCK.release()


def test_cancellation_during_lock_acquisition_releases_lock(synthetic_playback, tmp_path, monkeypatch):
    runner = DummyRunner(False)
    released = threading.Event()
    class CancellingLock:
        def acquire(self, *, timeout):
            runner.cancel()
            return True
        def release(self):
            released.set()
    monkeypatch.setattr(playback, 'DECODE_LOCK', CancellingLock())
    with pytest.raises(ValueError, match='cancelled'):
        playback._prepare_chunk(synthetic_playback, 0, tmp_path, runner)
    assert released.is_set() and runner.calls == 0
    assert not list(tmp_path.glob('chunk-*'))


def test_interactive_decode_preempts_and_outranks_a_background_build():
    lock = playback._DecodeLock()
    build = DummyRunner(False)
    assert lock.acquire_background(build)
    got, done = threading.Event(), threading.Event()
    waiter = threading.Thread(target=lambda: (lock.acquire(), got.set(), done.wait(5), lock.release()))
    waiter.start()
    while not build._cancelled.is_set():   # the still cancels the window holding the lock
        time.sleep(0.001)
    assert lock.waiting == 1
    lock.release()
    assert not lock.acquire_background(DummyRunner(False))   # still waiting (yield) or already holding the lock
    assert got.wait(5)
    done.set()
    waiter.join()
    assert lock.acquire_background(DummyRunner(False)) and lock.background is not None
    lock.release()
    assert lock.background is None and lock.acquire(blocking=False)
    lock.release()
