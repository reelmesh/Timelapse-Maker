"""Small movie reads and sample checks. Run only in the guarded media queue."""
from dataclasses import replace
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from timelapse_maker import cli
from timelapse_maker.engine import CODECS, RenderSettings, find_sequences
from timelapse_maker.native import native_command
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.video_inspect import inspect_video, verify_video
from test_native import CODEC_IDS, _matrix_icc, _profiled_png, native_binary


def _render(tmp_path, settings, count=9):
    np = pytest.importorskip('numpy')
    source = tmp_path / 'camera-private'
    source.mkdir()
    y, x = np.mgrid[:144, :256]
    pixels = np.stack((x * 229, y * 400, (x + y) * 145), axis=-1).astype('uint16')
    profile = _matrix_icc(False)
    for i in range(count):
        _profiled_png(source / f'A{i:03}.png', pixels + i * 631, profile)
    sequence, = find_sequences(source)
    output = tmp_path / ('local export %03d' + CODECS[settings.codec_id].extension)
    command = native_command(sequence, settings, output, [])
    description = '{"camera":"private details","mode":"sample"}'
    logs = []
    assert FFmpegRunner().run(command + ['--comment', description], on_log=logs.append) == 0, logs
    return output, description


def test_native_inspection_capabilities(native_binary):
    caps = json.loads(subprocess.check_output([str(native_binary), '--capabilities'], timeout=10))
    assert caps['video_inspection'] == {'demuxers': ['mov', 'matroska'],
        'decoders': ['h264', 'hevc', 'vp9', 'ffv1', 'prores', 'dnxhd', 'huffyuv', 'ffvhuff', 'rawvideo', 'libdav1d'],
        'verification': True}


@pytest.mark.parametrize('codec_id', CODEC_IDS)
def test_native_inspect_and_verify_every_movie_profile(native_binary, tmp_path, codec_id):
    settings = RenderSettings(codec_id=codec_id)
    movie, description = _render(tmp_path, settings)
    initial = inspect_video(movie)
    assert initial['verification'] is None
    assert initial['bytes'] == movie.stat().st_size
    assert initial['container'] == movie.suffix[1:]
    assert 'private' not in json.dumps(initial) and str(tmp_path) not in json.dumps(initial)
    tags = {'color_transfer': 'iec61966-2-1', 'color_primaries': 'bt709',
            'color_space': 'gbr' if codec_id in ('ffv1_mkv', 'ffvhuff_mkv', 'raw_rgb_mov') else 'bt709'}
    sampled, full = [verify_video(movie, settings, 256, 144, 9, full=mode, expected_tags=tags,
                                  expected_comment=description, timeout=30) for mode in (False, True)]
    assert sampled['verification']['samples'] == full['verification']['samples']
    assert [s['index'] for s in sampled['verification']['samples']] == [0, 4, 8]
    assert full['verification']['decoded_frames'] == 9
    assert sampled['streams'][0]['decoder_available']
    assert Fraction(sampled['streams'][0]['avg_rate']) == Fraction(24, 1)
    if codec_id in ('ffv1_mkv', 'h264_lossless_mp4', 'h265_lossless_mp4',
                    'huffyuv_mkv', 'ffvhuff_mkv', 'raw_rgb_mov', 'raw_yuv_mov'):
        raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-nostdin', '-threads', '1', '-i', str(movie),
            '-pix_fmt', CODECS[codec_id].pix_fmt, '-f', 'rawvideo', 'pipe:1'], timeout=15)
        size = 256 * 144 * (2 if codec_id in ('huffyuv_mkv', 'raw_yuv_mov') else 6)
        for sample in sampled['verification']['samples']:
            start = sample['index'] * size
            assert hashlib.sha256(raw[start:start + size]).hexdigest() == sample['sha256']


@pytest.mark.parametrize('codec_id,rate,count', [
    ('h264_mp4', 24000 / 1001, 13), ('ffv1_mkv', 30000 / 1001, 25), ('vp9_webm', 23.976, 11),
    ('prores_mov', 23.976, 1), ('dnxhr_mov', 29.97, 2), ('ffv1_mkv', 24, 1), ('h264_mp4', 24, 1),
])
def test_native_video_checks_fractional_rates_and_small_movies(native_binary, tmp_path, codec_id, rate, count):
    settings = RenderSettings(codec_id=codec_id, input_fps=rate, output_fps=rate)
    movie, _ = _render(tmp_path, settings, count)
    report = verify_video(movie, settings, 256, 144, count)
    assert len(report['verification']['samples']) == min(count, 3)
    assert Fraction(report['verification']['rate']) == Fraction(rate).limit_denominator(1_000_000)
    if rate == 24000 / 1001:
        with pytest.raises(ValueError, match='rate'):
            verify_video(movie, replace(settings, output_fps=23.976), 256, 144, count)


