"""Path-free reports from the packaged, local-only movie reader."""
from __future__ import annotations

import argparse
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import re
import stat
import time

from .engine import delivery_codec
from .hardware import worker_limits
from .native import native_executable
from .playback import DECODE_LOCK
from .runner import FFmpegRunner

_DECODERS = {'libx264': 'h264', 'libx265': 'hevc', 'h264_nvenc': 'h264', 'hevc_nvenc': 'hevc',
             'libvpx-vp9': 'vp9', 'ffv1': 'ffv1', 'prores_ks': 'prores', 'dnxhd': 'dnxhd',
             'huffyuv': 'huffyuv', 'ffvhuff': 'ffvhuff', 'rawvideo': 'rawvideo', 'libaom-av1': 'av1'}
_PROFILES = {
    'prores_proxy_mov': 'Proxy', 'prores_lt_mov': 'LT', 'prores_422_mov': 'Standard',
    'prores_mov': 'HQ', 'prores_4444_mov': '4444', 'prores_4444_xq_mov': 'XQ',
    'dnxhr_lb_mov': 'DNXHR LB', 'dnxhr_sq_mov': 'DNXHR SQ', 'dnxhr_mov': 'DNXHR HQ',
    'dnxhr_hqx_mov': 'DNXHR HQX', 'dnxhr_444_mov': 'DNXHR 444',
    'vp9_webm': 'Profile 0', 'vp9_10bit_webm': 'Profile 2',
    'h264_lossless_mp4': 'High 4:4:4 Predictive', 'h265_lossless_mp4': 'Rext',
    'h265_10bit_mp4': 'Main 10', 'h265_nvenc_10bit_mp4': 'Main 10',
    'av1_webm': 'Main', 'av1_10bit_webm': 'Main', 'av1_12bit_webm': 'Professional',
}
_COLOR_TAGS = {'color_primaries', 'color_transfer', 'color_space', 'color_range'}


