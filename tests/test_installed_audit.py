"""Small audit smoke checks against /app, run only by the guarded installed gate."""
from dataclasses import replace
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_INSTALLED_CHECK'), reason='installed qualification only')


@pytest.fixture(autouse=True)
def installed_modules():
    from timelapse_maker import _scratch, _storage, automation, cli, engine, operations, presets, project
    for module in (_scratch, _storage, automation, cli, engine, operations, presets, project):
        assert Path(module.__file__).is_relative_to('/app/'), module.__file__
    assert cli.preview_target is operations.preview_target
    assert automation.preview_target is operations.preview_target
    assert importlib.util.find_spec('timelapse_maker.proxy') is None


def test_installed_atomic_save_recovery_and_stale_guard(tmp_path):
    from timelapse_maker.operations import ConflictError, ProjectSession
    from timelapse_maker.project import load_project, save_project
    session = ProjectSession()
    path = tmp_path / 'audit.tlmaker'
    session.save(path)
    path.chmod(0o640)
    session.commit(replace(session.current, output_folder=str(tmp_path / 'output')))
    session.save()
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert load_project(path) == session.current
    path.unlink()
    session.save()
    assert load_project(path) == session.current
    save_project(replace(session.current, output_folder='external writer'), path)
    external = path.read_bytes()
    with pytest.raises(ConflictError, match='changed on disk'):
        session.save(overwrite=True)
    assert path.read_bytes() == external
    forbidden = tmp_path / 'video.mp4'; forbidden.write_bytes(b'existing video')
    with pytest.raises(ValueError, match='tlmaker'):
        session.save(forbidden, overwrite=True)
    assert forbidden.read_bytes() == b'existing video'
    env = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}
    result = subprocess.run(['/app/bin/timelapse-maker', 'inspect', str(path), '--json'],
                            cwd='/tmp', env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert 'external writer' in result.stdout


def test_installed_preset_import_and_frame_admission(tmp_path, monkeypatch):
    from timelapse_maker import crop_presets, presets
    from timelapse_maker.automation import AutomationService
    from timelapse_maker.engine import find_sequences
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    legacy = tmp_path / 'timelapse_presets'; legacy.mkdir()
    (legacy / 'Valid.json').write_text('{"crf":17}')
    (legacy / 'Bad encoding.json').write_bytes(b'\xff')
    (legacy / 'Bad (name).json').write_text('{}')
    presets.import_legacy_presets(tmp_path)
    assert [entry['name'] for entry in presets.list_export_presets()] == ['Valid']
    assert presets.load_export_preset('Valid').crf == 17
    monkeypatch.setenv('XDG_CONFIG_HOME', '')
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    assert crop_presets.crop_preset_dir() == tmp_path / 'home/.config/timelapse-maker/crop-presets'
    source = tmp_path / 'photos'; source.mkdir()
    (source / 'IMG_20231105123045.jpg').write_bytes(b'scan fixture; never decoded')
    with pytest.raises(ValueError, match='maximum 2147483647'):
        find_sequences(source)
    service = AutomationService([tmp_path], [tmp_path], tmp_path / 'cache')
    try:
        with pytest.raises(ValueError, match='maximum 2147483647'):
            service.call('project_create', {'input_folder': str(source)})
        assert not service.sessions
    finally:
        service.close()
    env = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}
    result = subprocess.run(['/app/bin/timelapse-maker', 'scan', str(source), '--json'],
                            cwd='/tmp', env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 1, result.stderr
    assert 'maximum 2147483647' in json.loads(result.stdout)['error']['message']
