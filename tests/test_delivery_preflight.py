from dataclasses import replace
from types import SimpleNamespace

import pytest

from timelapse_maker import _storage, rendering
from test_rendering import Runner, snapshot, native_command


@pytest.mark.parametrize('combined', [False, True])
@pytest.mark.parametrize('failure', ['space', 'write'])
def test_output_admission_fails_before_native_or_analysis(snapshot, tmp_path, monkeypatch, combined, failure):
    project, sequences = snapshot
    project = replace(project, combine_sequences=combined)
    destination = tmp_path / 'out'; destination.mkdir()
    paths = rendering.planned_outputs(project, sequences, destination)
    for path in paths:
        path.write_bytes(b'previous export')
    if failure == 'space':
        monkeypatch.setattr(_storage.shutil, 'disk_usage', lambda _: SimpleNamespace(free=_storage.OUTPUT_RESERVE_BYTES - 1))
    else:
        def denied(**kwargs):
            raise PermissionError('destination read only')
        monkeypatch.setattr(_storage, 'NamedTemporaryFile', denied)
    runner = Runner()
    result = rendering.render_project(project, sequences, destination, runner, tmp_path / 'cache', overwrite=True, validate_only=True)
    assert not result.success and not runner.commands and not result.completed
    assert ('5 GiB' if failure == 'space' else 'read only') in result.message
    assert all(path.read_bytes() == b'previous export' for path in paths)
    assert not list(destination.glob('.ptm-write-check-*'))


def test_separate_rechecks_reserve_after_preflight(snapshot, tmp_path, monkeypatch):
    project, sequences = snapshot
    monkeypatch.setattr(rendering, 'native_command', native_command)
    calls = iter([_storage.OUTPUT_RESERVE_BYTES, 0])
    monkeypatch.setattr(_storage.shutil, 'disk_usage', lambda _: SimpleNamespace(free=next(calls)))
    runner = Runner()
    result = rendering.render_project(project, sequences, tmp_path / 'out', runner, tmp_path / 'cache')
    assert not result.success and '5 GiB' in result.message and not result.completed
    assert runner.commands and all('--preflight' in command for command in runner.commands)


def test_storage_write_probe_cleans_up_and_does_not_touch_files(tmp_path):
    previous = tmp_path / 'existing.mov'; previous.write_bytes(b'keep')
    _storage.check_output_storage(tmp_path)
    assert list(tmp_path.iterdir()) == [previous] and previous.read_bytes() == b'keep'