def _identity(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size < 8:
        raise ValueError('Choose a local, nonempty regular video file. Links are unavailable.')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read(path, runner, timeout, flags=()):
    if type(timeout) not in (int, float) or not 0.1 <= timeout <= 3600:
        raise ValueError('Inspection timeout must be between 0.1 and 3600 seconds.')
    path = Path(path).expanduser().absolute()
    identity = _identity(path)
    binary = native_executable()
    if binary is None:
        raise ValueError('Video inspection requires a native renderer with local video readers.')
    runner = runner or FFmpegRunner()
    deadline = time.monotonic() + timeout
    while not DECODE_LOCK.acquire(timeout=0.1):
        if runner._cancelled.is_set():
            raise ValueError('Video inspection cancelled.')
        if time.monotonic() >= deadline:
            raise ValueError('Video inspection timed out waiting for the decoder.')
    try:
        memory, _ = worker_limits(gpus=())
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError('Video inspection timed out waiting for the decoder.')
        command = [str(binary), '--inspect-video', str(path), '--ptm-native=1',
                   '--memory-mib', memory, '--timeout-ms', str(max(1, int(remaining * 1000))), *flags]
        raw = runner.inspect(command, timeout=remaining)
    finally:
        DECODE_LOCK.release()
    if runner._cancelled.is_set():
        raise ValueError('Video inspection cancelled.')
    if _identity(path) != identity:
        raise ValueError('The video changed during inspection. Check it again.')
    try:
        data = json.loads(raw)
        streams = data['streams']
        if (data['version'] != 1 or data['bytes'] != identity[2]
                or data['container'] not in ('mov', 'mp4', 'mkv', 'webm')
                or not isinstance(streams, list) or not 1 <= len(streams) <= 64
                or not any(s['type'] == 'video' and not s['attached_picture'] for s in streams)
                or any(s['index'] != i or not isinstance(s['codec'], str) for i, s in enumerate(streams))
                or bool(flags) != isinstance(data['verification'], dict)):
            raise ValueError
        return data
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError('Invalid native video inspection report.') from None


def inspect_video(path, *, runner=None, timeout=15.0):
    """Read metadata. A reported frame count is a header claim, never a successful decode."""
    return _read(path, runner, timeout)


def _check_report(data, codec, width, height, frames, full, expected_comment, expected_tags, timecode):
    if data['container'] != codec.extension[1:] or len(data['streams']) != (2 if timecode else 1):
        raise ValueError('Unexpected container or additional streams in the encoded video.')
    stream = data['streams'][0]
    if timecode:
        track = data['streams'][1]
        if (track['type'] != 'data' or track['codec'] != 'tmcd' or track['timecode'] != timecode
                or stream['timecode'] != timecode):
            raise ValueError('Missing or inconsistent MOV timecode.')
    elif stream.get('timecode'):
        raise ValueError('Unexpected timecode in the encoded video.')
    pixel_format = codec.pix_fmt
    if codec.id.startswith('prores_4444'):
        pixel_format = 'yuv444p12le'  # The FFmpeg decoder expands the encoder's 10-bit input.
    if pixel_format == 'p010le':
        pixel_format = 'yuv420p10le'
    if expected_tags.get('color_range') == 'pc' and pixel_format == 'yuv420p' and stream['pixel_format'] == 'yuvj420p':
        pixel_format = 'yuvj420p'
    expected = dict(type='video', codec=_DECODERS[codec.codec], pixel_format=pixel_format,
                    width=width, height=height, rotation=0, attached_picture=False)
    if codec.id in _PROFILES:
        expected['profile'] = _PROFILES[codec.id]
    for key, value in {**expected, **expected_tags}.items():
        if stream[key] != value:
            raise ValueError(f'Verification failed for {key}. Expected {value}, read {stream[key]}.')
    if stream['frames'] not in (None, frames) or stream['start'] not in (None, 0):
        raise ValueError('The declared video frame count or start time differs from the export.')
    if expected_comment is not None:
        digest = hashlib.sha256(expected_comment.encode()).hexdigest() if expected_comment else None
        if data['comment_sha256'] != digest:
            raise ValueError('The exported project metadata is missing or changed.')
    result = data['verification']
    samples = result['samples']
    if (result['mode'] != ('full' if full else 'sampled') or result['frames'] != frames
            or result['decoded_frames'] != (frames if full else len(samples))
            or [s['index'] for s in samples] != sorted({0, frames // 2, frames - 1})
            or any(not re.fullmatch('[0-9a-f]{64}', s['sha256']) for s in samples)):
        raise ValueError('The decoded frame count or representative frame checks are incomplete.')
    rate = Fraction(result['rate'])
    base = Fraction(stream['time_base'])
    if rate <= 0 or base <= 0 or any(s['pts'] != int(s['index'] / (rate * base) + Fraction(1, 2)) for s in samples):
        raise ValueError('The decoded video timestamps differ from the export.')


def verify_video(path, settings, width, height, frames, *, runner=None, timeout=600.0,
                 full=False, expected_comment=None, expected_tags=None):
    """Validate a staged export before publication. Report the exact subset of frames checked."""
    codec = delivery_codec(settings)
    if (any(type(n) is not int or not 2 <= n <= 32768 for n in (width, height))
            or type(frames) is not int or not 1 <= frames <= 10_000_000 or type(full) is not bool
            or type(settings.output_fps) not in (int, float) or not 0 < settings.output_fps <= 1000):
        raise ValueError('Invalid output geometry, frame count, rate or verification mode.')
    tags = {} if expected_tags is None else expected_tags
    if not isinstance(tags, dict) or tags.keys() - _COLOR_TAGS or any(not isinstance(v, str) for v in tags.values()):
        raise ValueError('Unknown or invalid expected colour tag.')
    flags = ['--verify-frames', str(frames), '--verify-fps', settings.rate or str(settings.output_fps),
             '--full-decode', str(int(full))]
    data = _read(path, runner, timeout, flags)
    try:
        if settings.enc_level and data['streams'][0]['level'] != int(settings.enc_level.replace('.', '')):
            raise ValueError('The encoded H.264 level differs from the export.')
        _check_report(data, codec, width, height, frames, full, expected_comment, tags, settings.timecode)
        if ((settings.rate and data['verification']['rate'] != settings.rate) or
                not math.isclose(float(Fraction(data['verification']['rate'])), settings.output_fps, rel_tol=1e-6)):
            raise ValueError('The verified video rate differs from the export.')
    except (KeyError, TypeError, IndexError, ZeroDivisionError, OverflowError):
        raise ValueError('Incomplete native video verification report.') from None
    return data


def add_arguments(commands):
    command = commands.add_parser('inspect-video', help='Inspect local MOV, MP4, Matroska or WebM streams.')
    command.add_argument('path', type=Path, help='Local video file.')
    command.add_argument('--json', action='store_true', default=argparse.SUPPRESS)


def dispatch(args, emit):
    report = inspect_video(args.path)
    if args.json:
        emit(report, True)
    else:
        print(f"{report['container'].upper()} · {report['bytes']:,} bytes · metadata only")
        for stream in report['streams']:
            details = [str(stream['index']), stream['type'], stream['codec']]
            if stream['type'] == 'video':
                details.extend([f"{stream['width']} × {stream['height']}", stream['pixel_format'] or 'unknown format',
                                f"{stream['avg_rate']} fps average" if stream['avg_rate'] else 'unknown rate'])
                if stream['rotation']:
                    details.append(f"{stream['rotation']}° rotation")
            if stream.get('timecode'):
                details.append(stream['timecode'])
            if stream.get('language'):
                details.append(stream['language'])
            print(' · '.join(details))
    return 0
