"""Portable projects, safe consolidation and reviewed automation using metadata-only photos."""
from concurrent.futures import CancelledError
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from timelapse_maker import package
from timelapse_maker.automation import AutomationService
from timelapse_maker.cli import main
from timelapse_maker.operations import ProjectSession, ConflictError, apply_edit, scan_project
from timelapse_maker.package import load_portable, publish_package, review_package
from timelapse_maker.project import load_project
from timelapse_maker.variants import clear_destinations
from timelapse_maker._storage import OUTPUT_RESERVE_BYTES
from test_jobs import finish
from test_project_sources import saved_shoot


@pytest.fixture
def session(saved_shoot, tmp_path):
    if shutil.disk_usage(tmp_path).free < OUTPUT_RESERVE_BYTES + 1024**2:
        pytest.skip('Storage reserve leaves no space for synthetic copies.')
    session, _, _ = saved_shoot
    apply_edit(session, {'clip': 1, 'label': 'Dawn', 'colour': 'orange', 'notes': 'Private collection',
                         'output_folder': str(tmp_path / 'originals-only')})
    apply_edit(session, {'duplicate_edit': 1})
    apply_edit(session, {'clip': 2, 'label': 'Portrait', 'crop': {'crop_width': 100}, 'select': [2, 1]})
    apply_edit(session, {'variant': {'action': 'duplicate', 'name': 'Vertical'}})
    session.save()
    return session


@pytest.mark.parametrize('portable', [True, False])
def test_new_folder_copy_selects_the_same_frames_without_the_originals(session, tmp_path, portable):
    project, before = session.current, session.sequences
    original = Path(project.input_folder)
    source_bytes = [frame.read_bytes() for frame in before[0].frames]
    destination = tmp_path / 'Collected'
    review = review_package(project, before, destination, portable=portable)
    assert review.unique_photos == len(review.photos) == 5
    assert not destination.exists()
    path = publish_package(review)
    assert path.is_file() and len(list(destination.rglob('*.png'))) == 5
    assert [frame.read_bytes() for frame in before[0].frames] == source_bytes
    text = path.read_text()
    assert str(original) not in text and 'originals-only' not in text
    if portable:
        assert str(destination) not in text
        relocated = tmp_path / 'Different drive'
        destination.rename(relocated)
        path = relocated / path.name
    original.rename(tmp_path / 'unplugged')
    after = ProjectSession.open(path)
    after.set_catalog(scan_project(after.current))
    assert len(after.sequences) == len(before) == 2
    assert after.sequences[0].frames is after.sequences[1].frames
    assert all(frame.is_relative_to(path.parent) for frame in after.sequences[0].frames)
    assert [frame.read_bytes() for frame in after.sequences[0].frames] == source_bytes
    assert [c.id for c in after.current.clips] == [c.id for c in project.clips]
    assert [ref.instance_id for ref in after.current.selected_sequences] == [ref.instance_id for ref in project.selected_sequences]
    for old, new in zip(project.known_refs(), after.current.known_refs()):
        assert project.label_for(old) == after.current.label_for(new)
        assert project.settings_for(old) == after.current.settings_for(new)
        assert project.markers_for(old) == after.current.markers_for(new)
    assert not after.current.output_folder
    if portable:
        with pytest.raises(ConflictError, match='Save As'):
            after.save(overwrite=True, allow_upgrade=True)
        after.save(tmp_path / 'Working copy.tlmaker')
    else:
        after.save()
    assert after.file.path.exists()


def test_durable_project_data_cannot_be_saved_in_a_disposable_cache(saved_shoot, tmp_path, monkeypatch):
    from timelapse_maker.persistent_queue import QueueStore
    from timelapse_maker.versions import VersionLimits, store_version

    session, _, path = saved_shoot
    before = path.read_bytes()
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    folder = tmp_path / 'cache/timelapse-maker/previews'
    folder.mkdir(parents=True)
    target = folder / 'project.tlmaker'
    with pytest.raises(ValueError, match='Timelapse Maker cache'):
        session.save(target)
    with pytest.raises(ValueError, match='Timelapse Maker cache'):
        store_version(session.current, target, kind='snapshot', label='Keep', limits=VersionLimits())
    with pytest.raises(ValueError, match='Timelapse Maker cache'):
        review_package(session.current, session.sequences, folder / 'collection')
    with pytest.raises(ValueError, match='Timelapse Maker cache'):
        QueueStore(folder / 'queue')
    assert session.file.path == path and path.read_bytes() == before and not list(folder.iterdir())


def test_automation_package_rejects_projects_it_cannot_reopen(session, tmp_path, monkeypatch):
    server = AutomationService([], [tmp_path], tmp_path / 'cache')
    destination = tmp_path / 'too-large'
    try:
        state = server.project_open(session.file.path)
        monkeypatch.setattr('timelapse_maker.automation.MAX_PROJECT_BYTES', 1)
        with pytest.raises(ValueError, match='8 MiB project limit'):
            server.project_package(state['session_id'], state['revision'], destination)
        assert not destination.exists()
    finally:
        server.close()


