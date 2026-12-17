"""Independent crop snapshots, bounded storage and shared project history."""
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from timelapse_maker import crop_presets as presets
from timelapse_maker.operations import ConflictError, ProjectSession, apply_edit, import_folder
from timelapse_maker.project import Crop, Timing
from test_metadata import png


@pytest.fixture
def session(tmp_path):
    source = tmp_path / 'photos'; source.mkdir()
    for index in range(3):
        (source / f'A{index:03}.png').write_bytes(png())
    project, sequences = import_folder(ProjectSession().current, source)
    result = ProjectSession(project)
    result.set_catalog(sequences)
    return result


def test_builtin_one_undo_preserves_timing_delivery_and_even_output(session):
    ref = session.current.clips[0].reference
    apply_edit(session, {"clip": session.clip_id(ref), "timing": asdict(Timing(trim_start=1))})
    session.commit(replace(session.current, settings=replace(session.current.settings, output_fps=30)))
    before, revision = session.current, session.revision
    crop = presets.apply_crop_preset(session, ref, 'Widescreen · 16:9', expected_revision=revision)
    assert crop == Crop(True, 0, 60, 640, 360, crop_ratio=(16, 9))
    assert session.revision == revision + 1
    assert session.current.settings_for(ref).output_fps == 30
    assert session.current.timings == before.timings
    session.undo()
    assert session.current == before
    session.redo()
    assert Crop.of(session.current.settings_for(ref)) == crop


def test_save_is_independent_and_remove_restore_never_clobbers(session, tmp_path):
    ref = session.current.clips[0].reference
    directory = tmp_path / 'library'
    original = Crop(True, 4, 6, 100, 80, crop_ratio=(5, 4))
    session.set_crop(ref, original)
    before, revision = session.current, session.revision
    presets.save_clip_crop_preset(session, ref, 'My crop', directory)
    assert session.current == before and session.revision == revision
    session.set_crop(ref, Crop(True, 0, 0, 40, 30))
    assert presets.load_crop_preset('My crop', directory) == original
    presets.apply_crop_preset(session, ref, 'My crop', directory)
    assert Crop.of(session.current.settings_for(ref)) == original
    receipt = presets.remove_crop_preset('My crop', directory)
    assert presets.list_crop_presets(directory) == []
    presets.restore_crop_preset('My crop', receipt, directory)
    assert presets.load_crop_preset('My crop', directory) == original
    later = Crop(True, 0, 0, 20, 20)
    presets.save_crop_preset('My crop', later, directory, overwrite=True)
    with pytest.raises(FileExistsError):
        presets.restore_crop_preset('My crop', receipt, directory)
    assert presets.load_crop_preset('My crop', directory) == later


def test_read_only_lookup_conflicts_and_atomic_failure(tmp_path, monkeypatch):
    directory = tmp_path / 'new' / 'library'
    assert presets.list_crop_presets(directory) == [] and not directory.exists()
    crop = Crop(True, 0, 0, 100, 80)
    path = presets.save_crop_preset('Crop', crop, directory)
    before = path.read_bytes()
    with pytest.raises(ValueError, match='capitalization'):
        presets.save_crop_preset('crop', crop, directory, overwrite=True)
    with pytest.raises(FileExistsError):
        presets.save_crop_preset('Crop', crop, directory)
    def fail(*args, **kwargs):
        raise OSError('disk unavailable')
    monkeypatch.setattr(presets, 'atomic_write_text', fail)
    with pytest.raises(OSError):
        presets.save_crop_preset('Crop', crop, directory, overwrite=True)
    assert path.read_bytes() == before


@pytest.mark.parametrize('name', ['', '../escape', ' bad', 'bad ', '.', '..', 'a/b', 'a\\b', 'x\n', 'x' * 65])
def test_names_reject_before_creating_library(tmp_path, name):
    directory = tmp_path / 'library'
    with pytest.raises(ValueError):
        presets.save_crop_preset(name, Crop(True, 0, 0, 20, 20), directory)
    assert not directory.exists()


def test_symlinks_malformed_oversized_and_unknown_fields(tmp_path):
    directory = tmp_path / 'library'; directory.mkdir()
    outside = tmp_path / 'outside'; outside.mkdir()
    (directory / 'linked.json').symlink_to(outside / 'missing')
    with pytest.raises(ValueError, match='Linked'):
        presets.save_crop_preset('linked', Crop(True, 0, 0, 20, 20), directory)
    (directory / 'linked.json').unlink()
    alias = tmp_path / 'alias'; alias.symlink_to(directory, target_is_directory=True)
    with pytest.raises(ValueError, match='Linked'):
        presets.list_crop_presets(alias)
    path = presets.save_crop_preset('good', Crop(True, 0, 0, 20, 20), directory)
    data = json.loads(path.read_text()); data['crop']['output_fps'] = 30
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        presets.remove_crop_preset('good', directory)
    assert path.exists()
    path.write_bytes(b' ' * (presets.MAX_PRESET_BYTES + 1))
    with pytest.raises(ValueError, match='8 KiB'):
        presets.load_crop_preset('good', directory)


