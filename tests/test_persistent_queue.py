"""Durable delivery state and publication probes without invoking an encoder or opening photos."""
from dataclasses import replace
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from timelapse_maker import persistent_queue as queue
from timelapse_maker._storage import OUTPUT_RESERVE_BYTES
from timelapse_maker.access import FileScope
from timelapse_maker.operations import ProjectSession, apply_edit
from timelapse_maker.persistent_queue import QueueStore
from timelapse_maker.preferences import runtime_values
from timelapse_maker.rendering import RenderResult, _run_destination
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.variants import select
from test_project_sources import saved_shoot


@pytest.fixture
def delivery(saved_shoot, tmp_path):
    if shutil.disk_usage(tmp_path).free < OUTPUT_RESERVE_BYTES + 1024**2:
        pytest.skip('Storage reserve leaves no space for synthetic outputs.')
    session, _, path = saved_shoot
    session.commit(replace(session.current, output_folder=str(tmp_path / 'deliver')))
    store = QueueStore(tmp_path / 'queue')
    return session, store


def reviewed(session, store, **options):
    return store.review([session.current], session.sequences, project_path=session.file.path,
                        revision=session.revision, **options)


def fake_renderer(monkeypatch, *, hook=None):
    """Use the same private staging, final path checks and queue checkpoint hooks as the real renderer."""
    calls = []
    def render(project, sequences, destination, runner, scratch, *, review, status, **kwargs):
        completed = []
        calls.append((project, sequences, review, runtime_values().copy(), kwargs))
        for index, path in enumerate(review.paths):
            status('Rendering', index + 1, len(review.paths), path.name)
            def execute(staged, overwrite):
                staged.write_bytes(b'verified')
                return 0
            def verify(staged):
                assert staged.read_bytes() == b'verified'
            code = _run_destination(review, index, runner, execute, verify=verify)
            if code:
                return RenderResult(completed=tuple(completed), success=False, cancelled=True)
            completed.append(path)
            if hook:
                hook(index, runner)
            if runner._cancelled.is_set() and len(completed) != len(review.paths):
                return RenderResult(completed=tuple(completed), success=False, cancelled=True)
        return RenderResult(completed=tuple(completed))
    monkeypatch.setattr(queue, 'render_project', render)
    return calls


def test_source_changed_during_confirmation_cannot_enter_the_queue(delivery):
    session, store = delivery
    batch = reviewed(session, store)
    path = session.sequences[0].frames[1]
    original = path.read_bytes()
    other = path.with_suffix('.tmp')
    other.write_bytes(b'x' * len(original))
    other.replace(path)
    with pytest.raises(ValueError, match='changed after review'):
        store.enqueue(batch)
    assert not store.inspect()['jobs']


def test_output_folder_changed_during_confirmation_rejects_empty_replacement(delivery):
    session, store = delivery
    folder = Path(session.current.output_folder)
    folder.mkdir()
    batch = reviewed(session, store)
    folder.rename(folder.with_name('original-folder'))
    folder.mkdir()
    with pytest.raises(ValueError, match='folder changed'):
        store.enqueue(batch)
    assert not store.inspect()['jobs'] and not list(folder.iterdir())


def test_output_folder_swap_during_storage_check_is_not_pinned(delivery, monkeypatch):
    session, store = delivery
    folder = Path(session.current.output_folder)
    folder.mkdir()
    store.enqueue(reviewed(session, store))
    calls = fake_renderer(monkeypatch)
    def replace_folder(directory):
        assert directory == folder
        folder.rename(folder.with_name('previous'))
        folder.mkdir()
    monkeypatch.setattr(queue, 'check_output_storage', replace_folder)
    result = store.run(FFmpegRunner())
    assert not result['success'] and 'folder changed' in result['message']
    assert not calls and not list(folder.iterdir())
    assert store.inspect()['jobs'][0]['directory_id'] is None


