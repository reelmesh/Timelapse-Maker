"""Paused proof reuse and cancellation with synthetic bytes and an isolated decoder lock."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import count
import threading
from types import SimpleNamespace

import pytest

from timelapse_maker import playback, resources
from timelapse_maker.engine import Sequence
from test_analysis_cache import Writer, _pass


def test_cancelled_analysis_leaves_decoder_queue_before_current_owner_finishes(tmp_path, monkeypatch):
    photo = tmp_path / 'A001.jpg'
    photo.write_bytes(b'photo')
    sequence = Sequence(tmp_path, 'A', '.jpg', 1, 3, (photo,))
    viewer = Writer(None)
    lock = playback._DecodeLock()
    monkeypatch.setattr(playback, 'DECODE_LOCK', lock)
    entered, acquire = threading.Event(), lock.acquire

    def waiting(*args, **kwargs):
        entered.set()
        return acquire(*args, **kwargs)

    assert lock.acquire()  # A separate editor is already analysing this sequence.
    monkeypatch.setattr(lock, 'acquire', waiting)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            request = pool.submit(_pass, sequence, viewer)
            assert entered.wait(3)
            viewer._cancelled.set()
            with pytest.raises(ValueError, match='cancelled'):
                request.result(timeout=2)
            assert lock.locked() and lock.waiting == 0
            assert viewer.calls == 0 and not (tmp_path / 'values').exists()
        finally:
            lock.release()


@pytest.fixture
def shared_frames(monkeypatch):
    pytest.importorskip('gi')
    from timelapse_maker import app

    class Viewer:
        _playing = False
        _preview_size = (4592, 2584)
        _remember_finished = app.MainWindow._remember_finished
        _release_finished_ram = app.MainWindow._release_finished_ram

    timers, ids = {}, count(1)

    def timeout(seconds, callback):
        assert seconds == 180
        key = next(ids)
        timers[key] = callback
        return key

    ram = SimpleNamespace(frames=OrderedDict(), bytes=0, cap=64, timer=None)
    memory = resources.Memory(32 * resources.GIB, 24 * resources.GIB, 0, None, None, None, False)
    profile = resources.profile({}, cpus=4)
    monkeypatch.setattr(resources, 'read_memory', lambda: memory)
    monkeypatch.setattr(resources, 'profile', lambda: profile)
    monkeypatch.setattr(app, '_FINISHED_RAM', ram)
    monkeypatch.setattr(app, 'GLib', SimpleNamespace(timeout_add_seconds=timeout, source_remove=timers.pop,
                                                    SOURCE_REMOVE=False))
    return Viewer, ram, timers, memory


def test_shared_proofs_have_one_expiry_across_windows_and_manual_release(shared_frames):
    from timelapse_maker.proof import ProofPixels
    Viewer, ram, timers, _ = shared_frames
    first, second = Viewer(), Viewer()
    pixels = ProofPixels('revision', ((1, 1, b'PNG'),))
    first._remember_finished(('proof', 1), pixels)
    original = ram.timer
    second._remember_finished(('proof', 2), pixels)
    assert ram.bytes == 6 and ram.timer != original and list(timers) == [ram.timer]
    assert getattr(timers[ram.timer], '__self__', None) is None
    first._release_finished_ram()
    assert not timers and not ram.frames and not ram.bytes and ram.timer is None
    second._remember_finished(('proof', 1), pixels)
    assert timers.pop(ram.timer)() is False
    assert not ram.frames and not ram.bytes and ram.timer is None


@pytest.mark.parametrize('reason', ['pressure', 'low-reserve', 'unknown'])
def test_new_proofs_do_not_repopulate_ram_when_background_effects_are_absent(shared_frames, monkeypatch, reason):
    from timelapse_maker.proof import ProofPixels
    Viewer, ram, timers, memory = shared_frames
    viewer = Viewer()
    pixels = ProofPixels('revision', ((1, 1, b'PNG'),))
    viewer._remember_finished(('proof', 1), pixels)
    assert ram.bytes == 3 and timers

    def read_memory():
        if reason == 'unknown':
            raise OSError('Memory probe unavailable')
        if reason == 'low-reserve':
            return replace(memory, available=resources.GIB)
        return replace(memory, pressure=resources.PRESSURE_LIMIT + 1)

    monkeypatch.setattr(resources, 'read_memory', read_memory)
    viewer._remember_finished(('proof', 2), pixels)
    assert not timers and not ram.frames and not ram.bytes and ram.timer is None
