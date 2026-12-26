"""Portable reviews, publication races and guarded local media conversion."""
import csv
import hashlib
import json
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from timelapse_maker import cli, video_convert as convert
from timelapse_maker.engine import RenderSettings
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.video_inspect import inspect_video
from test_native import native_binary, pixels
from test_photo_export import _png
from test_video_inspect_native import _ffmpeg, _render


@pytest.fixture
def local(tmp_path, monkeypatch):
    source = tmp_path / 'private-source.mp4'
    source.write_bytes(b'local video')
    stream = dict(index=0, type='video', codec='h264', width=16, height=8, frames=5, rotation=0,
                  color_transfer='bt709', time_base='1/1000', attached_picture=False, decoder_available=True)
    metadata = dict(container='mp4', streams=[stream], duration_us=500000, start_us=2000000)
    monkeypatch.setattr(convert, 'inspect_video', Mock(return_value=metadata))
    monkeypatch.setattr(convert, 'native_executable', lambda: Path('/mock/native'))
    return source, tmp_path / 'derivatives', metadata


def test_portable_review_reports_omissions_and_prevents_silent_audio_loss(local):
    source, output, report = local
    report['streams'].append(dict(index=1, type='audio', codec='aac', attached_picture=False))
    with pytest.raises(ValueError, match='omit audio'):
        convert.review_conversion(source, output)
    reviewed = convert.review_conversion(source, output, omit_other_streams=True)
    assert [s['action'] for s in reviewed.summary()['streams']] == ['convert', 'omit']
    assert 'location tags are omitted' in reviewed.summary()['metadata']
    assert str(source.parent) not in json.dumps(reviewed.summary())
    reviewed = convert.review_conversion(source, output.with_suffix('.mov'), mode='rewrap')
    assert all(s['action'] == 'copy' for s in reviewed.summary()['streams'])
    assert 'embedded metadata' in reviewed.summary()['metadata']
    assert not output.exists()


def test_stream_copy_equates_only_unspecified_languages():
    stream = dict(type='audio', codec='aac', language='und', disposition=1)
    assert convert._stream_key(stream) == convert._stream_key(dict(stream, language=None))
    for changed in [dict(language='eng'), dict(disposition=0), dict(channels=6), dict(codec='opus')]:
        assert convert._stream_key(stream) != convert._stream_key({**stream, **changed})


@pytest.mark.parametrize('bad', [
    {'indexes': [1, 1]}, {'indexes': [-1]}, {'indexes': [5]}, {'indexes': [2, 1]}, {'indexes': [True]},
    {'indexes': [1], 'interval': '2'}, {'interval': '0'}, {'end': '0'}, {'start': '-1'}, {'start': 0},
    {'start': '0.0000001'}, {'start': '2.0', 'end': '1.0'}, {'mode': 'copy'}, {'mode': 'rewrap', 'scale': '720p'},
    {'mode': 'rewrap', 'omit_other_streams': True}, {'format': 'mp4'}, {'scale': 'original;foo'},
    {'mode': 'transcode', 'format': 'jpg'}, {'mode': 'transcode', 'codec_id': 'h264_nvenc_mp4'},
    {'mode': 'transcode', 'output_fps': '23.976 --option'}, {'output_fps': '120'}, {'omit_other_streams': 1},
])
def test_review_rejects_bad_inputs_before_encoding(local, bad):
    source, target, _ = local
    with pytest.raises(ValueError):
        convert.review_conversion(source, target, **bad)
    assert not target.exists()


@pytest.mark.parametrize('kind', ['alias', 'hardlink', 'symlink', 'file', 'folder'])
def test_conversion_requires_new_destination(local, kind):
    source, output, _ = local
    if kind == 'alias': output = source
    if kind == 'hardlink': output.hardlink_to(source)
    if kind == 'symlink': output.symlink_to(source)
    if kind == 'file': output.write_bytes(b'previous movie')
    if kind == 'folder': output.mkdir()
    with pytest.raises(ValueError):
        convert.review_conversion(source, output)
    assert source.read_bytes() == b'local video'


