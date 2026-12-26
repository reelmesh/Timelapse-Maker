"""Portable handoff data and atomic publication using deterministic stand-ins for the verified media jobs."""
from concurrent.futures import CancelledError
from dataclasses import replace
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest

from timelapse_maker import _scratch, cli, rendering, resolve_handoff as handoff
from timelapse_maker._storage import OUTPUT_RESERVE_BYTES
from timelapse_maker.automation import AutomationService
from timelapse_maker.engine import BROADCAST_RATES
from timelapse_maker.rendering import RenderResult
from timelapse_maker.resolve_interchange import Clock
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.variants import edit_variant
from test_jobs import finish
from test_project_sources import saved_shoot


@pytest.fixture
def reviewed(saved_shoot, monkeypatch, tmp_path):
    session, _, path = saved_shoot
    monkeypatch.setattr(handoff, 'inspect_file', lambda *_a, **_kw: dict(width=4592, height=2584))
    monkeypatch.setattr(handoff, 'native_executable', lambda: Path('/mock/native'))
    def review(project=None, **options):
        return handoff.review_handoff(project or session.current, session.sequences, tmp_path / 'Resolve',
                                      revision=session.revision, project_path=path, **options)
    return review


@pytest.fixture
def movies(reviewed, monkeypatch, tmp_path):
    if shutil.disk_usage(tmp_path).free < OUTPUT_RESERVE_BYTES + 512 * 1024**2:
        pytest.skip('Insufficient reserve for the handoff estimates.')
    calls = []
    def render(project, sequences, directory, runner, scratch, *, review, full_verification, **kwargs):
        calls.append((project, review, full_verification))
        assert not review.existing
        for path in review.paths:
            path.write_bytes(project.settings.codec_id.encode())
        return RenderResult(completed=review.paths)
    def photos(project, sequences, destination, runner, scratch, *, review, **kwargs):
        destination.mkdir()
        for clip in review.clips:
            (destination / clip.directory).mkdir()
            for number in range(1, clip.count + 1):
                (destination / (clip.pattern('png') % number)).write_bytes(b'verified')
        (destination / 'frames.csv').write_text('path,clip_id\n')
        (destination / 'manifest.json').write_text(json.dumps(review.summary()))
        return RenderResult(completed=review.paths)
    monkeypatch.setattr(handoff, 'render_project', render)
    monkeypatch.setattr(handoff, 'render_photos', photos)
    return calls


def test_preflight_is_read_only_binds_every_choice_and_preserves_privacy(reviewed, saved_shoot, tmp_path):
    session, _, _ = saved_shoot
    settings = replace(session.current.settings, metadata_mode='custom', metadata_comment='private comment',
                       output_basename='private name', codec_id='av1_webm')
    project = replace(session.current, settings=settings, notes='private note')
    plan = reviewed(project)
    assert not plan.destination.exists()
    assert reviewed(project) == plan
    for changes in (dict(profile='dnxhr'), dict(edition='studio'), dict(proxies=False), dict(photos=True),
                    dict(formats=['otio']), dict(full_verification=True)):
        assert reviewed(project, **changes).token != plan.token
    data = json.loads(plan.document)
    summary = plan.summary()
    assert 'private' not in plan.document.decode() and str(tmp_path) not in json.dumps(summary)
    assert any('AV1' in warning for warning in summary['warnings'])
    assert summary['clips'] == summary['masters'] == summary['proxies'] == 1
    assert summary['rate'] == '24' and summary['timecode'] == '00:00:00:00'
    assert summary['estimated_bytes'] > 0 and summary['photos'] == 0
    assert data['assets'][0]['size'] == [4592, 2584] and data['assets'][0]['proxy_size'] == [1920, 1080]
    assert summary['master_sizes'] == [[4592, 2584]] and summary['proxy_sizes'] == [[1920, 1080]]
    assert summary['sample_assets'] == data['assets']
    assert summary['marker_status'] == {'mapped': 2, 'excluded': 0, 'ambiguous': 0}
    assert project.settings.metadata_comment == 'private comment'
    with pytest.raises(CancelledError):
        reviewed(cancelled=lambda: True)
    with pytest.raises(ValueError):
        reviewed(formats=['otio', 'otio'])
    with pytest.raises(ValueError):
        reviewed(edition='other')
    with pytest.raises(ValueError):
        reviewed(proxies=1)