@pytest.mark.parametrize(('format', 'mode', 'count', 'verification'), [
    ('png', 'retained', 5, 'checksums'), ('tiff', 'ticks', 29, 'checksums'),
    ('gif', 'ticks', 29, 'timing-and-checksums'),
])
def test_review_and_history_name_photo_timing_and_verification(delivery, monkeypatch, format, mode, count, verification):
    session, store = delivery
    apply_edit(session, {'variant': dict(action='duplicate', name='Artwork')})
    apply_edit(session, {'variant': dict(action='configure', kind='photos', format=format, mode=mode)})
    apply_edit(session, {'clip': 1, 'timing': {'hold_seconds': 1}})
    monkeypatch.setattr(queue, 'inspect_file', lambda *_a, **_kw: dict(width=4592, height=2584))
    project = session.current
    session.commit(replace(project, settings=replace(project.settings, crop_enabled=True,
                           crop_width=1080, crop_height=1920, custom_width=540, custom_height=960,
                           scale='custom', scale_policy='fit')))
    batch = reviewed(session, store, full_verification=True)
    job, = batch.summary()['jobs']
    settings = job['settings']
    assert settings['sizes'] == [[540, 960]]
    assert job['frames'] == count and settings['mode'] == mode
    assert settings['files'] == (1 if format == 'gif' else count)
    assert settings['verification'] == verification and not job['full_verification']
    assert settings['pixel_format'] == queue.PHOTO_OUTPUTS[format].pix_fmt
    if mode == 'retained':
        assert settings['hold_frames'] == 0 and settings['duration_seconds'] is None
        assert settings['rate'] is None and 'fps' not in queue.profile_text(settings)
    else:
        assert settings['hold_frames'] == 24 and settings['duration_seconds'] == pytest.approx(count / 24)
        assert '24 fps' in queue.profile_text(settings)
    store.enqueue(batch)
    assert QueueStore(store.root).inspect()['jobs'][0]['settings'] == settings


def test_queue_review_reports_broadcast_rate_and_unknown_dimensions_without_guessing(delivery):
    session, store = delivery
    settings = replace(session.current.settings, output_fps=24000 / 1001, rate='24000/1001')
    session.commit(replace(session.current, settings=settings))
    batch = reviewed(session, store)
    review = batch.summary()['jobs'][0]['settings']
    assert review['rate'] == '24000/1001' and review['unknown_sizes'] == 1 and not review['sizes']
    assert any('dimensions' in text for text in review['advice'])
    assert '24000/1001 fps' in queue.profile_text(review)
    changed = batch.with_verification(True)
    assert changed.summary()['jobs'][0]['settings'] == dict(review, verification='full')


def test_frozen_edit_and_policy_reopen_independent_of_later_changes(delivery, monkeypatch):
    session, store = delivery
    frozen = session.current
    preferences = dict(runtime_values(), **{'worker-threads': 2})
    monkeypatch.setattr(queue, 'runtime_values', lambda: preferences)
    batch = reviewed(session, store, full_verification=True)
    jobs = store.enqueue(batch)
    assert jobs['jobs'][0]['state'] == 'queued'
    preferences['worker-threads'] = 1
    apply_edit(session, {'clip': 1, 'timing': {'hold_seconds': 5}, 'output_folder': str(store.root.parent / 'other')})
    calls = fake_renderer(monkeypatch)
    reopened = QueueStore(store.root)
    result = reopened.run(FFmpegRunner())
    assert result['success']
    project, sequences, review, values, options = calls[0]
    assert project == frozen and sequences == session.sequences
    assert values['worker-threads'] == 2 and options['full_verification'] is True
    assert review.paths[0].parent == Path(frozen.output_folder)
    row, = reopened.inspect()['jobs']
    assert row['state'] == 'completed' and row['frames'] == 5 and row['fps'] > 0
    assert len(row['completed']) == 1
    assert Path(row['completed'][0]['path']).read_bytes() == b'verified'
    assert session.current.output_folder != project.output_folder


@pytest.mark.parametrize('change', ['original', 'replacement', 'redirect', 'low'])
def test_sources_replacements_directory_aliases_and_space_rechecked_at_restart(delivery, monkeypatch, change):
    session, store = delivery
    target = Path(reviewed(session, store).summary()['jobs'][0]['paths'][0])
    target.parent.mkdir()
    target.write_bytes(b'old')
    batch = reviewed(session, store)
    with pytest.raises(FileExistsError):
        store.enqueue(batch)
    store.enqueue(batch, overwrite=True)
    calls = fake_renderer(monkeypatch)
    if change == 'original':
        session.sequences[0].frames[1].write_bytes(b'z' * 50)
    elif change == 'replacement':
        target.write_bytes(b'new')
    elif change == 'redirect':
        folder = target.parent.with_name('elsewhere')
        target.parent.rename(folder)
        target.parent.symlink_to(folder, target_is_directory=True)
    else:
        monkeypatch.setattr(queue.shutil, 'disk_usage', lambda *_: SimpleNamespace(free=0))
    result = QueueStore(store.root).run(FFmpegRunner())
    assert not result['success'] and not calls
    assert target.read_bytes() == (b'new' if change == 'replacement' else b'old')
    assert store.inspect()['jobs'][0]['state'] == 'failed'


