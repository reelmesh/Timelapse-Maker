from dataclasses import replace
from pathlib import Path

import pytest

from timelapse_maker import automation
from timelapse_maker.engine import Sequence
from timelapse_maker.operations import ConflictError
from timelapse_maker.project import Crop, Project, SequenceRef, Timing, load_project, save_project


class FakeJobs:
    def __init__(self, root):
        self.root = root
        self.calls = []
        self.closed = False

    def start_render(self, project, sequences, directory, *, overwrite=False, validate_only=False, name_template=None,
                     review=None):
        assert review is not None and review.template == name_template
        self.review = review
        kind = 'validation' if validate_only else 'render'
        self.calls.append((kind, project, tuple(sequences), directory, overwrite))
        return {'id': kind + '-job', 'state': 'running'}

    def start_preview(self, project, sequence, *, output_frame=0, view='output'):
        self.calls.append(('preview', project, sequence, output_frame, view))
        return {'id': 'preview-job', 'state': 'running'}

    def status(self, identifier):
        self.calls.append(('status', identifier))
        return {'id': identifier, 'state': 'running'}

    def cancel(self, identifier):
        self.calls.append(('cancel', identifier))
        return {'id': identifier, 'state': 'cancelled'}

    def close(self):
        self.closed = True


@pytest.fixture
def environment(tmp_path, monkeypatch):
    read, write, outside = (tmp_path / name for name in ('read', 'write', 'outside'))
    for folder in (read, write, outside):
        folder.mkdir()
    monkeypatch.setattr(automation, 'JobManager', FakeJobs)
    service = automation.AutomationService([read], [write], write / 'cache')
    yield service, read, write, outside
    service.close()


def images(root, prefix='A', count=4):
    root.mkdir(parents=True, exist_ok=True)
    frames = tuple(root / f'{prefix}{index:03}.png' for index in range(count))
    for frame in frames:
        frame.write_bytes(b'scan fixture; never decoded')
    return Sequence(root, prefix, '.png', 0, 3, frames)


def test_allowed_create_scan_edit_save_reopen_and_revision_checks(environment):
    service, read, write, _ = environment
    sequence = images(read / 'photos')
    created = service.call('project_create', {'output_folder': str(write / 'exports')})
    identifier = created['session_id']
    scanned = service.call('project_scan', {'session_id': identifier, 'expected_revision': created['revision'],
                                           'input_folder': str(sequence.directory)})
    clip_id = scanned['clips'][0]['id']
    updated = service.call('project_edit', {'session_id': identifier, 'expected_revision': scanned['revision'],
                                           'patch': {'clip': clip_id, 'view': clip_id,
                                                     'crop': {'crop_enabled': True, 'crop_width': 20, 'crop_height': 30},
                                                     'timing': {'trim_start': 1, 'trim_end': 2, 'hold_seconds': .25}}})
    assert updated['revision'] == scanned['revision'] + 1
    with pytest.raises(ConflictError):
        service.call('project_edit', {'session_id': identifier, 'expected_revision': scanned['revision'], 'patch': {}})
    path = write / 'job.tlmaker'
    saved = service.call('project_save', {'session_id': identifier, 'expected_revision': updated['revision'], 'path': str(path)})
    assert saved['path'] == str(path)
    expected = service.sessions[identifier].current
    assert load_project(path) == expected
    reopened = service.call('project_open', {'path': str(path)})
    assert reopened['project'] == saved['project']
    assert reopened['session_id'] != identifier and reopened['revision'] == 0
    assert reopened['clips'][0]['id'] == clip_id
    assert service.sessions[reopened['session_id']].current == expected
    assert not service.jobs.calls


@pytest.mark.parametrize('explicit', [False, True])
def test_saving_an_open_document_refuses_redirection_inside_write_scope(environment, explicit):
    service, _, write, _ = environment
    target, unexpected = write / 'job.tlmaker', write / 'unexpected.tlmaker'
    created = service.project_create()
    saved = service.project_save(created['session_id'], created['revision'], str(target))
    original = target.rename(write / 'original.tlmaker')
    target.symlink_to(unexpected)
    with pytest.raises(ValueError, match='folder changed'):
        service.project_save(saved['session_id'], saved['revision'], str(target) if explicit else None, overwrite=True)
    assert not unexpected.exists()
    assert load_project(original) == service.sessions[saved['session_id']].current