def test_native_verification_rejects_mismatches_and_incomplete_file(native_binary, tmp_path):
    settings = RenderSettings(codec_id='ffv1_mkv')
    movie, _ = _render(tmp_path, settings)
    with pytest.raises(ValueError, match='width'):
        verify_video(movie, settings, 258, 144, 9)
    with pytest.raises(ValueError, match='metadata'):
        verify_video(movie, settings, 256, 144, 9, expected_comment='a different project')
    with pytest.raises(ValueError, match='count|timestamp'):
        verify_video(movie, settings, 256, 144, 10)
    with pytest.raises(ValueError, match='rate'):
        verify_video(movie, replace(settings, output_fps=25), 256, 144, 9)
    with pytest.raises(ValueError, match='container'):
        verify_video(movie, replace(settings, codec_id='h264_mp4'), 256, 144, 9)
    with movie.open('r+b') as handle:
        handle.truncate(movie.stat().st_size // 2)
    for full in (False, True):
        with pytest.raises(ValueError):
            verify_video(movie, settings, 256, 144, 9, full=full)


def _ffmpeg(*args):
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', *map(str, args)], check=True,
                   timeout=15, capture_output=True)


def test_movie_metadata_inventory_rotation_start_audio_and_text(native_binary, tmp_path, capsys):
    base = tmp_path / 'video.mp4'
    final = tmp_path / 'rotated.mp4'
    subtitles = tmp_path / 'subtitle.srt'
    subtitles.write_text('1\n00:00:00,000 --> 00:00:00,100\nprivate note\n')
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=128x72:r=25:d=0.4',
            '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo:d=0.4', '-i', subtitles,
            '-map', '0:v', '-map', '1:a', '-map', '2:s', '-c:v', 'libx264', '-threads', '1',
            '-c:a', 'aac', '-c:s', 'mov_text', '-metadata:s:a:0', 'language=eng', base)
    _ffmpeg('-display_rotation:v:0', '90', '-i', base, '-map', '0', '-c', 'copy',
            '-metadata', 'title=private note', '-output_ts_offset', '2', final)
    assert cli.main(['inspect-video', str(final), '--json']) == 0
    data = json.loads(capsys.readouterr().out)
    video, audio, text = data['streams']
    assert data['start_us'] > 0 and video['start'] > 0
    assert abs(video['rotation']) == 90
    assert (audio['type'], audio['codec'], audio['channels'], audio['language']) == ('audio', 'aac', 2, 'eng')
    assert text['type'] == 'subtitle' and 'private' not in json.dumps(data)
    with pytest.raises(ValueError, match='streams'):
        verify_video(final, RenderSettings(output_fps=25), 128, 72, 10)


def test_variable_rate_is_inspectable_but_fails_cfr_verification(native_binary, tmp_path):
    movie = tmp_path / 'irregular.mp4'
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=128x72:r=24:d=0.5',
            '-vf', 'setpts=PTS+gte(N\\,5)*2', '-fps_mode', 'vfr', '-c:v', 'libx264', '-threads', '1', movie)
    data = inspect_video(movie)
    assert data['streams'][0]['frames'] == 12 and data['verification'] is None
    with pytest.raises(ValueError, match='rate|timestamp'):
        verify_video(movie, RenderSettings(), 128, 72, 12)


def test_worker_rejects_unsafe_media_and_options(native_binary, tmp_path):
    base = [str(native_binary), '--inspect-video']
    flags = ['--memory-mib', '512', '--timeout-ms', '1500']
    fake = tmp_path / 'playlist.mov'
    fake.write_text('#EXTM3U\n#EXTINF:5\nfile:///unrelated/media.mp4\n')
    link = tmp_path / 'alias.mov'
    link.symlink_to(fake)
    for path in (tmp_path, link, fake, Path('http://127.0.0.1/ignored.mp4'), Path('pipe:0')):
        result = subprocess.run([*base, str(path), *flags], capture_output=True, timeout=5)
        assert result.returncode != 0 and not result.stdout
    for extra in (['--timeout-ms', '200'], ['--filter-file', str(fake)], ['--verify-frames', '2'],
                  ['--option', 'enable_drefs', '1'], ['--output', str(fake)]):
        result = subprocess.run([*base, str(fake), *flags, *extra], capture_output=True, timeout=5)
        assert result.returncode != 0 and not result.stdout
    assert fake.read_text().startswith('#EXTM3U')
