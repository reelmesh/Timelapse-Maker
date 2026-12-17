"""Legacy import uses the same validation/locking rules as the preset library."""
import json
from pathlib import Path

from timelapse_maker import crop_presets, presets
from timelapse_maker.engine import RenderSettings


def test_legacy_import_skips_invalid_sources_and_preserves_existing(tmp_path, monkeypatch):
    legacy = tmp_path / 'timelapse_presets'; legacy.mkdir()
    target = tmp_path / 'library'
    monkeypatch.setattr(presets, 'preset_dir', lambda: target)
    saved = presets.save_export_preset('Saved', RenderSettings(crf=17))
    original = saved.read_bytes()
    for name, contents in {
        'Healthy': b'{"codec_id":"h265_mp4"}',
        '4K (fast)': b'{}',
        'Bad encoding': b'\xff',
        'Too large': b' ' * (presets.MAX_PRESET_BYTES + 1),
        'Bad JSON': b'[]',
        'Saved': b'{"crf":30}',
        'saved': b'{"crf":31}',
        'ProRes master': b'{}',
    }.items():
        (legacy / (name + '.json')).write_bytes(contents)
    (legacy / 'Linked.json').symlink_to(legacy / 'Healthy.json')
    presets.import_legacy_presets(tmp_path)
    assert [row['name'] for row in presets.list_export_presets()] == ['Healthy', 'Saved']
    assert saved.read_bytes() == original
    assert presets.load_export_preset('Healthy').codec_id == 'h265_mp4'
    presets.import_legacy_presets(tmp_path)
    assert saved.read_bytes() == original


def test_empty_xdg_config_uses_home_without_creating_library(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', '')
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.chdir(tmp_path)
    expected = tmp_path / 'home' / '.config' / 'timelapse-maker'
    assert crop_presets.crop_preset_dir() == expected / 'crop-presets'
    assert presets.preset_dir() == expected / 'presets'
    assert not list(tmp_path.iterdir())