@pytest.mark.parametrize('damage', [None, 'cancel', 'competing', 'timestamp', 'missing', 'corrupt', 'source'])
def test_extraction_never_publishes_invalid_or_racing_batch(local, damage):
    source, target, _ = local
    review = convert.review_conversion(source, target, indexes=[0, 3])
    class MockFrames(FFmpegRunner):
        def run(self, command, *args, **kwargs):
            if '--preflight' in command:
                return 0
            directory = Path(command[command.index('--output') + 1])
            directory.mkdir()
            (directory / 'frame-00000001.png').write_bytes(_png())
            if damage != 'missing':
                (directory / 'frame-00000002.png').write_bytes(_png()[:-1] if damage == 'corrupt' else _png())
            stamp = '3 0' if damage == 'timestamp' else '3 300'
            (directory.parent / '.ptm-video-timing').write_text(f'PTM1 16 8 1/1000\n0 0\n{stamp}\n')
            if damage == 'cancel': self.cancel()
            if damage == 'competing': target.write_bytes(b'other writer')
            if damage == 'source': source.write_bytes(b'changed source')
            return 0
    result = convert.convert_video(review, MockFrames())
    assert result.success == (damage is None), result
    assert result.cancelled == (damage == 'cancel')
    assert not list(target.parent.glob('.ptm-job-*'))
    if damage is None:
        assert result.completed == (target,)
        assert json.loads((target / 'manifest.json').read_text())['count'] == 2
    elif damage == 'competing':
        assert target.read_bytes() == b'other writer'
    else:
        assert not target.exists()


@pytest.mark.parametrize('when', ['log', 'progress', 'verify', 'cancel', 'earlier-frame', 'bonus-file', 'conflict'])
def test_extraction_rechecks_verified_frames_and_spares_foreign_data(local, when):
    source, target, _ = local
    review = convert.review_conversion(source, target, indexes=[0, 3])
    foreign = target.parent / 'other'
    foreign.mkdir()
    (foreign / 'keep').write_bytes(b'user work')
    runner = FFmpegRunner()
    staged = None

    def replace():
        staged.rename(target.parent / 'detached')
        foreign.rename(staged)

    def run(command, on_progress=None, **kwargs):
        nonlocal staged
        if '--preflight' in command:
            return 0
        staged = Path(command[command.index('--output') + 1])
        if when == 'conflict':
            foreign.rename(staged)
            on_progress(2, 2)
            return 1
        staged.mkdir()
        for i in (1, 2):
            (staged / f'frame-{i:08}.png').write_bytes(_png())
        (staged.parent / '.ptm-video-timing').write_text('PTM1 16 8 1/1000\n0 0\n3 300\n')
        if when == 'log':
            kwargs['on_log']('Finished')
        on_progress(2, 2)
        return 0

    def status(phase, _index, _count, _name, frame, total):
        if when == 'progress' and phase == 'Rendering' and frame == 2:
            replace()
        if phase != 'Verifying' or frame != total:
            return
        if when == 'earlier-frame':
            (staged / 'frame-00000001.png').write_bytes(b'changed')
        elif when == 'bonus-file':
            (foreign / 'keep').rename(staged / 'keep')
        elif when in ('verify', 'cancel'):
            replace()
            if when == 'cancel':
                runner.cancel()

    runner.run = run
    result = convert.convert_video(review, runner, status=status, log=lambda _: replace())
    assert not result.success and not target.exists() and result.cancelled == (when == 'cancel')
    if when == 'earlier-frame':
        assert 'verified numbered photo changed' in result.message
    else:
        from timelapse_maker._scratch import scratch_directory
        with scratch_directory(target.parent, '.ptm-job-'):
            assert (staged / 'keep').read_bytes() == b'user work'


def _rows(target):
    with (target / 'frames.csv').open() as stream:
        return list(csv.DictReader(stream))


@pytest.mark.parametrize('bad', ['0 0', '1 100\n2 200', '1 100\n3 500', '1 100\n1 100', '0 100'])
def test_timing_record_must_follow_half_open_bins(local, bad):
    source, target, _ = local
    review = convert.review_conversion(source, target, start='0.1', end='0.5', interval='0.2')
    timing = target.parent / '.ptm-video-timing'
    timing.write_text(f'PTM1 16 8 1/1000\n{bad}\n')
    with pytest.raises(ValueError):
        list(convert._timing(review, target, lambda: False))
    timing.write_text('PTM1 16 8 1/1000\n1 100\n3 300\n')
    assert list(convert._timing(review, target, lambda: False)) == [(1, 100), (3, 300)]