def test_reconcile_crash_after_publication_never_replaces_completed_file(delivery, monkeypatch):
    session, store = delivery
    row, = store.enqueue(reviewed(session, store))['jobs']
    calls = fake_renderer(monkeypatch)
    def crash(*args):
        raise OSError('stopped after publication')
    with monkeypatch.context() as patch:
        patch.setattr(queue._Delivery, 'published', crash)
        failed = store.run(FFmpegRunner())
    assert not failed['success'] and failed['jobs'][0]['state'] == 'interrupted'
    path = Path(row['paths'][0])
    inode = path.stat().st_ino
    assert path.read_bytes() == b'verified' and store.inspect()['jobs'][0]['pending']
    reopened = QueueStore(store.root)
    reopened.change('resume', row['id'])
    assert reopened.run(FFmpegRunner())['success']
    assert len(calls) == 1 and path.stat().st_ino == inode
    recovered, = reopened.inspect()['jobs']
    assert recovered['state'] == 'completed' and not recovered['pending']


@pytest.mark.parametrize('modified', [False, True])
def test_retained_photo_recovery_checks_each_file_without_republishing(delivery, monkeypatch, modified):
    session, store = delivery
    apply_edit(session, {'variant': dict(action='duplicate', name='Retained')})
    apply_edit(session, {'variant': dict(action='configure', kind='photos', format='png', mode='retained')})
    apply_edit(session, {'clip': 1, 'timing': {'hold_seconds': 1}})
    job, = store.enqueue(reviewed(session, store))['jobs']
    calls = []
    def photos(project, sequences, destination, runner, scratch, *, review, mode, **kwargs):
        assert mode == 'retained' and review.count == 5
        calls.append(destination)
        def execute(stage, overwrite):
            assert not overwrite
            clip = stage / '0001'
            clip.mkdir(parents=True)
            for i in range(review.count):
                (clip / f'{i}.png').write_bytes(bytes([i]))
            return 0
        _run_destination(review.location, 0, runner, execute)
        return RenderResult(completed=(destination,))
    def crash(*args):
        raise OSError('stopped after folder publication')
    monkeypatch.setattr(queue, 'render_photos', photos)
    with monkeypatch.context() as patch:
        patch.setattr(queue._Delivery, 'published', crash)
        result = store.run(FFmpegRunner())
    assert result['jobs'][0]['state'] == 'interrupted'
    folder = Path(job['paths'][0])
    image = folder / '0001' / '2.png'
    inode = image.stat().st_ino
    if modified:
        image.write_bytes(b'x')  # Neither folder identity nor file length changed.
    reopened = QueueStore(store.root)
    reopened.change('resume', job['id'])
    result = reopened.run(FFmpegRunner())
    assert result['success'] == (not modified)
    assert result['completed'] == ([] if modified else job['paths'])
    assert calls == [folder] and image.stat().st_ino == inode
    assert image.read_bytes() == (b'x' if modified else b'\x02')


@pytest.mark.parametrize('point', ['checkpoint', 'terminal', 'after-index-rename'])
def test_index_failure_retains_all_verified_paths_without_automatic_retry(delivery, monkeypatch, point):
    session, store = delivery
    first, = store.enqueue(reviewed(session, store))['jobs']
    other = replace(session.current, output_folder=str(store.root.parent / 'second'))
    second = store.enqueue(store.review([other], session.sequences))['jobs'][-1]
    later = replace(session.current, output_folder=str(store.root.parent / 'later'))
    third = store.enqueue(store.review([later], session.sequences))['jobs'][-1]
    calls = fake_renderer(monkeypatch)
    write = store._write
    def fail_index(index):
        row = index['jobs'][1]
        if point == 'checkpoint' and row['completed'] and row['state'] == 'verifying':
            raise OSError('checkpoint write failed')
        if point == 'terminal' and row['state'] == 'completed':
            raise OSError('terminal write failed')
        write(index)
        if point == 'after-index-rename' and row['state'] == 'completed':
            raise queue.PublishedFileError(5, 'index directory sync failed', str(store.index))
    monkeypatch.setattr(store, '_write', fail_index)
    result = store.run(FFmpegRunner())
    assert not result['success'] and not result['cancelled']
    assert result['jobs'][-1]['state'] == 'interrupted'
    assert 'failed' in result['message'] and result['completed'] == first['paths'] + second['paths']
    assert len(calls) == 2 and not Path(third['paths'][0]).exists()
    path = Path(second['paths'][0])
    inode = path.stat().st_ino
    reopened = QueueStore(store.root)
    _, recovered, waiting = reopened.inspect()['jobs']
    assert waiting['state'] == 'queued'
    if point == 'after-index-rename':
        assert recovered['state'] == 'completed'
    else:
        assert recovered['state'] == 'interrupted'
        reopened.change('resume', recovered['id'])
        resumed = reopened.run(FFmpegRunner(), identifier=recovered['id'])
        assert resumed['success'] and resumed['completed'] == second['paths']
    assert len(calls) == 2 and path.stat().st_ino == inode


