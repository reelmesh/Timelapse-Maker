"""Run with the format 24 Flatpak before and after the installed upgrade test."""
import hashlib
import json
import os
from pathlib import Path

import pytest


def test_installed_format24_copy():
    phase = os.environ.get('PTM_UPGRADE_PHASE')
    if phase not in ('seed', 'rollback'):
        pytest.skip('Use the isolated installed upgrade harness')
    from gi.repository import Gio
    from timelapse_maker import project
    from timelapse_maker.engine import RenderSettings, find_sequences
    from timelapse_maker.presets import load_export_preset, save_export_preset
    from timelapse_maker.project import Crop, Project, SequenceRef, Timing, load_project, save_project
    from timelapse_maker.relink import capture_sources
    from paired import _photo

    root = Path(os.environ['PTM_UPGRADE_ROOT']).resolve(strict=True)
    assert os.environ['GSETTINGS_BACKEND'] == 'keyfile'
    assert not os.environ.get('GSETTINGS_SCHEMA_DIR')
    assert all(Path(os.environ[f'XDG_{key}_HOME']).resolve().is_relative_to(root)
               for key in ('CONFIG', 'DATA', 'CACHE', 'STATE'))
    assert Path(project.__file__).resolve().is_relative_to('/app/') and project.PROJECT_VERSION == 24
    photos, original = root / 'photos', root / 'original.tlmaker'
    settings = Gio.Settings.new('io.github.reelmesh.TimelapseMaker')
    preferences = {'restore-last-folders': False, 'show-hardware-meters': False, 'show-canvas-overlay': False,
                   'last-input-folder': str(photos), 'last-output-folder': str(root / 'output')}
    preset = 'Upgrade rehearsal'
    seed = root / 'seed-expectations.json'
    frames = {f'A{i:03}.png': _photo(5 * i) for i in range(2)}
    if phase == 'seed':
        photos.mkdir()
        for name, data in frames.items():
            (photos / name).write_bytes(data)
        sequence, = find_sequences(photos)
        ref = SequenceRef.of(sequence)
        source = Project(input_folder=str(photos), output_folder=str(root / 'output'),
                         settings=RenderSettings(output_fps=24, crf=19), selected_sequences=(ref,), active_sequence=ref,
                         crops=((ref, Crop(True, 2, 2, 80, 48)),), timings=((ref, Timing(trim_end=1, hold_seconds=.25)),))
        source = capture_sources(source.with_markers(ref, (1,)), [sequence])
        save_project(source, original, overwrite=False)
        for key, value in preferences.items():
            assert (settings.set_boolean if isinstance(value, bool) else settings.set_string)(key, value)
        Gio.Settings.sync()
        preset_file = save_export_preset(preset, source.settings)
        with seed.open('x') as out:
            json.dump(dict(version=24, preferences=preferences, preset_name=preset,
                           clip_id=source.clips[0].id,
                           preset_digest=hashlib.sha256(preset_file.read_bytes()).hexdigest(),
                           digest=hashlib.sha256(original.read_bytes()).hexdigest()), out)
    expected = json.loads(seed.read_text())
    assert hashlib.sha256(original.read_bytes()).hexdigest() == expected['digest']
    assert json.loads(original.read_text())['version'] == 24
    assert {path.name: path.read_bytes() for path in photos.iterdir()} == frames
    restored = load_project(original)
    clip, = restored.clips
    assert clip.id == expected['clip_id'] and restored.markers_for(clip.reference) == (1,)
    assert clip.source.frames == tuple((name, len(data)) for name, data in frames.items())
    assert clip.source.samples == tuple((name, hashlib.sha256(data).hexdigest()) for name, data in frames.items())
    assert restored.settings.crf == 19 and restored.settings.output_fps == 24
    assert restored.crops[0][1] == Crop(True, 2, 2, 80, 48) and restored.timings[0][1].hold_seconds == .25
    assert len(restored.ordered_sequences(find_sequences(photos))) == 1
    assert all(settings.get_value(key).unpack() == value for key, value in preferences.items())
    assert load_export_preset(preset).crf == 19
    if phase == 'rollback':
        # Test the *candidate's* preservation copy in the actual older reader.
        backup, = root.glob('in-place.v24-*.tlmaker')
        assert backup.read_bytes() == original.read_bytes() and load_project(backup) == restored
        for project_file in ('upgraded.tlmaker', 'in-place.tlmaker'):
            with pytest.raises(ValueError, match='newer than supported'):
                load_project(root / project_file)
        copy = root / 'rollback-resaved.tlmaker'
        save_project(restored, copy, overwrite=False)
        assert load_project(copy) == restored