@pytest.mark.parametrize('bad', [
    '0 0\n1 100',             # source picture from the future
    '0 0\n0 0\n0 0\n1 42',   # held past the following picture
    '0 0\n1 42\n0 0',         # reversed source order
    '0 0\n1 42\n2 42',        # distinct frames with duplicate timestamps
])
def test_continuous_conversion_rejects_bad_sample_times(local, bad):
    source, target, _ = local
    target = target.with_suffix('.mkv')
    review = convert.review_conversion(source, target, mode='transcode', output_fps='24')
    path = target.parent / '.ptm-video-timing'
    header = 'PTM2 16 8 1/1000 24/1\n'
    path.write_text(header + bad + '\n')
    with pytest.raises(ValueError):
        list(convert._timing(review, target, lambda: False))
    path.write_text(header + '0 0\n1 42\n2 83\n')
    assert list(convert._timing(review, target, lambda: False)) == [(0, 0), (1, 42), (2, 83)]


@pytest.mark.parametrize('matrix,expected', [
    ('bt709', {'color_space': 'bt709'}), ('bt470bg', {'color_space': 'bt470bg'}),
    (None, {}), ('unknown', {}), ('future-matrix', {})])
def test_transcode_verifies_negotiated_matrix_or_discloses_missing_report(local, monkeypatch, matrix, expected):
    source, target, report = local
    report['streams'][0]['color_space'] = 'gbr'
    target = target.with_suffix('.mov')
    review = convert.review_conversion(source, target, mode='transcode', codec_id='prores_mov', output_fps='24')

    class MockTranscoder(FFmpegRunner):
        def run(self, command, *args, **kwargs):
            if '--preflight' not in command:
                self._output_color_space = matrix
                staged = Path(command[command.index('--output') + 1])
                staged.write_bytes(b'local movie')
                timing = staged.parent / '.ptm-video-timing'
                timing.write_text('PTM2 16 8 1/1000 24/1\n0 0\n1 42\n2 83\n')
            return 0

    verify = Mock()
    monkeypatch.setattr(convert, 'verify_video', verify)
    if expected:
        verify.side_effect = ValueError('Verification failed for color_space.')
        result = convert.convert_video(review, MockTranscoder())
        assert not result.success and 'color_space' in result.message and not target.exists()
        verify.side_effect = None
    result = convert.convert_video(review, MockTranscoder())
    assert result.success, result.message
    assert verify.call_args.kwargs['expected_tags'] == expected
    assert result.unchecked == (() if expected else ('Output colour matrix',))
    assert ('colour matrix' in result.message) == (not expected)


@pytest.mark.parametrize('format', ['png', 'tiff', 'webp', 'jpeg', 'dpx', 'exr'])
def test_native_extract_selected_frames(native_binary, tmp_path, format):
    movie, _ = _render(tmp_path, RenderSettings(codec_id='ffv1_mkv', input_fps=10, output_fps=10))
    target = tmp_path / 'photos'
    review = convert.review_conversion(movie, target, format=format, indexes=(0, 4, 8))
    logs = []
    result = convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)
    rows = _rows(target)
    if format == 'dpx':
        assert review.summary()['estimated_bytes'] == sum((target / row['path']).stat().st_size for row in rows)
    else:
        assert review.summary()['estimated_bytes'] is None
    assert [int(r['source_index']) for r in rows] == [0, 4, 8]
    assert [int(r['relative_pts']) for r in rows] == [0, 400, 800]
    assert str(tmp_path) not in (target / 'manifest.json').read_text()
    assert len(list(target.iterdir())) == 5
    for row in rows:
        photo = target / row['path']
        assert hashlib.sha256(photo.read_bytes()).hexdigest() == row['sha256']
    if format in ('png', 'tiff', 'dpx'):
        np = pytest.importorskip('numpy')
        reference = pixels(movie, 256, 144)
        assert np.array_equal(pixels(target / rows[1]['path'], 256, 144)[0], reference[4])