def test_resume_does_not_report_an_altered_checkpoint_as_complete(delivery, monkeypatch):
    session, store = delivery
    apply_edit(session, {'duplicate_edit': 1})
    row, = store.enqueue(reviewed(session, store))['jobs']
    calls = fake_renderer(monkeypatch, hook=lambda index, runner: runner.cancel())
    assert store.run(FFmpegRunner())['completed'] == row['paths'][:1]
    path = Path(row['paths'][0])
    path.write_bytes(b'changed outside the queue')
    store.change('resume', row['id'])
    result = store.run(FFmpegRunner())
    assert not result['success'] and not result['completed'] and 'changed' in result['message']
    assert len(calls) == 1 and path.read_bytes() == b'changed outside the queue'


def test_cancel_after_first_output_resumes_only_incomplete_outputs(delivery, monkeypatch):
    session, store = delivery
    apply_edit(session, {'duplicate_edit': 1})
    row, = store.enqueue(reviewed(session, store))['jobs']
    first, second = map(Path, row['paths'])
    calls = fake_renderer(monkeypatch, hook=lambda index, runner: runner.cancel())
    result = store.run(FFmpegRunner())
    assert result['cancelled'] and not result['success'] and result['completed'] == [str(first)]
    assert first.is_file() and not second.exists()
    before = first.stat().st_ino
    store.change('resume', row['id'])
    assert store.run(FFmpegRunner())['success']  # cancellation after final publication is too late
    assert first.stat().st_ino == before and second.is_file()
    assert len(calls) == 2 and calls[1][2].paths == (second,)


@pytest.mark.parametrize('action', ['pause', 'cancel'])
@pytest.mark.parametrize('waiting', [False, True])
def test_stop_after_last_publication_never_starts_another_job(delivery, monkeypatch, action, waiting):
    session, store = delivery
    first, = store.enqueue(reviewed(session, store))['jobs']
    if waiting:
        other = replace(session.current, output_folder=str(store.root.parent / 'next'))
        second = store.enqueue(store.review([other], session.sequences))['jobs'][-1]
    calls = fake_renderer(monkeypatch)
    write = queue._Delivery._write
    def stop_after_monitor(job, **fields):
        if job.identifier == first['id'] and fields.get('state') == 'completed':
            assert job.stop.is_set()
            QueueStore(store.root).change(action, job.identifier)
        write(job, **fields)
    monkeypatch.setattr(queue._Delivery, '_write', stop_after_monitor)
    runner = FFmpegRunner()
    result = store.run(runner)
    assert runner._cancelled.is_set() and len(calls) == 1
    assert result['success'] == (not waiting) and result['cancelled'] is waiting
    assert result['completed'] == first['paths']
    assert Path(first['paths'][0]).read_bytes() == b'verified'
    jobs = QueueStore(store.root).inspect()['jobs']
    assert jobs[0]['state'] == 'completed' and not jobs[0]['request']
    if waiting:
        assert jobs[1]['state'] == 'queued' and not Path(second['paths'][0]).exists()


def test_queue_run_text_reports_only_the_completed_paths_after_stop(delivery, monkeypatch, capsys):
    from timelapse_maker import cli
    session, store = delivery
    apply_edit(session, {'duplicate_edit': 1})
    row, = store.enqueue(reviewed(session, store))['jobs']
    first, second = row['paths']
    fake_renderer(monkeypatch, hook=lambda index, runner: runner.cancel())
    assert cli.main(['queue-run', '--queue-dir', str(store.root)]) == 130
    lines = capsys.readouterr().out.splitlines()
    assert f'Completed · {first}' in lines
    assert all(second not in line for line in lines)