@pytest.mark.parametrize('kind', ['no_write', 'relative', 'missing', 'cache_outside'])
def test_startup_requires_explicit_existing_roots_and_writable_cache(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(automation, 'JobManager', lambda *_: pytest.fail('Unsafe startup reached JobManager'))
    read = tmp_path / 'read'; read.mkdir()
    write = tmp_path / 'write'; write.mkdir()
    reads, writes, cache = [read], [write], write / 'cache'
    if kind == 'no_write': writes = []
    if kind == 'relative': reads = [Path('relative')]
    if kind == 'missing': reads = [tmp_path / 'missing']
    if kind == 'cache_outside': cache = tmp_path / 'outside-cache'
    with pytest.raises((ValueError, PermissionError)):
        automation.AutomationService(reads, writes, cache)


@pytest.mark.parametrize('field', ['input', 'output', 'selected', 'active', 'crop', 'timing', 'registry'])
def test_project_embedded_paths_are_checked_before_scanning(environment, monkeypatch, field):
    service, read, write, outside = environment
    ref = SequenceRef(str(outside), 'A', '.png', 0, 3)
    cases = {
        'input': Project(input_folder=str(outside)),
        'output': Project(output_folder=str(outside)),
        'selected': Project(selected_sequences=(ref,)),
        'active': Project(active_sequence=ref),
        'crop': Project(crops=((ref, Crop()),)),
        'timing': Project(timings=((ref, Timing()),)),
        'registry': Project().with_clips((ref,)),
    }
    path = read / 'untrusted.tlmaker'
    save_project(cases[field], path)
    monkeypatch.setattr(automation, 'scan_project', lambda *_: pytest.fail('Unscoped project reached scanner'))
    with pytest.raises(PermissionError):
        service.call('project_open', {'path': str(path)})
    assert not service.sessions


@pytest.mark.parametrize('kind', ['folder', 'image', 'nested_image'])
def test_scan_refuses_symlink_escape_before_import(environment, monkeypatch, kind):
    service, read, _, outside = environment
    source = read / 'photos'; source.mkdir()
    target = images(outside / 'photos')
    if kind == 'folder':
        (source / 'external').symlink_to(target.directory, target_is_directory=True)
    else:
        folder = source
        if kind == 'nested_image':
            folder = source / 'child'; folder.mkdir()
        (folder / 'A000.png').symlink_to(target.frames[0])
    monkeypatch.setattr(automation, 'import_folder', lambda *_: pytest.fail('Escaped source reached importer'))
    with pytest.raises(PermissionError):
        service.call('project_create', {'input_folder': str(source)})
    assert not service.sessions and not service.jobs.calls


def test_nonexistent_write_targets_cannot_escape_through_symlink_parent(environment):
    service, read, write, outside = environment
    (write / 'escape').symlink_to(outside, target_is_directory=True)
    created = service.call('project_create', {})
    identifier, revision = created['session_id'], created['revision']
    path = write / 'escape' / 'new' / 'project.tlmaker'
    with pytest.raises(PermissionError):
        service.call('project_save', {'session_id': identifier, 'expected_revision': revision, 'path': str(path)})
    with pytest.raises(PermissionError):
        service.call('project_edit', {'session_id': identifier, 'expected_revision': revision,
                                      'patch': {'output_folder': str(write / 'escape' / 'future')}})
    with pytest.raises(PermissionError):
        service.call('project_save', {'session_id': identifier, 'expected_revision': revision, 'path': str(read / 'readonly.tlmaker')})
    assert service.sessions[identifier].revision == revision
    assert not (outside / 'new').exists() and not (read / 'readonly.tlmaker').exists()


def test_session_capacity_close_and_shutdown(environment):
    service, _, _, _ = environment
    opened = [service.call('project_create', {}) for _ in range(automation.MAX_SESSIONS)]
    with pytest.raises(ValueError, match='already open'):
        service.call('project_create', {})
    closed = opened[0]['session_id']
    assert service.call('project_close', {'session_id': closed}) == {'closed': closed}
    with pytest.raises(ValueError, match='Unknown project session'):
        service.call('project_inspect', {'session_id': closed})
    replacement = service.call('project_create', {})
    assert replacement['session_id'] != closed
    service.close()
    assert service.jobs.closed and not service.sessions
    with pytest.raises(RuntimeError, match='closed'):
        service.call('project_create', {})
    service.close()


@pytest.mark.parametrize('overwrite', [False, True])
def test_render_forwards_immutable_snapshot_and_explicit_overwrite(environment, overwrite):
    service, read, write, _ = environment
    sequence = images(read / 'photos')
    created = service.call('project_create', {'input_folder': str(sequence.directory), 'output_folder': str(write / 'out')})
    identifier, revision = created['session_id'], created['revision']
    result = service.call('render_start', {'session_id': identifier, 'expected_revision': revision, 'overwrite': overwrite})
    assert result['id'] == 'render-job'
    _, snapshot, sequences, directory, permission = service.jobs.calls[-1]
    assert sequences == (sequence,) and directory == write / 'out' and permission is overwrite
    service.call('project_edit', {'session_id': identifier, 'expected_revision': revision,
                                  'patch': {'settings': {'output_fps': 30}}})
    assert snapshot.settings.output_fps == 24
    assert service.sessions[identifier].current.settings.output_fps == 30
    service.call('project_close', {'session_id': identifier})
    assert snapshot.selected_sequences == (SequenceRef.of(sequence),)


def test_render_carries_the_exact_scoped_destinations_and_existing_files(environment):
    service, read, write, _ = environment
    sequence = images(read / 'photos')
    created = service.project_create(str(sequence.directory), str(write))
    template = "shoot-{sequence}"
    service.render_start(created['session_id'], created['revision'], overwrite=True, name_template=template)
    review = service.jobs.review
    destination, = review.paths
    assert review.template == template and destination.parent == write
    assert review.existing == ()
    destination.write_bytes(b'created after submission')
    with pytest.raises(ValueError, match="changed after review"):
        review.check(0)


def test_render_cannot_overwrite_a_project_opened_under_an_output_name(environment):
    service, read, write, _ = environment
    sequence = images(read / 'photos')
    project = Project(str(sequence.directory), str(write), selected_sequences=(SequenceRef.of(sequence),))
    path, = automation.review_outputs(project, [sequence], write).paths
    save_project(project, path)
    opened = service.project_open(str(path))
    with pytest.raises(ValueError, match="project file"):
        service.render_start(opened['session_id'], opened['revision'], overwrite=True)
    assert not service.jobs.calls
    assert load_project(path) == project


def test_preview_offline_rejection_and_status_cancel_routing(environment):
    service, read, write, _ = environment
    offline_ref = SequenceRef(str(read / 'missing'), 'A', '.png', 0, 3)
    path = write / 'offline.tlmaker'
    save_project(Project(selected_sequences=(offline_ref,)), path)
    opened = service.call('project_open', {'path': str(path)})
    with pytest.raises(ValueError, match='offline'):
        service.call('frame_preview', {'session_id': opened['session_id'], 'expected_revision': opened['revision'],
                                       'clip_id': opened['clips'][0]['id']})
    sequence = images(read / 'photos')
    ready = service.call('project_create', {'input_folder': str(sequence.directory)})
    result = service.call('frame_preview', {'session_id': ready['session_id'], 'expected_revision': ready['revision'],
                                           'clip_id': ready['clips'][0]['id'], 'output_frame': 2, 'view': 'source'})
    assert result['id'] == 'preview-job'
    assert service.jobs.calls[-1][2:] == (sequence, 2, 'source')
    assert service.call('job_status', {'job_id': 'preview-job'})['state'] == 'running'
    assert service.call('job_cancel', {'job_id': 'preview-job'})['state'] == 'cancelled'
    assert service.jobs.calls[-2:] == [('status', 'preview-job'), ('cancel', 'preview-job')]


@pytest.mark.parametrize('failure', ['outside', 'collision', 'scan_error'])
def test_failed_relink_preserves_project_catalog_ids_and_revision(environment, monkeypatch, failure):
    service, read, write, outside = environment
    a, b = images(read / 'a'), images(read / 'b')
    project = Project(selected_sequences=(SequenceRef.of(a), SequenceRef.of(b)))
    path = write / 'job.tlmaker'; save_project(project, path)
    opened = service.call('project_open', {'path': str(path)})
    session = service.sessions[opened['session_id']]
    before_project, before_catalog = session.current, session.sequences
    target = outside if failure == 'outside' else b.directory if failure == 'collision' else read / 'new'
    if failure == 'scan_error':
        images(target)
        monkeypatch.setattr(automation, 'scan_project', lambda *args, **kwargs: (_ for _ in ()).throw(OSError('scan failed')))
    args = {'session_id': opened['session_id'], 'expected_revision': opened['revision']}
    with pytest.raises((PermissionError, ValueError, OSError)):
        report = service.call('project_relink_review', {**args, 'old_path': str(a.directory), 'new_path': str(target)})
        service.call('project_relink', {**args, 'review': report['review'],
                                       'choices': {session.clip_id(SequenceRef.of(a)): str(target)}})
    assert session.current == before_project and session.sequences == before_catalog
    assert service.call('project_inspect', {'session_id': opened['session_id']}) == opened


def test_write_root_is_readable_but_read_root_is_not_writable(environment):
    service, read, write, _ = environment
    assert service.scope.read(write / 'future') == write / 'future'
    with pytest.raises(PermissionError):
        service.scope.write(read / 'future')


@pytest.mark.parametrize('revision', [None, True, -1, '0'])
def test_mutation_requires_explicit_integer_revision(environment, revision):
    service, _, write, _ = environment
    opened = service.call('project_create', {})
    with pytest.raises(ValueError, match='Expected revision'):
        service.call('project_edit', {'session_id': opened['session_id'], 'expected_revision': revision,
                                      'patch': {'output_folder': str(write / 'out')}})
    assert service.call('project_inspect', {'session_id': opened['session_id']}) == opened


def test_relink_preserves_stored_symlink_alias_for_exact_replacement(environment):
    service, read, write, _ = environment
    original = images(read / 'original')
    alias = read / 'alias'
    alias.symlink_to(original.directory, target_is_directory=True)
    relocated = images(read / 'relocated')
    reference = replace(SequenceRef.of(original), directory=str(alias))
    project = Project(input_folder=str(alias), selected_sequences=(reference,), active_sequence=reference,
                      crops=((reference, Crop(True, 1, 2, 20, 30)),), timings=((reference, Timing(trim_start=1)),))
    path = write / 'job.tlmaker'; save_project(project, path)
    opened = service.call('project_open', {'path': str(path)})
    identifier = opened['session_id']
    clip_id = opened['clips'][0]['id']
    args = {'session_id': identifier, 'expected_revision': opened['revision']}
    report = service.call('project_relink_review', {**args, 'old_path': str(alias), 'new_path': str(relocated.directory)})
    result = service.call('project_relink', {**args, 'review': report['review'],
                                           'choices': {clip_id: str(relocated.directory)}})
    expected_ref = SequenceRef.of(relocated)
    session = service.sessions[identifier]
    assert session.current.input_folder == str(relocated.directory)
    assert session.current.selected_sequences == (expected_ref,)
    assert session.current.active_sequence == expected_ref
    assert session.current.settings_for(expected_ref).crop_x == 1
    assert session.current.settings_for(expected_ref).trim_start == 1
    assert session.resolve_clip(clip_id) == expected_ref
    assert result['revision'] == opened['revision'] + 1


def test_offline_references_count_toward_clip_capacity_before_scan(environment, monkeypatch):
    service, read, write, _ = environment
    first = SequenceRef(str(read / 'offline'), 'A', '.png', 0, 3)
    second = replace(first, prefix='B')
    project = Project(selected_sequences=(first,), crops=((second, Crop()),))
    path = write / 'job.tlmaker'; save_project(project, path)
    monkeypatch.setattr(automation, 'MAX_CLIPS', 1)
    monkeypatch.setattr(automation, 'scan_project', lambda *_: pytest.fail('Oversized project reached scanner'))
    with pytest.raises(ValueError, match='at most 1 clips'):
        service.call('project_open', {'path': str(path)})
    assert not service.sessions


def test_scan_discovery_is_one_revision_and_undo_survives_noop_edit(environment):
    service, read, write, _ = environment
    first = images(read / 'photos')
    opened = service.call('project_create', {'input_folder': str(first.directory)})
    identifier = opened['session_id']
    images(first.directory, prefix='B')
    scanned = service.call('project_scan', {'session_id': identifier, 'expected_revision': opened['revision']})
    assert len(scanned['clips']) == 2 and scanned['revision'] == opened['revision'] + 1
    discovered_id = scanned['clips'][1]['id']
    undone = service.call('project_history', {'session_id': identifier, 'expected_revision': scanned['revision'], 'action': 'undo'})
    assert undone['project'] == opened['project']
    unchanged = service.call('project_edit', {'session_id': identifier, 'expected_revision': undone['revision'], 'patch': {}})
    assert unchanged == undone
    redone = service.call('project_history', {'session_id': identifier, 'expected_revision': undone['revision'], 'action': 'redo'})
    assert redone['clips'][1]['id'] == discovered_id
    saved = service.call('project_save', {'session_id': identifier, 'expected_revision': redone['revision'], 'path': str(write / 'registry.tlmaker')})
    reopened = service.call('project_open', {'path': saved['path']})
    assert [clip['id'] for clip in reopened['clips']] == [clip['id'] for clip in redone['clips']]


def test_replacement_is_explicit_atomic_and_restores_the_catalog_on_undo(environment, monkeypatch):
    service, read, write, _ = environment
    first, second = images(read / 'first'), images(read / 'second', 'B')
    empty = read / 'empty'
    empty.mkdir()
    initial = service.project_create(str(first.directory))
    sid = initial['session_id']
    saved = service.project_save(sid, initial['revision'], str(write / 'saved.tlmaker'))
    args = {'session_id': sid, 'expected_revision': saved['revision'], 'input_folder': str(second.directory)}
    with pytest.raises(ValueError, match='Confirm replacement'):
        service.call('project_scan', args)
    with pytest.raises(ValueError, match='true or false'):
        service.call('project_scan', {**args, 'replace_existing': 1})
    with pytest.raises(ValueError, match='No image sequences'):
        service.call('project_scan', {**args, 'replace_existing': True, 'input_folder': str(empty)})
    assert service.project_inspect(sid) == saved
    assert service.sessions[sid].sequences == (first,)

    replaced = service.call('project_scan', {**args, 'replace_existing': True})
    assert replaced['revision'] == saved['revision'] + 1
    assert service.sessions[sid].sequences == (second,)
    assert replaced['path'] == saved['path']
    with monkeypatch.context() as patch:
        def unavailable(*args, **kwargs):
            raise OSError('media unavailable')
        patch.setattr(automation, 'scan_project', unavailable)
        with pytest.raises(OSError, match='media unavailable'):
            service.project_history(sid, replaced['revision'], 'undo')
        patch.setattr(automation, 'scan_project', lambda *args, **kwargs: [first, first])
        with pytest.raises(ValueError, match="duplicates"):
            service.project_history(sid, replaced['revision'], 'undo')
    assert service.project_inspect(sid) == replaced
    undone = service.project_history(sid, replaced['revision'], 'undo')
    assert undone['clips'] == saved['clips']
    assert service.sessions[sid].sequences == (first,)
    redone = service.project_history(sid, undone['revision'], 'redo')
    assert redone['clips'] == replaced['clips']
    assert service.sessions[sid].sequences == (second,)
    assert load_project(saved['path']).selected_sequences == (SequenceRef.of(first),)


def test_create_never_leaves_an_unsnapshotted_shoot_in_undo_history(environment):
    service, read, _, _ = environment
    first = images(read / 'photos')
    opened = service.project_create(str(first.directory))
    sid = opened['session_id']
    (first.directory / 'A004.png').write_bytes(b"appended")
    undone = service.project_history(sid, opened['revision'], 'undo')
    assert not undone['clips']
    assert not service.sessions[sid].sequences
    redone = service.project_history(sid, undone['revision'], 'redo')
    assert redone['clips'] == opened['clips']
    assert service.sessions[sid].sequences == (first,)
    assert service.project_scan(sid, redone['revision']) == redone


def test_registry_only_offline_clip_counts_toward_limit(environment, monkeypatch):
    service, read, write, _ = environment
    first = SequenceRef(str(read / 'missing'), 'A', '.png', 0, 3)
    project = Project().with_clips((first, replace(first, prefix='B')))
    path = write / 'registry.tlmaker'
    save_project(project, path)
    monkeypatch.setattr(automation, 'MAX_CLIPS', 1)
    monkeypatch.setattr(automation, 'scan_project', lambda *_: pytest.fail('Oversized registry reached scanner'))
    with pytest.raises(ValueError, match='at most 1 clips'):
        service.call('project_open', {'path': str(path)})


def test_validation_uses_scoped_revision_checked_snapshot(environment):
    service, read, write, outside = environment
    sequence = images(read / 'photos')
    opened = service.call('project_create', {'input_folder': str(sequence.directory), 'output_folder': str(write / 'exports')})
    args = {'session_id': opened['session_id'], 'expected_revision': opened['revision']}
    result = service.call('render_validate', {**args, 'overwrite': True})
    assert result['id'] == 'validation-job'
    kind, snapshot, sequences, output, overwrite = service.jobs.calls[-1]
    assert kind == 'validation' and sequences == (sequence,) and overwrite
    assert output == write / 'exports'
    service.call('project_edit', {**args, 'patch': {'settings': {'output_fps': 30}}})
    assert snapshot.settings.output_fps == 24
    with pytest.raises(ConflictError):
        service.call('render_validate', args)
    args['expected_revision'] += 1
    with pytest.raises(PermissionError):
        service.call('render_validate', {**args, 'output_folder': str(outside)})
    assert len(service.jobs.calls) == 1