def test_summary_samples_are_bounded_and_keep_paired_relative_paths(reviewed):
    plan = reviewed()
    data = json.loads(plan.document)
    asset = data['assets'][0]
    data['assets'] = [dict(asset, size=[4600 + 2 * i, 2584], proxy_size=[1920 + 2 * i, 1080])
                      for i in range(10)]
    summary = replace(plan, document=json.dumps(data).encode()).summary()
    assert summary['master_size_count'] == summary['proxy_size_count'] == 10
    assert len(summary['master_sizes']) == len(summary['proxy_sizes']) == 3
    assert summary['sample_assets'] == data['assets'][:3]


@pytest.mark.parametrize('policy', ['fit', 'limit', 'crop', 'pad', 'legacy'])
def test_small_custom_canvas_never_upscales_the_proxy(reviewed, saved_shoot, policy):
    session, _, _ = saved_shoot
    settings = replace(session.current.settings, scale='custom', custom_width=640, custom_height=640,
                       scale_policy=policy)
    item, = json.loads(reviewed(replace(session.current, settings=settings)).document)['assets']
    assert item['size'] == item['proxy_size'] and max(item['size']) <= 640


@pytest.mark.parametrize(('policy', 'size'), [('fit', [640, 400]), ('limit', [320, 200])])
def test_explicit_fit_and_no_upscale_remain_distinct_for_a_small_custom_canvas(
        reviewed, saved_shoot, monkeypatch, policy, size):
    session, _, _ = saved_shoot
    monkeypatch.setattr(handoff, 'inspect_file', lambda *_a, **_kw: dict(width=320, height=200))
    settings = replace(session.current.settings, scale='custom', custom_width=640, custom_height=640,
                       scale_policy=policy)
    item, = reviewed(replace(session.current, settings=settings)).summary()['sample_assets']
    assert item['size'] == item['proxy_size'] == size


@pytest.mark.parametrize('combined', [False, True])
def test_original_small_takes_keep_their_dimensions_in_both_passes(
        reviewed, saved_shoot, movies, monkeypatch, combined):
    session, _, _ = saved_shoot
    monkeypatch.setattr(handoff, 'inspect_file', lambda *_a, **_kw: dict(width=320, height=200))
    project = session.current.duplicate_edit(session.current.selected_sequences[0])
    plan = reviewed(replace(project, combine_sequences=combined))
    assert plan.summary()['master_sizes'] == plan.summary()['proxy_sizes'] == [[320, 200]]
    result = handoff.publish_handoff(plan, FFmpegRunner())
    assert result.success, result.message
    assert len(movies) == 2
    assert movies[0][0].settings.scale == 'original'
    assert movies[1][0].settings.scale_policy == 'limit'
    assert all(len(item.selected_sequences) == 2 for item, _, _ in movies)


def test_small_cropped_edit_alongside_full_master_uses_its_own_proxy_size(reviewed, saved_shoot, movies):
    from timelapse_maker.project import Crop
    session, _, _ = saved_shoot
    project = session.current.duplicate_edit(session.current.selected_sequences[0])
    full, small = project.selected_sequences
    plan = reviewed(replace(project, crops=((small, Crop(True, 40, 20, 320, 240)),)))
    first, second = plan.summary()['sample_assets']
    assert first['size'] == [4592, 2584] and first['proxy_size'] == [1920, 1080]
    assert second['size'] == second['proxy_size'] == [320, 240]
    result = handoff.publish_handoff(plan, FFmpegRunner())
    assert result.success, result.message
    assert len(movies) == 2
    assert movies[1][0].selected_sequences == (full, small) and movies[1][0].settings.scale_policy == 'limit'
    for asset in (first, second):
        assert (plan.destination / asset['proxy']).is_file()