def test_pause_after_publication_intent_keeps_prior_target_and_resumes(delivery, monkeypatch):
    session, store = delivery
    target = Path(reviewed(session, store).summary()['jobs'][0]['paths'][0])
    target.parent.mkdir()
    target.write_bytes(b'old')
    row, = store.enqueue(reviewed(session, store), overwrite=True)['jobs']
    fake_renderer(monkeypatch)
    original = queue._Delivery.before_publish
    def pause(job, stage, destination):
        original(job, stage, destination)
        store.change('pause', job.identifier)
        job._write(message='Request received.')
    with monkeypatch.context() as patch:
        patch.setattr(queue._Delivery, 'before_publish', pause)
        result = store.run(FFmpegRunner())
    assert result['jobs'][0]['state'] == 'paused'
    assert target.read_bytes() == b'old' and store.inspect()['jobs'][0]['pending'] is None
    store.change('resume', row['id'])
    assert store.run(FFmpegRunner())['success'] and target.read_bytes() == b'verified'


def test_damaged_checkpoint_outside_job_fails_before_reading_any_output(delivery):
    session, store = delivery
    index = store.enqueue(reviewed(session, store))
    index['jobs'][0]['pending'] = dict(path=str(store.index), identity=[0] * 4, checksum='ab' * 32)
    store._write(index)
    with pytest.raises(ValueError, match='damaged'):
        QueueStore(store.root).inspect()


def test_duplicate_rechecks_permissions_reorder_pause_and_remove_preserve_outputs(delivery, monkeypatch):
    session, store = delivery
    base = reviewed(session, store)
    state = store.enqueue(base)
    first, = state['jobs']
    with pytest.raises(ValueError, match='same output'):
        store.duplicate_review(first['id'], session.current.output_folder)
    duplicate = store.duplicate_review(first['id'], store.root.parent / 'alternate')
    second = store.enqueue(duplicate)['jobs'][1]
    with pytest.raises(ValueError, match='queue changed'):
        store.change('move', second['id'], index=0, expected_revision=state['revision'])
    assert store.change('move', second['id'], index=0)['jobs'][0]['id'] == second['id']
    store.change('pause', first['id'])
    calls = fake_renderer(monkeypatch)
    assert store.run(FFmpegRunner())['success']
    assert len(calls) == 1 and store.inspect()['jobs'][1]['state'] == 'paused'
    store.change('remove', second['id'])
    assert Path(second['paths'][0]).is_file()
    assert store.change('cancel', first['id'])['jobs'][0]['state'] == 'cancelled'


def test_variant_dependencies_and_cross_job_collisions(delivery):
    session, store = delivery
    proxy = apply_edit(session, {'variant': {'action': 'proxy', 'name': 'Proxy'}})
    master = select(proxy, 'master')
    collides = replace(proxy, output_folder=master.output_folder)
    # The profiles have different extensions on some masters. Use two independent identical variants for collision.
    independent = apply_edit(ProjectSession(master), {'variant': {'action': 'duplicate', 'name': 'Another'}})
    with pytest.raises(ValueError, match='same output'):
        store.review([master, replace(independent, output_folder=master.output_folder)], session.sequences)
    batch = store.review([proxy, master], session.sequences)
    one, two = store.enqueue(batch)['jobs']
    assert one['variant_id'] == 'master' and two['dependencies'] == [one['id']]
    with pytest.raises(ValueError, match='master'):
        store.change('move', two['id'], index=0)
    with pytest.raises(ValueError, match='dependent'):
        store.change('remove', one['id'])


@pytest.mark.parametrize('removed', [True, False])
def test_duplicate_of_linked_proxy_keeps_exact_master_or_rejects_stale_review(delivery, removed):
    session, store = delivery
    proxy = apply_edit(session, {'variant': {'action': 'proxy', 'name': 'For Resolve'}})
    master = select(proxy, 'master')
    one, two = store.enqueue(store.review([master, proxy], session.sequences))['jobs']
    batch = store.duplicate_review(two['id'], store.root.parent / 'proxy-copy')
    store.change('remove', two['id'])
    if removed:
        store.change('remove', one['id'])
        with pytest.raises(ValueError, match='existing delivery'):
            store.enqueue(batch)
        assert not store.inspect()['jobs']
    else:
        linked = store.enqueue(batch)['jobs'][-1]
        assert linked['dependencies'] == [one['id']]
        with pytest.raises(ValueError, match='master'):
            store.change('move', linked['id'], index=0)
        refused = store.run(FFmpegRunner(), identifier=linked['id'])
        assert not refused['success'] and 'master' in refused['message']