def test_native_vfr_half_open_intervals_relative_to_first_pts_and_rotation(native_binary, tmp_path):
    base = tmp_path / 'irregular.mp4'
    movie = tmp_path / 'rotated.mp4'
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=128x72:r=10:d=0.6',
            '-vf', 'setpts=PTS+gte(N\\,2)*2', '-fps_mode', 'vfr', '-c:v', 'libx264', '-threads', '1', base)
    _ffmpeg('-display_rotation:v:0', '90', '-i', base, '-c', 'copy', '-output_ts_offset', '2', movie)
    target = tmp_path / 'output'
    review = convert.review_conversion(movie, target, start='0.1', end='0.6', interval='0.2')
    assert review.size == (72, 128)
    logs = []
    result = convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)
    rows = _rows(target)
    # PTS 0, .1, .4, .5, .6, .7. The frame at .6 is explicitly excluded.
    assert [int(r['source_index']) for r in rows] == [1, 2, 3]
    assert (target / rows[0]['path']).read_bytes()[16:24] == b'\x00\x00\x00H\x00\x00\x00\x80'
    np = pytest.importorskip('numpy')
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-threads', '1', '-i', str(movie), '-fps_mode', 'passthrough',
                                   '-pix_fmt', 'rgb48le', '-f', 'rawvideo', 'pipe:1'], timeout=15)
    reference = np.frombuffer(raw, '<u2').reshape(-1, 128, 72, 3)
    actual = pixels(target / rows[0]['path'], 72, 128)[0]
    assert np.abs(reference[1].astype('int32') - actual).mean() < 30


@pytest.mark.parametrize('change', ['color_space', 'sample_aspect_ratio'])
def test_native_rejects_midstream_layout_changes_even_after_last_selection(native_binary, tmp_path, change):
    # Each part has its own in-band H.264 parameter set. Both have identical
    # dimensions, primaries, bit depth and transfer, so a size check cannot
    # catch a change to the graph's input matrix or pixel aspect.
    for part in (0, 1):
        aspect = '2/1' if part and change == 'sample_aspect_ratio' else '1/1'
        matrix = 'smpte170m' if part and change == 'color_space' else 'bt709'
        _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=128x72:r=10:d=0.3', '-vf', f'setsar={aspect}',
                '-c:v', 'libx264', '-threads', '1', '-g', '1', '-x264-params', 'repeat-headers=1',
                '-colorspace', matrix, '-color_primaries', 'bt709', '-color_trc', 'bt709',
                tmp_path / f'{part}.mp4')
    listing, source, output = tmp_path / 'parts.txt', tmp_path / 'joined.mkv', tmp_path / 'photos'
    listing.write_text('file 0.mp4\nfile 1.mp4\n')
    _ffmpeg('-f', 'concat', '-i', listing, '-c', 'copy', source)
    # ffprobe prefers the container's single display aspect over per-frame
    # values. Inspect the same compressed packets without that override.
    elementary = tmp_path / 'joined.h264'
    _ffmpeg('-i', source, '-c', 'copy', '-bsf:v', 'h264_mp4toannexb', elementary)
    frames = json.loads(subprocess.check_output(
        ['ffprobe', '-v', 'error', '-show_frames', '-show_entries', f'frame={change}',
         '-of', 'json', str(elementary)], timeout=15))['frames']
    assert len(frames) == 6 and frames[0][change] != frames[-1][change], frames
    review = convert.review_conversion(source, output, indexes=[0])
    logs = []
    result = convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert not result.success and any('pixel aspect changed' in line for line in logs), (result, logs)
    assert not output.exists() and not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize('mode,parameters,count', [
    ('regular', dict(output_fps='20'), 18),
    ('sample', dict(interval='0.2', output_fps='24000/1001'), 5),
    ('trim', dict(start='0.1', end='0.6', output_fps='10'), 5),
    ('selected', dict(indexes=[1, 3, 5], output_fps='24'), 3),
])
def test_native_video_transcode_and_packed_timelapse(native_binary, tmp_path, mode, parameters, count):
    movie, _ = _render(tmp_path, RenderSettings(codec_id='ffv1_mkv', input_fps=10, output_fps=10))
    target = tmp_path / 'optimized.mov'
    review = convert.review_conversion(movie, target, mode='transcode', codec_id='prores_proxy_mov', **parameters)
    logs = []
    result = convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)
    stream, = inspect_video(target)['streams']
    assert stream['frames'] == count and stream['profile'] == 'Proxy'
    if mode == 'sample': assert stream['avg_rate'] == '24000/1001'
    assert not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize('source_rate, count, rate, start, end, gap, expected', [
    ('24', 12, '24', '0', '', None, range(12)),
    ('240', 60, '24', '0', '', None, range(0, 60, 10)),
    ('24', 9, '120', '0', '', None, [i // 5 for i in range(45)]),
    ('24000/1001', 24, '24000/1001', '0', '', None, range(24)),
    ('24', 12, '24', '0.125', '0.375', None, range(3, 9)),
    ('24', 8, '24', '0.041667', '0.041668', None, [1]),
    ('24', 8, '24', '0', '0.041667', None, [0, 1]),
    ('24', 8, '24', '0', '', 4, [0, 1, 2, 3, 3, 3, 4, 5, 6, 7]),
    ('10', 6, '20', '0.175', '0.675', 2, [1, 1, 1, 1, 1, 2, 2, 3, 3, 4]),
])
def test_matroska_cadence_preserves_each_selected_rgb16_picture(
        tmp_path, native_binary, source_rate, count, rate, start, end, gap, expected):
    np = pytest.importorskip('numpy')
    # A decreasing ramp gives each picture an independent identity, including in reverse motion.
    frames = np.empty((count, 32, 64, 3), dtype='<u2')
    frames[:] = np.arange(count, 0, -1)[:, None, None, None] * 631
    source, output = tmp_path / 'clock.mkv', tmp_path / 'retimed.mkv'
    filters = 'format=gbrp16le'
    if gap:
        filters += f',setpts=PTS+gte(N\\,{gap})*2'
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb48le',
                    '-video_size', '64x32', '-framerate', source_rate, '-i', 'pipe:0', '-vf', filters,
                    '-fps_mode', 'passthrough', '-c:v', 'ffv1', '-level', '3', '-threads', '1',
                    '-output_ts_offset', '2' if gap else '0', str(source)],
                   input=frames.tobytes(), check=True, timeout=15, capture_output=True)
    review = convert.review_conversion(source, output, mode='transcode', output_fps=rate, start=start, end=end)
    assert review.video['time_base'] == '1/1000'
    logs = []
    result = convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-threads', '1', '-i', str(output),
                                   '-fps_mode', 'passthrough', '-pix_fmt', 'rgb48le', '-f', 'rawvideo', 'pipe:1'],
                                  timeout=15)
    actual = np.frombuffer(raw, '<u2').reshape(-1, 32, 64, 3)
    assert np.array_equal(actual, frames[list(expected)]), (review.video, actual[:, 0, 0, 0].tolist())


