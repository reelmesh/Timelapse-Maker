"""Small synthetic fixtures for the guarded local-video conversion run."""
import json
import struct
import subprocess

import pytest

from timelapse_maker import video_convert as convert
from timelapse_maker.engine import RenderSettings
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.video_inspect import inspect_video
from test_native import native_binary
from test_video_inspect_native import _ffmpeg, _render


@pytest.mark.parametrize('change', [dict(sample_aspect='3/2'), dict(pixel_format='yuv420p'), dict(bit_depth=8)])
def test_rewrap_rejects_changed_picture_interpretation(change):
    source = dict(index=0, type='video', codec='hevc', sample_aspect=None, pixel_format='yuv420p10le', bit_depth=10)
    convert._verify_rewrap_stream(source, dict(source, sample_aspect='1/1'))
    with pytest.raises(ValueError, match='Rewrap changed'):
        convert._verify_rewrap_stream(source, dict(source, **change))


def test_transcode_requires_the_displayed_shape_after_rotation_and_scaling():
    source = dict(width=128, height=72, sample_aspect='4/3', rotation=-90)
    stream = dict(width=180, height=320, sample_aspect='3/4')
    convert._verify_transcode_aspect(source, dict(container='mkv', streams=[stream]))
    with pytest.raises(ValueError, match='displayed aspect ratio'):
        convert._verify_transcode_aspect(source, dict(container='mkv', streams=[dict(stream, sample_aspect=None)]))
    # 128 × 4/3 display pixels rounds to 171 in WebM only.
    wide = dict(width=128, height=72, sample_aspect='171/128')
    convert._verify_transcode_aspect(dict(source, rotation=0), dict(container='webm', streams=[wide]))
    with pytest.raises(ValueError, match='displayed aspect ratio'):
        convert._verify_transcode_aspect(dict(source, rotation=0), dict(container='mov', streams=[wide]))


def test_native_transcode_inverts_anamorphic_pixels_on_quarter_turn(native_binary, tmp_path):
    base, source, target = tmp_path / 'base.mp4', tmp_path / 'portrait.mp4', tmp_path / 'output.mkv'
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=128x72:r=10:d=0.4', '-vf', 'setsar=4/3',
            '-c:v', 'libx264', '-threads', '1', base)
    _ffmpeg('-display_rotation:v:0', '90', '-i', base, '-c', 'copy', source)
    review = convert.review_conversion(source, target, mode='transcode', output_fps='10')
    assert review.video['sample_aspect'] == '4/3' and review.size == (72, 128)
    logs = []
    result = convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)
    stream, = inspect_video(target)['streams']
    assert (stream['width'], stream['height'], stream['rotation'], stream['sample_aspect']) == (72, 128, 0, '3/4')
    # FFV1 has no bitstream aspect field. A subsequent transcode must read
    # the display dimensions from Matroska even if the decoder has no ratio.
    second = tmp_path / 'again.mkv'
    review = convert.review_conversion(target, second, mode='transcode', output_fps='10')
    result = convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)
    assert inspect_video(second)['streams'][0]['sample_aspect'] == '3/4'


def _track_matrix(path, replacement=None):
    # The first track in these synthetic files is the video. A version 1
    # track header has three additional four-byte time fields.
    data = bytearray(path.read_bytes())
    track = data.index(b'tkhd')
    offset = track + (56 if data[track + 4] else 44)
    matrix = struct.unpack_from('>9i', data, offset)
    if replacement is not None:
        assert matrix == (65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30)
        struct.pack_into('>9i', data, offset, *replacement)
        path.write_bytes(data)
    return matrix


@pytest.mark.parametrize('element', [3, 6], ids=['shear', 'translation'])
def test_native_rejects_non_rotation_even_with_zero_reported_angle(native_binary, tmp_path, element):
    source, output = tmp_path / 'camera.mp4', tmp_path / 'pictures'
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=128x72:r=10:d=0.3', '-c:v', 'libx264', '-threads', '1', source)
    matrix = list(_track_matrix(source))
    matrix[element] = 65536
    _track_matrix(source, matrix)
    review = convert.review_conversion(source, output, indexes=(0,))
    assert review.video['rotation'] == 0
    logs = []
    result = convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert not result.success and any('video orientation' in line for line in logs), (result, logs)
    assert not output.exists() and not list(tmp_path.glob('.ptm-job-*'))