@pytest.mark.parametrize('vertical', [False, True])
def test_linked_proxy_selection_uses_its_parent_for_review_and_delivery(reviewed, saved_shoot, movies, vertical):
    session, _, _ = saved_shoot
    parent = session.current
    if vertical:
        parent = edit_variant(parent, {'action': 'duplicate', 'name': 'Private vertical edit'})
        parent = replace(parent, settings=replace(parent.settings, scale='custom', scale_policy='crop',
                                                  custom_width=2160, custom_height=3840))
    proxy = edit_variant(parent, {'action': 'proxy', 'name': 'Private proxy'})
    plan = reviewed(proxy)
    summary = plan.summary()
    assert summary['master_sizes'] == [[2160, 3840] if vertical else [4592, 2584]]
    assert summary['proxy_sizes'] == [[1080, 1920] if vertical else [1920, 1080]]
    assert any('parent output' in warning for warning in summary['warnings'])
    assert not any('Private' in warning for warning in summary['warnings'])
    assert plan.project.active_variant == proxy.active_variant
    assert plan.token != reviewed(parent).token
    result = handoff.publish_handoff(plan, FFmpegRunner())
    assert result.success, result.message
    assert [project.settings for project, _, _ in movies] == [
        handoff.delivery_project(parent, 'prores', proxy=linked).settings for linked in (False, True)]


def test_matching_vertical_custom_canvas_and_exact_rate_are_preserved(reviewed, saved_shoot):
    session, _, _ = saved_shoot
    rate = '24000/1001'
    settings = replace(session.current.settings, rate=rate, output_fps=BROADCAST_RATES[rate], codec_id='prores_mov',
                       scale='custom', custom_width=2160, custom_height=3840, scale_policy='crop',
                       timecode='01:00:00:00')
    project = replace(session.current, settings=settings)
    plan = reviewed(project, profile='dnxhr', edition='studio')
    item, = json.loads(plan.document)['assets']
    assert item['size'] == [2160, 3840] and item['proxy_size'] == [1080, 1920]
    for proxy, expected in ((False, 'dnxhr_hqx_mov'), (True, 'dnxhr_lb_mov')):
        output = handoff.delivery_project(project, 'dnxhr', proxy=proxy).settings
        assert output.codec_id == expected and output.timecode == settings.timecode
        assert output.rate == rate and output.scale_policy == 'crop'
    assert plan.summary()['rate'] == rate and plan.summary()['timecode'] == '01:00:00:00'
    with pytest.raises(ValueError, match='Decimal'):
        reviewed(replace(project, settings=replace(settings, rate='', output_fps=23.976, timecode='')))


@pytest.mark.parametrize('rate,minute,ten,offset', [
    ('30000/1001', '00:01:00;02', 17982, 1800),
    ('60000/1001', '00:01:00;04', 35964, 3600),
])
def test_drop_frame_labels_skip_correct_numbers_except_tenth_minute(rate, minute, ten, offset):
    clock = Clock(Fraction(rate), '00:00:00;00')
    assert clock.label(offset) == minute
    assert clock.label(ten) == '00:10:00;00'
    assert Clock(clock.rate, minute).start == offset
    assert Clock(clock.rate, minute).label(ten - offset) == '00:10:00;00'


def test_marker_status_distinguishes_excluded_skipped_replaced_and_repeated(reviewed, saved_shoot):
    session, _, _ = saved_shoot
    ref, = session.current.selected_sequences
    project = session.current.with_markers(ref, range(5))
    settings = replace(project.settings, trim_cuts=((1, 2),), hold_seconds=0.25)
    data = json.loads(reviewed(replace(project, settings=settings)).document)
    assert data['frames'] == 10
    assert data['markers'][1]['status'] == 'excluded'
    assert data['markers'][2]['asset_tick'] == 1
    assert data['markers'][-1]['duration'] == 7
    settings = replace(project.settings, retime_enabled=True, retime_speed=2.)
    data = json.loads(reviewed(replace(project, settings=settings)).document)
    assert data['markers'][1]['reason'] == 'skipped by retiming'
    assert data['markers'][2]['asset_tick'] == 1
    repaired = replace(project.settings, gap_repairs=((1, 'blend', 0, 2),))
    project = replace(project.duplicate_edit(ref).with_included(ref, False), settings=repaired)
    data = json.loads(reviewed(project).document)
    assert data['markers'][1]['reason'] == 'clip excluded'
    assert data['markers'][6]['status'] == 'ambiguous'
    assert reviewed(project).summary()['marker_status'] == {'mapped': 4, 'excluded': 5, 'ambiguous': 1}
    denoised = replace(project, settings=replace(repaired, denoise_enabled=True))
    assert reviewed(denoised).summary()['marker_status'] == {'mapped': 0, 'excluded': 5, 'ambiguous': 5}
    assert data['clips'][0]['source_id'] == project.clips[0].id
    assert data['clips'][0]['clip_id'] == project.clips[1].id