@pytest.mark.parametrize('lost', [None, 'sample_aspect', 'color_space', 'color_primaries', 'color_transfer',
                                  'color_range'])
def test_rewrap_preserves_declared_colour_and_pixel_aspect_before_publication(local, monkeypatch, lost):
    source, target, report = local
    target = target.with_suffix('.mov')
    stream = report['streams'][0]
    stream.update(sample_aspect='4/3', color_space='bt470bg', color_primaries='bt709', color_range='tv')
    review = convert.review_conversion(source, target, mode='rewrap')
    copied = dict(stream, sample_aspect='8/6')
    if lost:
        copied[lost] = None if lost == 'sample_aspect' else 'unknown'
    monkeypatch.setattr(convert, 'inspect_video', Mock(return_value=dict(container='mov', streams=[copied])))

    class MockRewrap(FFmpegRunner):
        def run(self, command, *args, **kwargs):
            if '--preflight' not in command:
                Path(command[command.index('--output') + 1]).write_bytes(b'copied packets')
            return 0

    result = convert.convert_video(review, MockRewrap())
    assert result.success == target.exists() == (lost is None), result
    if lost:
        assert 'Rewrap changed' in result.message
    assert source.read_bytes() == b'local video'


@pytest.mark.parametrize('audio,tagged', [(False, False), (True, False), (True, True)])
def test_native_rewrap_copies_stream_payloads_and_timestamps(native_binary, tmp_path, audio, tagged):
    movie = tmp_path / 'original.mp4'
    args = ['-f', 'lavfi', '-i', 'testsrc2=s=128x72:r=25:d=0.4']
    if audio:
        args.extend(['-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo:d=0.4', '-c:a', 'aac',
                     '-metadata:s:a:0', 'language=eng'])
    if tagged:
        # Set the generated frames as well as the stream. Some FFmpeg builds
        # pass the test pattern's unspecified primaries and transfer to x264.
        args.extend(['-vf', 'setsar=4/3,setparams=range=limited:color_primaries=bt709:'
                     'color_trc=iec61966-2-1:colorspace=bt470bg', '-color_range:v', 'tv',
                     '-colorspace:v', 'bt470bg', '-color_primaries:v', 'bt709', '-color_trc:v', 'iec61966-2-1'])
    _ffmpeg(*args, '-c:v', 'libx264', '-threads', '1', movie)
    target = tmp_path / 'same.mov'
    review = convert.review_conversion(movie, target, mode='rewrap')
    if tagged:
        tags = dict(sample_aspect='4/3', color_range='tv', color_space='bt470bg',
                    color_primaries='bt709', color_transfer='iec61966-2-1')
        assert {k: review.video[k] for k in tags} == tags
    assert all(s['action'] == 'copy' for s in review.summary()['streams'])
    logs = []
    result = convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)
    def packets(path):
        data = subprocess.check_output(['ffprobe', '-v', 'error', '-show_packets', '-show_data_hash', 'sha256',
            '-show_entries', 'packet=stream_index,pts_time,dts_time,duration_time,data_hash', '-of', 'json', str(path)],
            timeout=15)
        return sorted((p['stream_index'], p.get('pts_time'), p.get('dts_time'), p.get('duration_time'), p['data_hash'])
                      for p in json.loads(data)['packets'])
    assert packets(movie) == packets(target)
    restored = tmp_path / 'restored.mp4'
    reverse = convert.convert_video(convert.review_conversion(target, restored, mode='rewrap'),
                                    FFmpegRunner(), log=logs.append)
    assert reverse.success, (reverse.message, logs)
    assert packets(restored) == packets(movie)
    if tagged:
        for path in (target, restored):
            stream = inspect_video(path)['streams'][0]
            assert {k: stream[k] for k in tags} == tags
    if audio:
        assert inspect_video(restored)['streams'][1]['language'] == 'eng'
        with pytest.raises(ValueError, match='omit audio'):
            convert.review_conversion(movie, tmp_path / 'audio-loss')
        photo = convert.review_conversion(movie, tmp_path / 'approved', indexes=(0,), omit_other_streams=True)
        assert convert.convert_video(photo, FFmpegRunner()).success