def test_native_rewrap_preserves_audio_trim_and_translated_rotation(native_binary, tmp_path):
    source, target = tmp_path / 'camera.mp4', tmp_path / 'copy.mov'
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=128x72:r=25:d=0.4',
            '-f', 'lavfi', '-i', 'sine=frequency=587:sample_rate=48000:duration=0.4',
            '-c:v', 'libx264', '-threads', '1', '-c:a', 'aac', '-metadata', 'comment=private camera', source)
    # A phone can rotate clockwise then translate by one original frame height.
    matrix = (0, 65536, 0, -65536, 0, 0, 72 << 16, 0, 1 << 30)
    _track_matrix(source, matrix)
    assert inspect_video(source)['comment_sha256']
    logs = []
    review = convert.review_conversion(source, target, mode='rewrap')
    result = convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)
    assert _track_matrix(target) == matrix
    assert inspect_video(target)['comment_sha256'] is None

    def audio(path):
        packets = json.loads(subprocess.check_output(
            ['ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_packets', '-of', 'json', str(path)],
            timeout=15))['packets']
        trim = [(i, s['skip_samples'], s['discard_padding']) for i, p in enumerate(packets)
                for s in p.get('side_data_list', []) if s['side_data_type'] == 'Skip Samples']
        pcm = subprocess.check_output(['ffmpeg', '-v', 'error', '-nostdin', '-threads', '1', '-i', str(path),
                                       '-map', '0:a:0', '-f', 's16le', 'pipe:1'], timeout=15)
        return trim, pcm

    trim, pcm = audio(source)
    assert trim and trim[0][1] > 0 and any(pcm)
    assert audio(target) == (trim, pcm)
    pictures = tmp_path / 'rotated'
    extraction = convert.review_conversion(target, pictures, indexes=(0,), omit_other_streams=True)
    assert extraction.size == (72, 128)
    result = convert.convert_video(extraction, FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)


def test_native_rewrap_cannot_publish_truncated_audio_tail(native_binary, tmp_path):
    source, target = tmp_path / 'recording.mp4', tmp_path / 'copy.mov'
    _ffmpeg('-f', 'lavfi', '-i', 'testsrc2=s=128x72:r=25:d=0.2',
            '-f', 'lavfi', '-i', 'sine=sample_rate=48000:duration=0.5',
            '-c:v', 'libx264', '-threads', '1', '-c:a', 'aac', '-movflags', '+faststart', source)
    packets = json.loads(subprocess.check_output(
        ['ffprobe', '-v', 'error', '-show_packets', '-of', 'json', str(source)], timeout=15))['packets']
    last = max(packets, key=lambda packet: int(packet['pos']))
    assert last['codec_type'] == 'audio'
    # Leave all the video, the audio index and every earlier audio packet.
    with source.open('r+b') as handle:
        handle.truncate(int(last['pos']))
    review = convert.review_conversion(source, target, mode='rewrap')
    logs = []
    result = convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert not result.success and any('indexed audio packets' in line or 'cannot read complete video packets' in line
                                      for line in logs), (result, logs)
    assert not target.exists() and not list(tmp_path.glob('.ptm-job-*'))


def test_native_rewrap_refuses_sub_millisecond_rounding(native_binary, tmp_path):
    source, _ = _render(tmp_path, RenderSettings(codec_id='vp9_webm', input_fps=24, output_fps=24), count=4)
    # A 500,000 ns EBML timestamp scale places the third packet at 41.5 ms.
    # The destination muxer can only represent whole milliseconds.
    scale = bytes.fromhex('2a d7 b1 83 0f 42 40')
    data = source.read_bytes()
    assert data.count(scale) == 1
    source.write_bytes(data.replace(scale, scale[:4] + (500_000).to_bytes(3, 'big')))
    target = tmp_path / 'rounded.mkv'
    review = convert.review_conversion(source, target, mode='rewrap')
    assert review.video['time_base'] == '1/2000'
    logs = []
    result = convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert not result.success and any('exact packet timestamps' in line for line in logs), (result, logs)
    assert not target.exists() and not list(tmp_path.glob('.ptm-job-*'))


def test_native_irregular_timestamps_override_nominal_rate_during_transcode(native_binary, tmp_path):
    np = pytest.importorskip('numpy')
    frames = np.empty((6, 32, 64, 3), dtype='<u2')
    frames[:] = np.arange(6)[:, None, None, None] * 7331 + 31
    source, target = tmp_path / 'irregular.mkv', tmp_path / 'timed.mkv'
    filters = r'format=gbrp16le,settb=1/1000,setpts=PTS+17*gte(N\,2)+41*gte(N\,4)'
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb48le',
                    '-video_size', '64x32', '-framerate', '10', '-i', 'pipe:0', '-vf', filters,
                    '-fps_mode', 'passthrough', '-enc_time_base', '1:1000', '-c:v', 'ffv1', '-level', '3',
                    '-threads', '1', '-output_ts_offset', '2', str(source)], input=frames.tobytes(),
                   check=True, timeout=15, capture_output=True)
    pts = subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'packet=pts',
                                   '-of', 'csv=p=0', str(source)], timeout=15)
    assert list(map(int, pts.split())) == [2000, 2100, 2217, 2317, 2458, 2558]
    review = convert.review_conversion(source, target, mode='transcode', output_fps='20', start='0.008', end='0.558')
    logs = []
    result = convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-nostdin', '-threads', '1', '-i', str(target),
                                   '-fps_mode', 'passthrough', '-pix_fmt', 'rgb48le', '-f', 'rawvideo', 'pipe:1'],
                                  timeout=15)
    # Sample at 8, 58, 108, ... 508 ms. The frame at exactly 458 ms is
    # visible, and the frame at the exclusive 558 ms end is omitted.
    assert raw == frames[[0, 0, 1, 1, 1, 2, 2, 3, 3, 4, 4]].tobytes()