def test_no_aliases_or_path_escapes_in_project_envelope(session, tmp_path):
    path = publish_package(review_package(session.current, session.sequences, tmp_path / 'Transfer'))
    for unsafe in ('../originals', '/external', 'Media/../export', 'C:\\share\\stills'):
        data = json.loads(path.read_text())
        old = data['project']['clips'][0]['reference']['directory']
        payload = json.loads(json.dumps(data).replace(old, json.dumps(unsafe)[1:-1]))
        with pytest.raises(ValueError):
            load_portable(path, payload)
    data = json.loads(path.read_text())
    data['project']['output_folder'] = '/untrusted'
    with pytest.raises(ValueError, match='output'):
        load_portable(path, data)
    photo = next(path.parent.rglob('*.png'))
    saved = photo.read_bytes()
    photo.unlink()
    assert scan_project(load_project(path)) == []  # missing media stays explicit and can be located
    other = tmp_path / 'outside.png'
    other.write_bytes(saved)
    photo.symlink_to(other)
    with pytest.raises(ValueError, match='links'):
        load_project(path)


def test_refuse_collisions_changed_inputs_cancel_and_verification_failures(session, tmp_path, monkeypatch):
    destination = tmp_path / 'Transfer'
    plan = review_package(session.current, session.sequences, destination)
    originals = [frame.read_bytes() for frame in session.sequences[0].frames]
    published = []
    with pytest.raises(CancelledError):
        publish_package(plan, cancelled=lambda: bool(published), progress=lambda *_: published.append(True))
    assert not destination.exists() and not list(tmp_path.glob('.timelapse-copy-*'))
    with monkeypatch.context() as patch:
        patch.setattr(package, '_digest', lambda *_: '0' * 64)
        with pytest.raises(ValueError, match='verification'):
            publish_package(plan)
        assert not destination.exists()
    with monkeypatch.context() as patch:
        patch.setattr(package.shutil, 'disk_usage', lambda *_: SimpleNamespace(free=OUTPUT_RESERVE_BYTES))
        with pytest.raises(ValueError, match='free space'):
            publish_package(plan)
    assert [frame.read_bytes() for frame in session.sequences[0].frames] == originals
    session.sequences[0].frames[1].write_bytes(b'x' * 50)
    with pytest.raises(ValueError, match='changed'):
        publish_package(plan)
    assert not destination.exists()
    destination.mkdir()
    with pytest.raises(FileExistsError):
        review_package(session.current, session.sequences, destination)
    assert list(destination.iterdir()) == []


def test_raced_folder_cannot_be_merged_or_replaced(session, tmp_path):
    destination = tmp_path / 'transfer'
    plan = review_package(session.current, session.sequences, destination)
    def race(_stage, index, total):
        if index == total:
            destination.mkdir()
            (destination / 'unrelated').write_text('kept')
    with pytest.raises(FileExistsError):
        publish_package(plan, progress=race)
    assert list(destination.iterdir()) == [destination / 'unrelated']
    assert (destination / 'unrelated').read_text() == 'kept'


@pytest.mark.parametrize('change', ['photo', 'extra'])
def test_recheck_verified_stage_before_package_is_published(session, tmp_path, change):
    destination = tmp_path / 'collected'
    review = review_package(session.current, session.sequences, destination)
    def tamper(_phase, index, _total):
        if index != 1:
            return
        folder = next(tmp_path.glob('.timelapse-copy-*/package/Media/*'))
        if change == 'photo':
            next(folder.glob('*.png')).write_bytes(b'changed')
        else:
            (folder / 'unrelated.txt').write_text('unexpected')
    with pytest.raises(ValueError, match='verified photo|unexpected file'):
        publish_package(review, progress=tamper)
    assert not destination.exists() and not list(tmp_path.glob('.timelapse-copy-*'))


def test_hardlinked_original_data_is_copied_once(saved_shoot, tmp_path):
    session, root, _ = saved_shoot
    if shutil.disk_usage(tmp_path).free < OUTPUT_RESERVE_BYTES + 1024**2:
        pytest.skip('Storage reserve leaves no space for synthetic copies.')
    duplicate = root / 'A002.png'
    duplicate.unlink()
    os.link(root / 'A001.png', duplicate)
    plan = review_package(session.current, session.sequences, tmp_path / 'transfer')
    assert plan.unique_photos == 4 and len(plan.photos) == 5
    path = publish_package(plan)
    sequence, = scan_project(load_project(path))
    assert os.path.samefile(sequence.frames[0], sequence.frames[1])
    assert not os.path.samefile(sequence.frames[0], duplicate)


def test_cli_and_scoped_package_require_current_review(session, tmp_path, capsys):
    target = tmp_path / 'CLI'
    command = ['package', str(session.file.path), '--destination', str(target), '--json']
    assert main(command) == 0
    review = json.loads(capsys.readouterr().out)
    assert not target.exists() and review['unique_photos'] == 5
    assert main([*command, '--token', review['token']]) == 0
    assert (target / 'project.tlmaker').exists()
    scope = tmp_path / 'write'
    scope.mkdir()
    session.commit(clear_destinations(session.current))
    session.save()
    server = AutomationService([tmp_path], [scope], scope / 'cache')
    try:
        state = server.project_open(session.file.path)
        args = dict(session_id=state['session_id'], expected_revision=state['revision'])
        with pytest.raises(PermissionError):
            server.project_package(**args, destination=str(tmp_path / 'denied'))
        args['destination'] = str(scope / 'ok')
        review = server.project_package(**args)
        with pytest.raises(ValueError, match='review'):
            server.project_package(**args, token='different')
        job = server.project_package(**args, token=review['token'])
        assert finish(server.jobs, job)['state'] == 'succeeded'
        assert (scope / 'ok/project.tlmaker').is_file()
    finally:
        server.close()