def test_review_stops_allocating_snapshots_when_storage_budget_is_reached(delivery, monkeypatch):
    session, store = delivery
    seen = []
    def freeze(*args, **kwargs):
        seen.append(True)
        return b'123456'
    monkeypatch.setattr(queue, 'MAX_STORAGE', 10)
    monkeypatch.setattr(queue, '_freeze', freeze)
    with pytest.raises(ValueError, match='queue storage'):
        store.review([session.current] * 64, session.sequences)
    assert len(seen) == 2 and not store.inspect()['jobs']


def test_refresh_after_success_never_reserves_the_worker(delivery, monkeypatch):
    session, store = delivery
    store.enqueue(reviewed(session, store))
    fake_renderer(monkeypatch)
    result = store.run(FFmpegRunner())
    assert result['success']
    def competing_worker(*args, **kwargs):
        raise AssertionError('A completed queue refresh cannot claim the worker.')
    with monkeypatch.context() as patch:
        patch.setattr(store, '_worker', competing_worker)
        assert store.inspect()['revision'] == result['queue_revision']
    with store.completed_guard(result['queue_revision']) as available:
        assert available


def test_abandoned_active_state_and_untrusted_snapshot_are_not_autorun(delivery, monkeypatch):
    session, store = delivery
    row, = store.enqueue(reviewed(session, store))['jobs']
    store._update(row['id'], state='rendering')
    with store._worker() as active:
        assert active
        assert QueueStore(store.root).inspect()['jobs'][0]['state'] == 'rendering'
        with pytest.raises(ValueError, match='already running'):
            QueueStore(store.root).run(FFmpegRunner())
    reopened = QueueStore(store.root)
    assert reopened.inspect()['jobs'][0]['state'] == 'interrupted'
    (store.root / (row['id'] + '.json')).write_text('{}')
    reopened.change('resume', row['id'])
    calls = fake_renderer(monkeypatch)
    assert not reopened.run(FFmpegRunner())['success'] and not calls
    assert 'damaged' in reopened.inspect()['jobs'][0]['message']


@pytest.mark.parametrize('state', ['checking', 'rendering', 'verifying'])
def test_cli_resume_recovers_abandoned_job_without_prior_list(delivery, monkeypatch, capsys, state):
    from timelapse_maker import cli
    session, store = delivery
    row, = store.enqueue(reviewed(session, store))['jobs']
    store._update(row['id'], state=state)
    calls = fake_renderer(monkeypatch)
    with store._worker() as active:
        assert active
        with pytest.raises(ValueError, match='Stop an active job'):
            QueueStore(store.root).change('resume', row['id'])
    assert cli.main(['queue-resume', row['id'], '--json', '--queue-dir', str(store.root)]) == 0
    resumed, = json.loads(capsys.readouterr().out)['jobs']
    assert resumed['state'] == 'queued' and not calls and not Path(row['paths'][0]).exists()


@pytest.mark.parametrize('operation', ['run', 'change', 'enqueue'])
def test_crash_recovery_invalidates_stale_mutation_revision(delivery, monkeypatch, operation):
    session, store = delivery
    row, = store.enqueue(reviewed(session, store))['jobs']
    other = replace(session.current, output_folder=str(store.root.parent / 'other'))
    batch = store.review([other], session.sequences)
    store._update(row['id'], state='rendering')
    with store._worker() as active:
        assert active
        revision = store.inspect()['revision']
    calls = fake_renderer(monkeypatch)
    reopened = QueueStore(store.root)
    with pytest.raises(ValueError, match='queue changed'):
        if operation == 'change':
            reopened.change('resume', row['id'], expected_revision=revision)
        elif operation == 'enqueue':
            reopened.enqueue(batch, expected_revision=revision)
        else:
            reopened.run(FFmpegRunner(), expected_revision=revision)
    result = reopened.inspect()
    assert result['revision'] == revision + 1 and not calls
    interrupted, = result['jobs']
    assert interrupted['state'] == 'interrupted' and not interrupted['request']