@pytest.mark.parametrize('combined', [False, True])
def test_atomic_relocatable_folder_with_matching_media_and_ordered_interchange(
        reviewed, saved_shoot, movies, tmp_path, combined):
    session, _, _ = saved_shoot
    project = session.current.duplicate_edit(session.current.selected_sequences[0])
    rate = '24000/1001'
    settings = replace(project.settings, codec_id='prores_mov', timecode='01:00:00:00', rate=rate,
                       output_fps=BROADCAST_RATES[rate], metadata_mode='custom', metadata_comment='private',
                       output_basename='private')
    project = replace(project, settings=settings, combine_sequences=combined, notes='private')
    plan = reviewed(project, photos=True, full_verification=True)
    result = handoff.publish_handoff(plan, FFmpegRunner())
    assert result.success and result.completed == (plan.destination,), result
    assert len(movies) == 2 and all(full and item.settings.metadata_mode == 'none' for item, _, full in movies)
    moved = plan.destination.rename(tmp_path / 'moved')
    assert not list(tmp_path.glob('.ptm-job-*'))
    for path in moved.rglob('*'):
        if path.is_file():
            assert b'private' not in path.read_bytes() and str(tmp_path).encode() not in path.read_bytes()
    data = json.loads((moved / 'manifest.json').read_text())
    assert len(data['assets']) == (1 if combined else 2) and data['frames'] == 10
    assert (moved / data['photos']).is_file()
    assert (moved / 'markers.csv').read_text().count('\n') == 5
    for asset in data['assets']:
        master, proxy = (moved / asset[key] for key in ('master', 'proxy'))
        assert master.name == proxy.name and master.read_bytes() != proxy.read_bytes()
        assert asset['master_sha256'] == hashlib.sha256(master.read_bytes()).hexdigest()
    assert data['markers'][2]['assembly_tick'] == 6 and data['markers'][2]['asset_tick'] == (6 if combined else 1)
    edl = (moved / 'assembly.edl').read_text()
    assert '01:00:00:05 01:00:00:10' in edl
    xml = ET.parse(moved / 'assembly.fcpxml')
    assert len(xml.findall('.//asset-clip')) == 2 and len(xml.findall('.//marker')) == 4
    assert xml.find('./resources/format').get('frameDuration') == '1001/24000s'
    for ref in xml.findall('.//media-rep'):
        assert (moved / ref.get('src')).is_file()
    otio = json.loads((moved / 'assembly.otio').read_text())
    clips = otio['tracks']['children'][0]['children']
    assert [clip['metadata']['timelapse']['clip_id'] for clip in clips] == [clip.id for clip in project.clips]
    assert clips[1]['source_range']['start_time']['value'] == (86405 if combined else 86400)
    assert len(clips[1]['markers']) == 2
    for clip in clips:
        assert (moved / clip['media_references']['DEFAULT_MEDIA']['target_url']).is_file()


@pytest.mark.parametrize('failure', ['source', 'edited', 'cancel', 'destination', 'low', 'proxy', 'changed-master',
                                     'changed-photo', 'changed-sequence', 'changed-manifest', 'changed-assembly'])
