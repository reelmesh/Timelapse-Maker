"""Small file-backed captures. No native renderer, image decoder or desktop is needed."""
from concurrent.futures import CancelledError
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import shutil
import threading
from types import SimpleNamespace

import pytest

from timelapse_maker import cli, gap_bridge, package
from timelapse_maker._storage import OUTPUT_RESERVE_BYTES
from timelapse_maker.automation import AutomationService
from timelapse_maker.engine import TimingMap, find_sequences
from timelapse_maker.gap_bridge import bridge_pairs, publish_bridge, review_bridge
from timelapse_maker.operations import ProjectSession, scan_project
from timelapse_maker.project import Project, SequenceRef, Timing, load_project, save_project
from timelapse_maker.relink import capture_sources
from timelapse_maker.temporal import active_repairs, arguments
from test_jobs import finish


def capture(tmp_path, numbers):
    folder = tmp_path / 'camera'
    folder.mkdir()
    for number in numbers:
        (folder / f'A{number:04}.png').write_bytes(bytes([number]) * (20 + number))
    sequences = tuple(find_sequences(folder))
    refs = tuple(map(SequenceRef.of, sequences))
    project = Project(str(folder), selected_sequences=refs, active_sequence=refs[0],
                      timings=((refs[0], Timing(hold_seconds=.5)),), markers=((refs[0], (0,)),))
    return capture_sources(project, sequences), sequences


@pytest.fixture(autouse=True)
def reserve(tmp_path):
    if shutil.disk_usage(tmp_path).free < OUTPUT_RESERVE_BYTES + 1024**2:
        pytest.skip('Storage reserve leaves no space for synthetic copies.')


@pytest.fixture
def takes(tmp_path):
    return capture(tmp_path, [1, 2, 6, 7])


def review(takes, destination, method='blend', **kwargs):
    project, sequences = takes
    return review_bridge(project, sequences, project.clips[0].id, project.clips[1].id,
                         destination, method=method, **kwargs)


@pytest.mark.parametrize('method,numbers', [('skip', [1, 2, 6, 7]), ('previous', [1, 2, 2, 2, 2, 6, 7]),
                                           ('next', [1, 2, 6, 6, 6, 6, 7]), ('blend', [1, 2, 2, 2, 6, 6, 7])])
def test_reviewed_copies_are_independent_undoable_and_reproducible(takes, tmp_path, method, numbers):
    project, sequences = takes
    project = project.duplicate_edit(project.active_sequence)
    sequences = tuple(scan_project(project))
    pair, = bridge_pairs(project, sequences)
    assert (pair.missing, pair.last_name, pair.next_name) == (3, 'A0002.png', 'A0006.png')
    destination = tmp_path / 'joined'
    sources = {frame.name: (frame.stat().st_ino, frame.read_bytes()) for seq in sequences for frame in seq.frames}
    plan = review((project, sequences), destination, method)
    assert not destination.exists() and plan.summary()['frames'] == len(numbers)
    counts = []
    candidate, catalog = publish_bridge(plan, progress=lambda index, total: counts.append((index, total)))
    assert counts == [(i+1, len(numbers)) for i in range(len(numbers))]
    joined = catalog[-1]
    assert tuple(find_sequences(destination)) == (joined,)
    assert candidate.clips[:-1] == project.clips and candidate.selected_sequences == project.selected_sequences
    assert candidate.active_sequence == project.active_sequence and candidate.markers == project.markers
    assert candidate.excluded_sequences == (SequenceRef.of(joined),)
    assert candidate.display_order[:-1] == project.display_order
    assert len({frame.stat().st_ino for frame in joined.frames}) == len(numbers)
    manifest = json.loads((destination / 'bridge.json').read_text())
    assert manifest['method'] == method and manifest['missing'] == 3
    assert str(tmp_path) not in json.dumps(manifest)
    assert [row['original_number'] for row in manifest['mapping']] == numbers
    for frame, row in zip(joined.frames, manifest['mapping']):
        inode, data = sources[row['original']]
        assert row['file'] == frame.name and row['sha256'] == hashlib.sha256(data).hexdigest()
        assert frame.read_bytes() == data and frame.stat().st_ino != inode and frame.stat().st_nlink == 1
    assert all((frame.stat().st_ino, frame.read_bytes()) == sources[frame.name]
               for seq in sequences for frame in seq.frames)

    session = ProjectSession(project)
    session.set_catalog(sequences)
    session.set_catalog(catalog, project=candidate)
    assert session.undo() == project and session.sequences == sequences
    assert session.redo() == candidate and session.sequences == catalog
    path = tmp_path / 'joined.tlmaker'
    session.save(path)
    reopened = load_project(path)
    assert reopened == candidate and joined in scan_project(reopened)
    timing = TimingMap(reopened.settings_for(SequenceRef.of(joined)), joined.frame_count)
    assert timing.output_frames == len(numbers)
    if method == 'blend':
        assert active_repairs(timing) == ((3, 'blend', 2, 4),)
        assert arguments(timing, 0, joined.frame_count)[:2] == ['--replace-frames', '3,blend']
        assert manifest['mapping'][3]['blend_with'] == pair.next_name
    else:
        assert not active_repairs(timing)