@pytest.mark.parametrize("profile", ["vp9_webm", "av1_webm", "av1_10bit_webm", "av1_12bit_webm"])
def test_native_rewrap_webm_video_to_matroska(native_binary, tmp_path, profile):
    movie, _ = _render(tmp_path, RenderSettings(codec_id=profile))
    target = tmp_path / 'copy.mkv'
    logs = []
    result = convert.convert_video(convert.review_conversion(movie, target, mode='rewrap'),
                                   FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)
    assert inspect_video(target)['streams'][0]['codec'] == ('vp9' if profile == 'vp9_webm' else 'av1')
    restored = tmp_path / 'restored.webm'
    result = convert.convert_video(convert.review_conversion(target, restored, mode='rewrap'),
                                   FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)
    assert inspect_video(restored)['streams'][0]['pixel_format'] == inspect_video(movie)['streams'][0]['pixel_format']


def test_conversion_cli_validation_and_selection(native_binary, tmp_path, capsys):
    movie, _ = _render(tmp_path, RenderSettings())
    output = tmp_path / 'frames'
    command = ['convert-video', str(movie), '--output', str(output), '--indexes', '0,2,4,8', '--json']
    assert cli.main(command + ['--validate-only']) == 0
    assert json.loads(capsys.readouterr().out)['success'] and not output.exists()
    assert cli.main(command) == 0
    assert json.loads(capsys.readouterr().out)['success'] and len(_rows(output)) == 4


def test_truncated_source_cannot_publish_native_partial_result(native_binary, tmp_path):
    movie, _ = _render(tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    with movie.open('r+b') as handle:
        handle.truncate(movie.stat().st_size // 2)
    target = tmp_path / 'frames'
    try:
        review = convert.review_conversion(movie, target)
    except ValueError:
        pass
    else:
        assert not convert.convert_video(review, FFmpegRunner()).success
    assert not target.exists() and not list(tmp_path.glob('.ptm-job-*'))