def test_scope_rechecked_when_opening_shared_queue(delivery):
    session, store = delivery
    store.enqueue(reviewed(session, store))
    outside = FileScope([], [store.root])
    with pytest.raises(PermissionError):
        QueueStore(store.root, scope=outside).inspect()


def test_scoped_queue_changes_cannot_return_other_projects_outside_the_read_roots(delivery):
    from test_project_sources import shoot
    from timelapse_maker.project import Project, SequenceRef

    session, store = delivery
    output = Path(session.current.output_folder)
    output.mkdir()
    first, = store.enqueue(store.review([session.current], session.sequences))['jobs']
    scoped = QueueStore(store.root, scope=FileScope([session.current.input_folder], [store.root, output]))
    batch = scoped.review([replace(session.current, output_folder=str(output / 'copy'))], session.sequences)
    other = shoot(store.root.parent / 'private')
    project = Project(input_folder=str(other.directory), output_folder=str(output / 'other'),
                      selected_sequences=(SequenceRef.of(other),))
    state = store.enqueue(store.review([project], [other]))
    state = store.change('cancel', state['jobs'][1]['id'])
    with pytest.raises(PermissionError):
        scoped.change('pause', first['id'])
    with pytest.raises(PermissionError):
        scoped.enqueue(batch)
    assert store.inspect() == state


def test_duplicate_of_linked_proxy_rejects_replaced_source_with_same_length(delivery):
    session, store = delivery
    proxy = apply_edit(session, {'variant': {'action': 'proxy', 'name': 'For Resolve'}})
    _, row = store.enqueue(store.review([select(proxy, 'master'), proxy], session.sequences))['jobs']
    original = session.sequences[0].frames[1]  # Unsampled by the project manifest.
    change = original.with_suffix('.tmp')
    change.write_bytes(b'x' * original.stat().st_size)
    change.replace(original)
    with pytest.raises(ValueError, match='linked master'):
        store.duplicate_review(row['id'], store.root.parent / 'new-proxy')


@pytest.mark.parametrize('replace_master', [False, True])
def test_proxy_publication_rechecks_the_corresponding_master(delivery, monkeypatch, replace_master):
    session, store = delivery
    apply_edit(session, {'duplicate_edit': 1})
    proxy = apply_edit(session, {'variant': {'action': 'proxy', 'name': 'For Resolve'}})
    one, two = store.enqueue(store.review([select(proxy, 'master'), proxy], session.sequences))['jobs']
    fake_renderer(monkeypatch)
    assert store.run(FFmpegRunner(), identifier=one['id'])['success']
    proof = queue._proof
    original = Path(one['paths'][1])
    def during_hash(stage, cancelled, *, sync=False):
        checksum = proof(stage, cancelled, sync=sync)
        if sync and replace_master:
            original.write_bytes(b'changed while the proxy was rendering')
        return checksum
    monkeypatch.setattr(queue, '_proof', during_hash)
    result = store.run(FFmpegRunner(), identifier=two['id'])
    assert Path(two['paths'][0]).is_file()
    if replace_master:
        assert not result['success'] and 'master changed' in result['message']
        assert not Path(two['paths'][1]).exists()
    else:
        assert result['success'] and Path(two['paths'][1]).is_file()


def test_linked_proxy_refuses_a_replaced_or_missing_master(delivery, monkeypatch):
    session, store = delivery
    proxy = apply_edit(session, {'variant': {'action': 'proxy', 'name': 'For Resolve'}})
    master = select(proxy, 'master')
    one, two = store.enqueue(store.review([master, proxy], session.sequences))['jobs']
    calls = fake_renderer(monkeypatch)
    assert store.run(FFmpegRunner(), identifier=one['id'])['success']
    Path(one['paths'][0]).write_bytes(b'user edited master')
    result = store.run(FFmpegRunner(), identifier=two['id'])
    assert not result['success'] and 'master changed' in result['message']
    assert len(calls) == 1


def test_atomic_index_failure_cleans_own_staged_job_files(delivery, monkeypatch):
    session, store = delivery
    batch = reviewed(session, store)
    before = set(store.root.iterdir())
    def fail(_index):
        raise OSError('disk error while updating queue')
    monkeypatch.setattr(store, '_write', fail)
    with pytest.raises(OSError, match='disk error'):
        store.enqueue(batch)
    assert set(store.root.iterdir()) == before and not store.inspect()['jobs']


