"""Small inspection contracts. No real worker or media needed."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from timelapse_maker import video_inspect as media
from timelapse_maker.engine import RenderSettings
from timelapse_maker.runner import FFmpegRunner


@pytest.fixture
def local(tmp_path, monkeypatch):
    movie = tmp_path / 'draft %02d.mp4'
    movie.write_bytes(b'local data')
    monkeypatch.setattr(media, 'native_executable', lambda: Path('/mock/native'))
    monkeypatch.setattr(media, 'worker_limits', lambda *, gpus: ('1536', '1'))
    runner = FFmpegRunner()
    runner.inspect = Mock()
    stream = dict(index=0, type='video', codec='h264', pixel_format='yuv420p', width=256, height=144,
                  rotation=0, attached_picture=False, start=0, frames=12, time_base='1/12288',
                  color_primaries='bt709', color_transfer='iec61966-2-1', color_space='bt709')
    report = dict(version=1, bytes=10, container='mp4', streams=[stream], verification=None,
                  comment_sha256=hashlib.sha256(b'export').hexdigest())
    runner.inspect.side_effect = lambda *a, **k: json.dumps(report)
    return movie, runner, report


def checked(report):
    result = dict(mode='sampled', frames=12, decoded_frames=3, rate='24/1',
                  samples=[dict(index=n, pts=n * 512, sha256='a' * 64) for n in (0, 6, 11)])
    report['verification'] = result
    return result


def test_local_report_uses_cpu_budget_and_bounded_native_command(local):
    movie, runner, report = local
    assert media.inspect_video(movie, runner=runner, timeout=1.5) == report
    command, = runner.inspect.call_args.args
    assert command[:6] == ['/mock/native', '--inspect-video', str(movie), '--ptm-native=1', '--memory-mib', '1536']
    assert '--verify-frames' not in command and '--backend' not in command
    assert 0 < int(command[command.index('--timeout-ms') + 1]) <= 1500
    assert 0 < runner.inspect.call_args.kwargs['timeout'] <= 1.5
    assert not media.DECODE_LOCK.locked()


def test_staged_file_and_cancellation_rechecked_after_worker(local):
    movie, runner, report = local
    def changed(*args, **kwargs):
        movie.unlink()
        movie.write_bytes(b'other data')
        return json.dumps(report)
    runner.inspect.side_effect = changed
    with pytest.raises(ValueError, match='changed'):
        media.inspect_video(movie, runner=runner)
    runner.inspect.side_effect = lambda *a, **k: runner.cancel() or json.dumps(report)
    with pytest.raises(ValueError, match='cancelled'):
        media.inspect_video(movie, runner=runner)
    assert not media.DECODE_LOCK.locked()


def test_read_refuses_links_fifos_and_directories_without_starting(local):
    movie, runner, _ = local
    link = movie.parent / 'alias.mov'
    link.symlink_to(movie)
    fifo = movie.parent / 'pipe'
    os.mkfifo(fifo)
    for path in (link, fifo, movie.parent):
        with pytest.raises(ValueError, match='regular'):
            media.inspect_video(path, runner=runner)
    runner.inspect.assert_not_called()


@pytest.mark.parametrize('bad', [False, '2', 0.001, 3601, float('nan'), float('inf')])
def test_bad_deadline_never_runs(local, bad):
    movie, runner, _ = local
    with pytest.raises(ValueError, match='timeout'):
        media.inspect_video(movie, runner=runner, timeout=bad)
    runner.inspect.assert_not_called()


@pytest.mark.parametrize('failure', ['report', 'version', 'bytes', 'empty', 'attachment', 'partial'])
def test_untrusted_or_incomplete_header_reports_fail(local, failure):
    movie, runner, report = local
    if failure == 'report': runner.inspect.side_effect = lambda *a, **k: 'unparseable'
    if failure == 'version': report['version'] += 1
    if failure == 'bytes': report['bytes'] -= 1
    if failure == 'empty': report['streams'].clear()
    if failure == 'attachment': report['streams'][0]['attached_picture'] = True
    if failure == 'partial': checked(report)
    with pytest.raises(ValueError, match='report'):
        media.inspect_video(movie, runner=runner)


@pytest.mark.parametrize('full', [False, True])
def test_video_verification_requests_exact_count_rate_and_mode(local, full):
    movie, runner, report = local
    result = checked(report)
    if full: result.update(mode='full', decoded_frames=12)
    assert media.verify_video(movie, RenderSettings(), 256, 144, 12, runner=runner, full=full,
                              expected_tags={'color_transfer': 'iec61966-2-1'}, expected_comment='export') == report
    command, = runner.inspect.call_args.args
    assert command[-6:] == ['--verify-frames', '12', '--verify-fps', '24.0', '--full-decode', str(int(full))]


@pytest.mark.parametrize('field', ['width', 'height', 'rate', 'frames', 'codec', 'container', 'tag', 'comment',
                                   'start', 'rotation', 'format', 'mode', 'count', 'index', 'pts', 'hash', 'header'])
def test_export_contract_mismatch_fails_closed(local, field):
    movie, runner, report = local
    stream = report['streams'][0]
    result = checked(report)
    if field in ('width', 'height', 'start', 'rotation', 'frames'): stream[field] += 1
    if field == 'rate': result['rate'] = '24000/1001'
    if field == 'codec': stream['codec'] = 'hevc'
    if field == 'container': report['container'] = 'mkv'
    if field == 'tag': stream['color_primaries'] = 'unknown'
    if field == 'comment': report['comment_sha256'] = None
    if field == 'format': stream['pixel_format'] = 'yuv420p10le'
    if field == 'mode': result['mode'] = 'full'
    if field == 'count': result['decoded_frames'] -= 1
    if field == 'index': result['samples'][1]['index'] -= 1
    if field == 'pts': result['samples'][0]['pts'] = -1
    if field == 'hash': result['samples'][-1]['sha256'] = 'x' * 64
    if field == 'header': del stream['time_base']
    with pytest.raises(ValueError):
        media.verify_video(movie, RenderSettings(), 256, 144, 12, runner=runner, expected_comment='export',
                           expected_tags={'color_primaries': 'bt709'})


@pytest.mark.parametrize('failure', ['timeout', 'cancel', 'exit', 'oversized'])
def test_worker_termination_is_bounded_and_reaped(monkeypatch, failure):
    runner = FFmpegRunner()
    command = ['native', '--inspect-video', '/clip.mp4', '--ptm-native=1']
    process = Mock(returncode=1 if failure == 'exit' else 0)
    process.poll.return_value = None if failure == 'timeout' else process.returncode
    process.communicate.return_value = ('ok', 'inspection failed')
    if failure == 'timeout':
        process.communicate.side_effect = [subprocess.TimeoutExpired(command, 1), ('', '')]
    if failure == 'cancel':
        process.communicate.side_effect = lambda **kwargs: runner.cancel() or ('ok', '')
    if failure == 'oversized':
        process.communicate.return_value = (' ' * (128 * 1024 + 1), '')
    monkeypatch.setattr(runner, '_start', lambda command: setattr(runner, 'process', process))
    with pytest.raises(ValueError):
        runner.inspect(command, timeout=1)
    if failure == 'timeout':
        process.kill.assert_called_once()
        assert process.communicate.call_count == 2
    else:
        process.kill.assert_not_called()


def test_verification_derives_combined_sizes_and_ticks_from_edit(monkeypatch, tmp_path):
    from timelapse_maker import metadata, rendering
    from timelapse_maker.engine import Sequence
    from timelapse_maker.project import Project, SequenceRef, Timing
    clips = [Sequence(tmp_path, prefix, '.png', 1, 3,
                      tuple(tmp_path / f'{prefix}{i:03}.png' for i in range(1, 5))) for prefix in ('A', 'B')]
    refs = tuple(map(SequenceRef.of, clips))
    project = Project(settings=RenderSettings(codec_id='ffv1_mkv', crop_enabled=True, crop_width=200, crop_height=100),
                      selected_sequences=refs, combine_sequences=True, timings=((refs[0], Timing(trim_start=1)),
                      (refs[1], Timing(hold_seconds=0.25))))
    read = Mock(return_value=dict(width=256, height=144, icc_profile='embedded'))
    monkeypatch.setattr(metadata, 'inspect_file', read)
    verify = Mock()
    monkeypatch.setattr(media, 'verify_video', verify)
    runner = FFmpegRunner()
    movie = tmp_path / 'draft.mkv'
    rendering._verify_movie(movie, project, clips, runner, True)
    read.assert_called_once_with(clips[0].frames[1], cancelled=runner._cancelled.is_set)
    assert verify.call_args.args == (movie, project.settings_for(refs[0]), 200, 100, 13)
    assert verify.call_args.kwargs == dict(runner=runner, full=True,
        expected_tags=dict(color_space='gbr', color_primaries='bt709', color_transfer='iec61966-2-1'),
        expected_comment=rendering.delivery_comment(project, clips))


@pytest.mark.parametrize('format', ['JPEG', 'MPO'])
@pytest.mark.parametrize('reported,profile,expected', [
    ('bt470bg', False, 'bt470bg'), ('bt709', False, 'bt709'), (None, False, 'bt709'),
    ('bt470bg', True, 'bt709'), ('unknown', False, None)])
def test_srgb_jpeg_requires_exact_negotiated_matrix(local, monkeypatch, format, reported, profile, expected):
    from timelapse_maker import metadata, rendering
    from timelapse_maker.engine import Sequence
    from timelapse_maker.project import Project, SequenceRef
    movie, runner, report = local
    checked(report)
    runner._output_color_space = reported
    sequence = Sequence(movie.parent, 'A', '.jpg', 1, 3,
                        tuple(movie.parent / f'A{i:03}.jpg' for i in range(1, 13)))
    project = Project(settings=RenderSettings(metadata_mode='custom', metadata_comment='export'),
                      selected_sequences=(SequenceRef.of(sequence),))
    header = dict(width=256, height=144, format=format, color_space='sRGB', icc_profile=profile)
    monkeypatch.setattr(metadata, 'inspect_file', Mock(return_value=header))
    stream = report['streams'][0]
    if expected is None:
        with pytest.raises(ValueError, match='matrix'):
            rendering._verify_movie(movie, project, [sequence], runner, False)
        return
    stream['color_space'] = expected
    assert rendering._verify_movie(movie, project, [sequence], runner, False) == report
    stream['color_space'] = 'bt709' if expected == 'bt470bg' else 'bt470bg'
    with pytest.raises(ValueError, match='color_space'):
        rendering._verify_movie(movie, project, [sequence], runner, False)