def test_change_failure_and_prepublication_cancel_leave_no_partial_folder(
        reviewed, saved_shoot, movies, monkeypatch, failure, tmp_path):
    session, root, _ = saved_shoot
    plan = reviewed(photos=failure in ('changed-photo', 'changed-sequence'))
    runner = FFmpegRunner()
    if failure == 'source':
        (root / 'A002.png').write_bytes(b'z' * 50)
    if failure == 'low':
        monkeypatch.setattr(handoff.shutil, 'disk_usage', lambda *_: SimpleNamespace(free=0))
    if failure == 'proxy':
        original = handoff.render_project
        def fail(project, *args, **kwargs):
            if project.settings.codec_id == 'prores_proxy_mov':
                return RenderResult(success=False, message='Proxy failed')
            return original(project, *args, **kwargs)
        monkeypatch.setattr(handoff, 'render_project', fail)
    def status(phase, _index, _count, name, *_args):
        if name != 'Handoff folder':
            return
        if failure == 'cancel':
            runner.cancel()
        elif failure == 'destination':
            plan.destination.write_bytes(b'other person')
        elif failure == 'edited':
            (root / 'A002.png').write_bytes(b'z' * 50)
        elif failure == 'changed-master':
            next(tmp_path.glob('.ptm-job-*/Resolve/Masters/*.mov')).write_bytes(b'changed')
        elif failure in ('changed-photo', 'changed-sequence'):
            photo = next(tmp_path.glob('.ptm-job-*/Resolve/Photographs/*/*.png'))
            if failure == 'changed-photo':
                photo.write_bytes(b'overwritten')
            else:
                photo.with_name('another.png').write_bytes(b'added')
        elif failure == 'changed-manifest':
            next(tmp_path.glob('.ptm-job-*/Resolve/manifest.json')).write_text('{}')
        elif failure == 'changed-assembly':
            next(tmp_path.glob('.ptm-job-*/Resolve/assembly.otio')).write_text('{}')
    result = handoff.publish_handoff(plan, runner, status=status)
    assert not result.success and result.cancelled == (failure == 'cancel'), result
    if failure == 'changed-sequence':
        # A newly introduced file is not ours to delete, even in a failed export.
        extra, = tmp_path.glob('.ptm-job-*/Resolve/Photographs/*/another.png')
        assert extra.read_bytes() == b'added'
        assert (extra.parents[3] / _scratch._MARKER).read_bytes() != _scratch._MAGIC
    else:
        assert not list(tmp_path.glob('.ptm-job-*'))
    if failure == 'destination':
        assert plan.destination.read_bytes() == b'other person'
    else:
        assert not plan.destination.exists()
    if failure in ('source', 'low'):
        assert not movies


@pytest.mark.parametrize(('callback', 'target'), [
    ('check_write', 'Masters/*.mov'), ('check_read', 'Photographs/*/*.png'), ('checkpoint', 'manifest.json')])
def test_last_callback_precedes_final_staged_verification(reviewed, movies, tmp_path, callback, target):
    plan = reviewed(photos=target.startswith('Photographs'))
    ready = changed = False

    def status(_phase, _index, _count, name, *_args):
        nonlocal ready
        ready = name == 'Handoff folder'

    def change(*_):
        nonlocal changed
        if ready and not changed:
            path = next(tmp_path.glob('.ptm-job-*/Resolve/' + target))
            path.write_bytes(b'changed after review')
            changed = True

    permissions = {} if callback == 'checkpoint' else {callback: change}
    checkpoint = SimpleNamespace(before_publish=change, published=lambda *_: pytest.fail('published bad data'))
    with rendering.publication_checkpoint(checkpoint if callback == 'checkpoint' else None):
        result = handoff.publish_handoff(plan, FFmpegRunner(), status=status, **permissions)
    assert changed and not result.success and not result.cancelled
    assert not plan.destination.exists() and not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize(('pattern', 'cancel'), [
    ('Resolve/Masters', False), ('Resolve/Proxies', True), ('Resolve/README.txt', False),
    ('Resolve/Photographs/*/*.png', False), ('Resolve/Photographs/*/', True),
    ('render-*/Masters/*.mov', False), ('render-*/Masters', True)])
def test_swapped_user_data_survives_failure_and_next_job(reviewed, movies, tmp_path, pattern, cancel):
    plan = reviewed(photos='Photographs' in pattern)
    runner = FFmpegRunner()
    moved = None

    def swap(phase, _index, _count, name, *_args):
        nonlocal moved
        final_check = name == 'Handoff folder'
        if moved or phase != 'Verifying' or final_check != pattern.startswith('Resolve/'):
            return
        target = next(tmp_path.glob('.ptm-job-*/' + pattern))
        personal = tmp_path / 'personal'
        if target.is_dir():
            personal.mkdir()
            (personal / 'keep').write_bytes(b'user work')
        else:
            personal.write_bytes(b'user work')
        target.rename(tmp_path / 'detached')
        moved = personal.rename(target)
        if cancel:
            runner.cancel()

    result = handoff.publish_handoff(plan, runner, status=swap)
    assert moved and not result.success and result.cancelled == cancel
    assert not plan.destination.exists()
    scratch, = tmp_path.glob('.ptm-job-*')
    assert (scratch / _scratch._MARKER).read_bytes() != _scratch._MAGIC
    preserved = moved / 'keep' if moved.is_dir() else moved
    assert preserved.read_bytes() == b'user work'
    assert handoff.publish_handoff(plan, FFmpegRunner()).success
    assert preserved.read_bytes() == b'user work'