@pytest.mark.parametrize('state', ['queued', 'failed', 'cancelled'])
def test_hardlinked_original_in_different_project_blocked_across_jobs(delivery, state):
    from test_project_sources import shoot
    from timelapse_maker.project import Project, SequenceRef
    from timelapse_maker.relink import capture_sources
    session, store = delivery
    first, = store.enqueue(reviewed(session, store))['jobs']
    if state != 'queued':
        store._update(first['id'], state=state)
    outside = shoot(store.root.parent / 'other')
    project = Project(input_folder=str(outside.directory), output_folder=str(store.root.parent / 'second'),
                      selected_sequences=(SequenceRef.of(outside),))
    project = capture_sources(project, [outside])
    output = Path(store.review([project], [outside]).summary()['jobs'][0]['paths'][0])
    output.parent.mkdir()
    output.hardlink_to(session.sequences[0].frames[0])
    with pytest.raises(ValueError, match='source frame'):
        store.review([project], [outside])


def test_replacement_is_rechecked_against_projects_added_while_stopped(delivery, monkeypatch):
    session, store = delivery
    target = Path(reviewed(session, store).summary()['jobs'][0]['paths'][0])
    target.parent.mkdir()
    target.write_bytes(b'old delivery')
    first, = store.enqueue(reviewed(session, store), overwrite=True)['jobs']
    store.change('cancel', first['id'])
    later = replace(session.current, output_folder=str(store.root.parent / 'other'))
    store.enqueue(store.review([later], session.sequences, project_path=target))
    store.change('resume', first['id'])
    calls = fake_renderer(monkeypatch)
    result = store.run(FFmpegRunner(), identifier=first['id'])
    assert not result['success'] and 'project file' in result['message']
    assert target.read_bytes() == b'old delivery' and not calls


@pytest.mark.parametrize('change', ['other-source', 'selected-source', 'stage'])
def test_replacement_rechecked_after_stage_hash(delivery, monkeypatch, change):
    from test_project_sources import shoot
    from timelapse_maker.project import Project, SequenceRef
    from timelapse_maker.relink import capture_sources

    session, store = delivery
    target = Path(reviewed(session, store).summary()['jobs'][0]['paths'][0])
    target.parent.mkdir()
    target.write_bytes(b'old delivery')
    first, = store.enqueue(reviewed(session, store), overwrite=True)['jobs']
    other = shoot(store.root.parent / 'other')
    project = Project(input_folder=str(other.directory), output_folder=str(store.root.parent / 'second'),
                      selected_sequences=(SequenceRef.of(other),))
    store.enqueue(store.review([capture_sources(project, [other])], [other]))
    proof = queue._proof
    changed = []

    def during_hash(stage, cancelled, *, sync=False):
        digest = proof(stage, cancelled, sync=sync)
        if sync:
            changed.append(stage)
            if change == 'other-source':
                photo = other.frames[0]
                photo.rename(photo.with_suffix('.original'))
                photo.symlink_to(target)
            elif change == 'selected-source':
                session.sequences[0].frames[0].write_bytes(b'edited during verification')
            else:
                stage.write_bytes(b'changed after hash')
        return digest

    monkeypatch.setattr(queue, '_proof', during_hash)
    fake_renderer(monkeypatch)
    result = store.run(FFmpegRunner(), identifier=first['id'])
    assert changed and not result['success']
    if change == 'other-source':
        assert 'source frame' in result['message']
    assert target.read_bytes() == b'old delivery' and not changed[0].exists()
    row = store.inspect()['jobs'][0]
    assert row['pending'] is None and not row['completed']


def test_history_limit_applies_after_run_without_waiting_for_new_jobs(delivery, monkeypatch):
    session, store = delivery
    monkeypatch.setattr(queue, 'MAX_HISTORY', 2)
    fake_renderer(monkeypatch)
    jobs = []
    for n in range(3):
        project = replace(session.current, output_folder=str(store.root.parent / f'out-{n}'))
        jobs.append(store.enqueue(store.review([project], session.sequences))['jobs'][-1])
    assert store.run(FFmpegRunner())['success']
    assert [row['id'] for row in store.inspect()['jobs']] == [row['id'] for row in jobs[1:]]
    assert not (store.root / (jobs[0]['id'] + '.json')).exists()
    assert all(Path(row['paths'][0]).is_file() for row in jobs)
