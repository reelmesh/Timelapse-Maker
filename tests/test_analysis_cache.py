"""Persistence of raw exposure and motion measurements, using a synthetic analysis writer."""
from dataclasses import replace
import os
import shutil
import threading

import pytest

from timelapse_maker import analysis_cache
from timelapse_maker.deflicker import CHANNELS, HEADER, SAMPLE, run_analysis
from timelapse_maker.engine import RenderSettings, Sequence
from timelapse_maker.resources import disk_budgets
from timelapse_maker.stabilize import MOTION


class Writer:
    def __init__(self, path):
        self.analysis_cache = path
        self._cancelled = threading.Event()
        self.calls = 0

    def run(self, command, frames, **kwargs):
        self.calls += 1
        for path, magic, stride in self.outputs:
            path.write_bytes(HEADER.pack(magic, frames, stride) + bytes([self.calls]) * (frames * stride))
        return 0


def _fixture(tmp_path):
    usage = shutil.disk_usage(tmp_path)
    if disk_budgets(usage.free, usage.total)[1] < 1024:
        pytest.skip('Cache storage reserve leaves no space for the synthetic cache.')
    frames = tuple(tmp_path / f'A{n:02}.jpg' for n in range(5))
    for frame in frames:
        frame.write_bytes(b'photo')
    return Sequence(tmp_path, 'A', '.jpg', 0, 2, frames), Writer(tmp_path / 'measurements')


def _pass(sequence, runner, settings=RenderSettings(), *, motion=False, channels=False, x=0):
    directory = sequence.directory
    outputs = [(directory / 'values', b'PTMMOTN1', MOTION.size)] if motion else [
        (directory / 'values', b'PTMLUMA1', SAMPLE.size)]
    if channels:
        outputs.append((directory / 'rgb', b'PTMRGB01', CHANNELS.size))
    runner.outputs = outputs
    command = ['--analyze-motion' if motion else '--analyze-luminance', '--crop-x', str(x),
               '--crop-y', '0', '--crop-width', '128', '--crop-height', '128']
    run_analysis(sequence, settings, runner, command, outputs)
    data = [path.read_bytes() for path, *_ in outputs]
    for path, *_ in outputs:
        path.unlink()
    return data


@pytest.mark.parametrize('motion', [True, False])
def test_measurements_survive_crop_resize_rename_and_fitting_but_not_trim_region_or_source(tmp_path, motion):
    sequence, writer = _fixture(tmp_path)
    first = _pass(sequence, writer, motion=motion)
    assert writer.calls == 1
    other = Writer(writer.analysis_cache)
    changed = replace(RenderSettings(), crop_enabled=True, crop_width=32, crop_height=32, output_basename='renamed',
                      scale='1080p', deflicker_window=7)
    assert _pass(sequence, other, changed, motion=motion) == first
    assert other.calls == 0
    _pass(sequence, other, changed, motion=motion, x=4)
    _pass(sequence, other, replace(changed, trim_start=1), motion=motion)
    assert other.calls == 2
    frame = sequence.frames[1]
    original = frame.stat()
    stage = tmp_path / 'changed'
    stage.write_bytes(b'other')
    os.utime(stage, ns=(original.st_atime_ns, original.st_mtime_ns))
    stage.replace(frame)
    _pass(sequence, other, motion=motion)
    assert other.calls == 3


@pytest.mark.parametrize("motion", [False, True])
def test_preview_reuses_the_measurement_published_while_waiting_for_the_decoder(tmp_path, monkeypatch, motion):
    from concurrent.futures import ThreadPoolExecutor
    sequence, editor = _fixture(tmp_path)
    preview = Writer(editor.analysis_cache)
    other = tmp_path / 'preview'
    other.mkdir()
    started, waiting = threading.Event(), threading.Event()
    run, restore = editor.run, analysis_cache.restore

    def measure(*args, **kwargs):
        started.set()
        assert waiting.wait(5)
        return run(*args, **kwargs)

    def lookup(cache, outputs, *args):
        hit = restore(cache, outputs, *args)
        if outputs[0][0].parent == other and not hit:
            waiting.set()
        return hit

    monkeypatch.setattr(editor, 'run', measure)
    monkeypatch.setattr(analysis_cache, 'restore', lookup)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(_pass, sequence, editor, motion=motion)
        assert started.wait(5)
        # Both views use identical photographs but own separate scratch files.
        result = _pass(replace(sequence, directory=other), preview, motion=motion)
        assert result == first.result() and editor.calls == 1 and preview.calls == 0


def test_channels_corruption_force_refresh_and_software_versions(tmp_path, monkeypatch):
    sequence, writer = _fixture(tmp_path)
    first = _pass(sequence, writer, channels=True)
    assert _pass(sequence, writer, channels=True) == first and writer.calls == 1
    entry, = writer.analysis_cache.iterdir()
    payload = entry.read_bytes()
    entry.write_bytes(payload[:-1] + bytes([payload[-1] ^ 1]))
    restored = _pass(sequence, writer, channels=True)
    assert writer.calls == 2 and restored != first
    writer.refresh_analysis = True
    forced = _pass(sequence, writer, channels=True)
    writer.refresh_analysis = False
    assert _pass(sequence, writer, channels=True) == forced and writer.calls == 3
    _pass(sequence, writer)
    _pass(sequence, writer, motion=True)
    assert writer.calls == 5
    monkeypatch.setattr(analysis_cache, '_VERSION', 2)
    _pass(sequence, writer, channels=True)
    assert writer.calls == 6


def test_disabled_and_redirected_analysis_caches_are_ignored(tmp_path):
    sequence, runner = _fixture(tmp_path)
    original = tmp_path / 'photos'
    original.mkdir()
    runner.analysis_cache.symlink_to(original, target_is_directory=True)
    _pass(sequence, runner)
    assert not list(original.iterdir())
    del runner.analysis_cache
    _pass(sequence, runner)
    assert runner.calls == 2