@pytest.mark.parametrize('next_number', [4, 5, 6, 7])
def test_single_blend_always_uses_the_two_reviewed_neighbours(tmp_path, next_number):
    takes = capture(tmp_path, [1, 2, next_number, next_number + 1])
    project, catalog = publish_bridge(review(takes, tmp_path / 'new'))
    joined = catalog[-1]
    effect, = project.settings_for(SequenceRef.of(joined)).gap_repairs
    i, method, left, right = effect
    assert method == 'blend' and (left, right) == (i - 1, i + 1)
    assert joined.frames[left].read_bytes() == takes[1][0].frames[-1].read_bytes()
    assert joined.frames[right].read_bytes() == takes[1][1].frames[0].read_bytes()


def test_never_skip_an_intervening_take_even_if_offline(tmp_path):
    project, sequences = capture(tmp_path, [1, 3, 5])
    assert len(bridge_pairs(project, sequences)) == 2
    assert bridge_pairs(project, sequences[::2]) == ()
    with pytest.raises(ValueError, match='consecutive'):
        review_bridge(project, sequences, project.clips[0].id, project.clips[2].id, tmp_path / 'new', method='skip')
    # A neighbouring group with a different prefix cannot connect the takes.
    folder = Path(project.input_folder)
    (folder / 'B0007.png').write_bytes(b'other take')
    catalog = tuple(find_sequences(folder))
    augmented = capture_sources(project, catalog)
    assert bridge_pairs(augmented, catalog) == bridge_pairs(project, sequences)


@pytest.mark.parametrize('bad', ['source', 'gap', 'collision', 'cancel', 'permissions', 'space', 'token', 'directory'])
def test_publication_rechecks_changed_inputs_and_never_merges(takes, tmp_path, monkeypatch, bad):
    project, sequences = takes
    parent = tmp_path / 'target'
    parent.mkdir()
    destination = parent / 'new'
    plan = review(takes, destination)
    if bad == 'token':
        plan = replace(plan, method='next')
    def progress(index, count):
        if index != count:
            return
        if bad == 'gap':
            (Path(project.input_folder) / 'A0003.png').write_bytes(b'arrived')
        elif bad == 'collision':
            destination.mkdir()
            (destination / 'existing').write_text('kept')
        elif bad == 'source':
            photo = sequences[0].frames[0]
            photo.write_bytes(b'x' * photo.stat().st_size)
        elif bad == 'directory':
            parent.rename(tmp_path / 'disconnected')
            parent.mkdir()
        elif bad == 'space':
            monkeypatch.setattr(package.shutil, 'disk_usage', lambda *_: SimpleNamespace(free=OUTPUT_RESERVE_BYTES-1))
        stop.set()
    def check_write(path):
        if bad == 'permissions' and Path(path).suffix == '.png':
            raise PermissionError('Not allowed')
    stop = threading.Event()
    error = {'cancel': CancelledError, 'collision': FileExistsError, 'permissions': PermissionError}.get(bad, ValueError)
    with pytest.raises(error):
        publish_bridge(plan, cancelled=lambda: bad == 'cancel' and stop.is_set(), progress=progress,
                       check_write=check_write)
    if bad == 'collision':
        assert (destination / 'existing').read_text() == 'kept' and len(list(destination.iterdir())) == 1
    else:
        assert not destination.exists()
    assert not list(tmp_path.rglob('.timelapse-bridge-*'))
    assert len(project.clips) == 2


def test_reject_stale_gap_unrelated_sources_and_links_before_copy(takes, tmp_path, monkeypatch):
    project, sequences = takes
    folder = Path(project.input_folder)
    with pytest.raises(ValueError, match='outside'):
        review(takes, folder / 'new')
    target = tmp_path / 'new'
    with monkeypatch.context() as patch:
        patch.setattr(gap_bridge, 'resolution', lambda seq: (seq.first_number, 10))
        with pytest.raises(ValueError, match='dimensions'):
            review(takes, target)
    plan = review(takes, target)
    (folder / 'A0003.png').write_bytes(b'arrived')
    with pytest.raises(ValueError, match='appeared'):
        publish_bridge(plan)
    (folder / 'A0003.png').unlink()
    source = sequences[1].frames[-1]
    moved = source.rename(tmp_path / 'other')
    source.symlink_to(moved)
    with pytest.raises(ValueError, match='links'):
        review(takes, target)
    assert not target.exists()