def test_bounds_stale_revision_and_missing_explicit_crop_leave_project_untouched(session, tmp_path):
    ref = session.current.clips[0].reference
    directory = tmp_path / 'library'
    before = session.current
    with pytest.raises(ValueError, match='explicit'):
        presets.save_clip_crop_preset(session, ref, 'unset', directory)
    assert not directory.exists()
    presets.save_crop_preset('large', Crop(True, 0, 0, 800, 600), directory)
    with pytest.raises(ValueError, match='does not fit'):
        presets.apply_crop_preset(session, ref, 'large', directory)
    with pytest.raises(ConflictError):
        presets.apply_crop_preset(session, ref, 'Square · 1:1', expected_revision=session.revision + 1)
    with pytest.raises(ValueError, match='too small'):
        presets.apply_crop_preset(session, ref, 'Widescreen · 16:9', bounds=(16, 9))
    assert session.current == before


def test_nonregular_preset_does_not_block_library_listing(tmp_path):
    os.mkfifo(tmp_path / 'pipe.json')
    with pytest.raises(ValueError, match='regular'):
        presets.list_crop_presets(tmp_path)


def test_concurrent_process_cannot_publish_casefold_conflict(tmp_path):
    script = '''
import sys
from timelapse_maker import crop_presets as p
from timelapse_maker.project import Crop
original = p.atomic_write_text
def held_write(*args, **kwargs):
    print('locked', flush=True)
    if not sys.stdin.readline(): raise RuntimeError('parent closed')
    original(*args, **kwargs)
p.atomic_write_text = held_write
p.save_crop_preset('Crop', Crop(True, 0, 0, 20, 20), sys.argv[1])
'''
    process = subprocess.Popen([sys.executable, '-c', script, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True)
    try:
        import select
        assert select.select([process.stdout], [], [], 3)[0], 'writer did not reach held mutation'
        assert process.stdout.readline().strip() == 'locked'
        for action in (lambda: presets.save_crop_preset('crop', Crop(True, 0, 0, 20, 20), tmp_path),
                       lambda: presets.remove_crop_preset('Crop', tmp_path)):
            with pytest.raises(BlockingIOError, match='busy'):
                action()
        _, error = process.communicate('\n', timeout=3)
        assert process.returncode == 0, error
        with pytest.raises(ValueError, match='capitalization'):
            presets.save_crop_preset('crop', Crop(True, 0, 0, 20, 20), tmp_path)
        assert [item['name'] for item in presets.list_crop_presets(tmp_path)] == ['Crop']
    finally:
        if process.poll() is None:
            process.kill(); process.communicate(timeout=3)


def test_remove_serializes_snapshot_and_unlink_and_limit_rechecks(tmp_path, monkeypatch):
    original = Crop(True, 0, 0, 20, 20)
    newer = Crop(True, 0, 0, 30, 30)
    presets.save_crop_preset('Crop', original, tmp_path)
    read = presets._read
    def competing_write(*args):
        with pytest.raises(BlockingIOError, match='busy'):
            presets.save_crop_preset('Crop', newer, tmp_path, overwrite=True)
        return read(*args)
    monkeypatch.setattr(presets, '_read', competing_write)
    receipt = presets.remove_crop_preset('Crop', tmp_path)
    monkeypatch.setattr(presets, '_read', read)
    presets.restore_crop_preset('Crop', receipt, tmp_path)
    assert presets.load_crop_preset('Crop', tmp_path) == original
    monkeypatch.setattr(presets, 'MAX_PRESETS', 1)
    with pytest.raises(ValueError, match='already contains'):
        presets.save_crop_preset('Other', newer, tmp_path)
    assert not (tmp_path / 'Other.json').exists()


def test_mutation_lock_checks_scope_before_open(tmp_path):
    folder = tmp_path / 'library'; folder.mkdir()
    calls = []
    def denied(path):
        calls.append(path)
        raise PermissionError('outside scope')
    with pytest.raises(PermissionError):
        with presets._mutation_lock(folder, denied):
            pytest.fail('unscoped lock acquired')
    assert calls == [folder] and not list(folder.iterdir())
