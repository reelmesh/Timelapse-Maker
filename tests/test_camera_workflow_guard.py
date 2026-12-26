"""Check benchmark admission with empty temporary files. No camera data or subprocesses."""
from dataclasses import replace
import sys
from types import SimpleNamespace

import pytest

from benchmarks.engine import camera_guard as guard
from timelapse_maker.resources import Memory, MIB


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    source = tmp_path / 'camera'
    source.mkdir()
    for key, value in dict(PTM_REAL_PHOTOS=str(source), PTM_TEST_RENDERER=sys.executable,
                           TIMELAPSE_RENDERER=sys.executable, TIMELAPSE_BACKEND='cpu',
                           TIMELAPSE_PREVIEW_BACKEND='cpu', GDK_BACKEND='wayland',
                           GSETTINGS_BACKEND='keyfile').items():
        monkeypatch.setenv(key, value)
    memory = Memory(0, 0, None, 2048 * MIB, 1280 * MIB, 0, True)
    monkeypatch.setattr(guard, 'read_memory', lambda: memory)
    monkeypatch.setattr(guard, 'disk_usage', lambda _: SimpleNamespace(free=guard.OUTPUT_RESERVE_BYTES))
    monkeypatch.setattr(guard, '_read_only', lambda _: True)
    return source


def test_unrequested_camera_workflow_skips_before_scanning(tmp_path, monkeypatch):
    monkeypatch.delenv('PTM_REAL_PHOTOS', raising=False)
    monkeypatch.setattr(guard, 'read_memory', lambda: pytest.fail('unexpected admission'))
    with pytest.raises(pytest.skip.Exception):
        guard.camera_sequence(tmp_path)


@pytest.mark.parametrize('change', [
    dict(cgroup_max=None), dict(cgroup_max=2048 * MIB + 1), dict(cgroup_high=None),
    dict(cgroup_high=1280 * MIB + 1), dict(swap_max=None), dict(swap_max=1), dict(oom_group=False)])
def test_camera_requires_cgroup_limits_before_scanning(fixture, tmp_path, monkeypatch, change):
    memory = replace(guard.read_memory(), **change)
    monkeypatch.setattr(guard, 'read_memory', lambda: memory)
    monkeypatch.setattr(guard, 'find_sequences', lambda _: pytest.fail('unexpected scan'))
    with pytest.raises(RuntimeError, match='guarded cgroup'):
        guard.camera_sequence(tmp_path)


@pytest.mark.parametrize('key,value,message', [
    ('TIMELAPSE_RENDERER', 'ffmpeg', 'native worker'), ('TIMELAPSE_BACKEND', 'auto', 'CPU processing'),
    ('GSETTINGS_BACKEND', 'dconf', 'keyfile'), ('GDK_BACKEND', 'x11', 'Wayland'),
    ('TIMELAPSE_PREVIEW_BACKEND', 'cuda', 'CPU previews')])
def test_camera_rejects_mixed_settings(fixture, tmp_path, monkeypatch, key, value, message):
    monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError, match=message):
        guard.camera_sequence(tmp_path, desktop=True, cpu_preview=True)


def test_camera_checks_mount_and_reserve_before_scanning(fixture, tmp_path, monkeypatch):
    monkeypatch.setattr(guard, 'find_sequences', lambda _: pytest.fail('unexpected scan'))
    with pytest.raises(RuntimeError, match='separate scratch'):
        guard.camera_sequence(fixture)
    monkeypatch.setattr(guard, '_read_only', lambda _: False)
    with pytest.raises(RuntimeError, match='read-only'):
        guard.camera_sequence(tmp_path)
    monkeypatch.setattr(guard, 'disk_usage', lambda _: SimpleNamespace(free=guard.OUTPUT_RESERVE_BYTES - 1))
    with pytest.raises(RuntimeError, match='5 GiB'):
        guard.camera_sequence(tmp_path)


def test_camera_requires_distinct_files_within_read_only_mount(fixture, tmp_path, monkeypatch):
    for i in range(1, 115):
        (fixture / f'Take{i:03}.jpg').touch()
    with pytest.raises(RuntimeError, match='115-photo'):
        guard.camera_sequence(tmp_path)
    last = fixture / 'Take115.jpg'
    outside = tmp_path / 'outside.jpg'
    outside.touch()
    last.symlink_to(outside)
    with pytest.raises(RuntimeError, match='inside'):
        guard.camera_sequence(tmp_path)
    last.unlink()
    last.hardlink_to(fixture / 'Take001.jpg')
    with pytest.raises(RuntimeError, match='distinct'):
        guard.camera_sequence(tmp_path)
    last.unlink()
    last.touch()
    assert guard.camera_sequence(tmp_path, desktop=True, cpu_preview=True).frame_count == 115
    monkeypatch.setenv('TIMELAPSE_PREVIEW_BACKEND', 'cuda')
    assert guard.camera_sequence(tmp_path, desktop=True).frame_count == 115
    monkeypatch.setattr(guard, '_read_only', lambda path: path != last)
    with pytest.raises(RuntimeError, match='inside'):
        guard.camera_sequence(tmp_path)