def test_cli_requires_explicit_review_and_save_target(takes, tmp_path, capsys):
    project, _ = takes
    path = tmp_path / 'before.tlmaker'
    save_project(project, path)
    destination = tmp_path / 'new'
    after = tmp_path / 'after.tlmaker'
    args = ['bridge-takes', str(path), '--destination', str(destination), '--method', 'previous', '--json',
            '--left', project.clips[0].id, '--right', project.clips[1].id]
    assert cli.main(args) == 0
    token = json.loads(capsys.readouterr().out)['token']
    assert cli.main([*args, '--token', token]) == 1
    assert cli.main([*args, '--token', 'stale', '--save']) == 1
    assert not destination.exists()
    capsys.readouterr()
    assert cli.main([*args, '--token', token, '--save-as', str(after)]) == 0
    row = json.loads(capsys.readouterr().out)
    assert load_project(path) == project
    assert row['clip_id'] == load_project(after).clips[-1].id
    assert row['completed'] == [str(destination)]


def test_cli_refuses_competing_writer_before_publication(takes, tmp_path, capsys, monkeypatch):
    project, _ = takes
    path = tmp_path / 'before.tlmaker'
    save_project(project, path)
    destination = tmp_path / 'new'
    args = ['bridge-takes', str(path), '--destination', str(destination), '--method', 'previous', '--json',
            '--left', project.clips[0].id, '--right', project.clips[1].id]
    assert cli.main(args) == 0
    token = json.loads(capsys.readouterr().out)['token']
    original = gap_bridge._stage
    newer = replace(project, notes='Competing save')
    def stage(*args):
        result = original(*args)
        save_project(newer, path, overwrite=True)
        return result
    monkeypatch.setattr(gap_bridge, '_stage', stage)
    assert cli.main([*args, '--token', token, '--save']) == 1
    assert 'changed' in json.loads(capsys.readouterr().out)['error']['message']
    assert load_project(path) == newer and not destination.exists()


@pytest.mark.parametrize('action', ['ok', 'edit', 'cancel'])
def test_scoped_job_applies_only_to_the_reviewed_session(takes, tmp_path, monkeypatch, action):
    project, _ = takes
    path = tmp_path / 'before.tlmaker'
    save_project(project, path)
    destination = tmp_path / 'new'
    service = AutomationService([], [tmp_path], tmp_path / 'cache')
    started, release = threading.Event(), threading.Event()
    copy = gap_bridge._copy_verified
    def pause(*args):
        started.set()
        assert release.wait(3)
        return copy(*args)
    monkeypatch.setattr(gap_bridge, '_copy_verified', pause)
    try:
        state = service.project_open(path)
        key = state['session_id']
        args = dict(session_id=key, expected_revision=state['revision'], left_id=project.clips[0].id,
                    right_id=project.clips[1].id, destination=str(destination), method='blend')
        with pytest.raises(PermissionError):
            service.call('project_bridge', dict(args, destination=str(tmp_path.parent / 'outside')))
        plan = service.call('project_bridge', args)
        with pytest.raises(ValueError, match='changed'):
            service.call('project_bridge', dict(args, token=plan['token'], method='skip'))
        assert not destination.exists()
        job = service.call('project_bridge', dict(args, token=plan['token']))
        assert started.wait(3)
        if action == 'edit':
            service.call('project_edit', dict(session_id=key, expected_revision=state['revision'], patch={'notes': 'New'}))
        if action == 'cancel':
            service.job_cancel(job['id'])
        release.set()
        result = finish(service.jobs, job)
        assert load_project(path) == project
        current = service.project_inspect(key)
        if action == 'ok':
            assert result['state'] == 'succeeded' and destination.is_dir()
            assert current['revision'] == state['revision'] + 1
            assert not current['clips'][-1]['selected'] and current['clips'][-1]['available']
            assert current['clips'][-1]['id'] == result['result']['clip_id']
            original = service.project_history(key, current['revision'], 'undo')
            assert len(original['clips']) == 2 and destination.is_dir()
        else:
            assert result['state'] == ('cancelled' if action == 'cancel' else 'failed')
            assert not destination.exists() and len(current['clips']) == 2
    finally:
        release.set()
        service.close()