def test_redirected_master_folder_cannot_receive_a_verified_movie(reviewed, movies, tmp_path):
    plan = reviewed(proxies=False)
    personal = tmp_path / 'personal'
    personal.mkdir()
    (personal / 'keep').write_bytes(b'private')

    def redirect(phase, _index, _count, name, *_args):
        if phase == 'Verifying' and name != 'Handoff folder':
            target = next(tmp_path.glob('.ptm-job-*/Resolve/Masters'))
            target.rename(tmp_path / 'detached')
            target.symlink_to(personal, target_is_directory=True)

    result = handoff.publish_handoff(plan, FFmpegRunner(), status=redirect)
    assert not result.success and not plan.destination.exists()
    assert (tmp_path / 'detached').is_dir()
    assert [(item.name, item.read_bytes()) for item in personal.iterdir()] == [('keep', b'private')]


@pytest.mark.parametrize('point', ['movie', 'interchange'])
def test_cancel_before_movie_transfer_or_during_interchange_cleans_owned_scratch(
        reviewed, movies, tmp_path, monkeypatch, point):
    plan, runner = reviewed(), FFmpegRunner()
    def stop(phase, *_):
        if point == 'movie' and phase == 'Verifying':
            runner.cancel()
    def interrupted(folder, *_):
        (folder / 'markers.csv').write_text('partial')
        runner.cancel()
        raise CancelledError()
    if point == 'interchange':
        monkeypatch.setattr(handoff, 'write_interchange', interrupted)
    result = handoff.publish_handoff(plan, runner, status=stop)
    assert result.cancelled and not result.success and not plan.destination.exists()
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_late_cancel_reports_success_and_never_approves_overwrite(reviewed, movies, monkeypatch):
    runner = FFmpegRunner()
    plan = reviewed(proxies=False, formats=[])
    publish = rendering.publish_file
    def cancel_after(*args, **kwargs):
        publish(*args, **kwargs)
        runner.cancel()
    monkeypatch.setattr(rendering, 'publish_file', cancel_after)
    result = handoff.publish_handoff(plan, runner)
    assert result.success and not result.cancelled and len(movies) == 1
    assert not list(plan.destination.glob('assembly.*'))
    with pytest.raises(FileExistsError):
        reviewed()
    assert not handoff.publish_handoff(plan, FFmpegRunner()).success and len(movies) == 1


def test_public_cli_and_scoped_automation_require_review_and_preserve_project(
        saved_shoot, movies, tmp_path, capsys):
    session, _, path = saved_shoot
    before = path.read_bytes()
    target = tmp_path / 'cli'
    assert cli.main(['resolve-handoff', str(path), '--destination', str(target)]) == 0
    report = capsys.readouterr().out
    assert '1 master · ProRes 422 HQ · 4592 × 2584' in report
    assert '1 proxy · ProRes 422 Proxy · 1920 × 1080' in report
    args = ['resolve-handoff', str(path), '--destination', str(target), '--no-proxies', '--format', 'otio', '--json']
    assert cli.main(args) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary['formats'] == ['otio'] and summary['proxies'] == 0 and not movies
    assert summary['proxy_sizes'] == [] and summary['proxy_size_count'] == 0
    assert summary['sample_assets'][0]['master'].startswith('Masters/')
    approved = [*args, '--token', summary['token']]
    assert cli.main([*approved, '--photos']) == 1 and not movies
    capsys.readouterr()
    assert cli.main(approved) == 0
    assert json.loads(capsys.readouterr().out)['completed'] == [str(target)]
    service = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        state = service.project_open(path)
        key = dict(session_id=state['session_id'], expected_revision=state['revision'])
        with pytest.raises(PermissionError):
            service.resolve_handoff(**key, destination=str(tmp_path.parent / 'outside'))
        destination = tmp_path / 'automation'
        key.update(destination=str(destination))
        report = service.call('resolve_handoff', key)
        assert report['master_sizes'] == [[4592, 2584]] and report['proxy_sizes'] == [[1920, 1080]]
        assert report['sample_assets'][0]['proxy'].startswith('Proxies/')
        assert not destination.exists()
        with pytest.raises(ValueError, match='changed'):
            service.resolve_handoff(**key, token=report['token'], edition='studio')
        result = finish(service.jobs, service.resolve_handoff(**key, token=report['token']))
        assert result['state'] == 'succeeded' and result['result']['completed'] == [str(destination)]
        assert path.read_bytes() == before and not session.can_undo
    finally:
        service.close()
