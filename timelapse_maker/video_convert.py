"""Reviewed local video conversions. Destinations must be new, and no streams disappear implicitly."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import csv
from dataclasses import dataclass, replace
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import sys
import uuid

from ._scratch import check_input_folder, only_created_folders
from ._storage import _sync_directory, atomic_write_text, check_output_storage
from .engine import BROADCAST_RATES, CODECS, RenderSettings, delivery_codec
from .hardware import worker_limits
from .native import PHOTO_FORMATS, native_executable
from .photo_export import _check_numbered, _journal, _record_photo, _stamp, _verify_digest, _verify_png
from .playback import DECODE_LOCK
from .preferences import freeze_runtime_preferences
from .preview import output_size
from .rendering import (OutputReview, RenderResult, _directory_id, _export_lock, _output_identity,
                        _run_destination, protect_project_files)
from .runner import FFmpegRunner
from .size_estimate import (RAW_BYTES, check_dpx_space, check_uncompressed_space, dpx_bytes, estimate_bytes,
                            uncompressed_demand)
from .video_inspect import _identity, inspect_video, verify_video

_MODES = ('frames', 'transcode', 'rewrap')
_SCALES = ('original', '720p', '1080p', '4k')
_MATRICES = {'gbr', 'bt709', 'fcc', 'bt470bg', 'smpte170m', 'smpte240m', 'ycgco', 'bt2020nc', 'bt2020c',
             'smpte2085', 'chroma-derived-nc', 'chroma-derived-c', 'ictcp', 'ipt-c2', 'ycgco-re', 'ycgco-ro'}
_REWRAP = {
    'mp4': {'h264', 'hevc', 'aac', 'mov_text'},
    'mov': {'h264', 'hevc', 'prores', 'dnxhd', 'aac', 'mov_text', 'pcm_s16le', 'pcm_s24le'},
    'webm': {'vp9', 'av1', 'opus', 'vorbis', 'webvtt'},
    'mkv': {'vp9', 'av1', 'ffv1', 'h264', 'hevc', 'prores', 'aac', 'opus', 'vorbis', 'webvtt', 'subrip', 'ass'},
}


def _seconds(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,6})?', value):
        raise ValueError('Enter seconds between 0 and 999999.999999, with up to six decimal places.')
    return int(Fraction(value) * 1_000_000)


def _preset(rate, codec_id, scale):
    if not isinstance(rate, str):
        raise ValueError('Supply a decimal rate or an exact broadcast rate.')
    if rate in BROADCAST_RATES:
        fps = BROADCAST_RATES[rate]
    else:
        fps = _seconds(rate) / 1_000_000
        rate = ''
    if not 1 <= fps <= 120 or scale not in _SCALES:
        raise ValueError('Choose a supported size and an output rate between 1 and 120 fps.')
    if not isinstance(codec_id, str) or codec_id not in CODECS or CODECS[codec_id].hardware:
        raise ValueError('Choose a supported software video profile.')
    return RenderSettings(codec_id=codec_id, crf=CODECS[codec_id].crf or 23, output_fps=fps,
                          rate=rate, scale=scale)


def _stream_key(stream):
    # MP4 writes ISO 639 "und" for an unspecified language. MOV writes
    # QuickTime 0x7fff, which the demuxer reports as no language.
    return (stream['type'], stream['codec'], stream.get('rotation'), stream.get('language') or 'und',
            stream.get('disposition'), stream.get('width'), stream.get('height'),
            stream.get('sample_rate'), stream.get('channels'))


def _verify_rewrap_stream(source, copied):
    if _stream_key(source) != _stream_key(copied):
        raise ValueError(f"Rewrap changed stream {source['index']}. "
                         f"Expected {_stream_key(source)}, read {_stream_key(copied)}.")
    if source['type'] == 'video':
        # Identical packets can display differently if the container drops
        # an anamorphic pixel shape or a declared colour interpretation.
        if Fraction(source.get('sample_aspect') or 1) != Fraction(copied.get('sample_aspect') or 1):
            raise ValueError('Rewrap changed the sample aspect ratio.')
        for field in ('pixel_format', 'bit_depth', 'color_primaries', 'color_transfer', 'color_space', 'color_range'):
            value = source.get(field)
            if value not in (None, 'unknown', 'unspecified', 'reserved') and copied.get(field) != value:
                raise ValueError(f'Rewrap changed {field}. Expected {value}, read {copied.get(field)}.')


def _verify_transcode_aspect(source, output):
    if 'sample_aspect' not in source:
        return  # Older inspection reports have no pixel shape to compare.
    display = Fraction(source['width'], source['height']) * Fraction(source['sample_aspect'] or 1)
    if abs(source['rotation']) == 90:
        display = 1 / display
    stream = output['streams'][0]
    expected = display * stream['height']
    actual = Fraction(stream['sample_aspect'] or 1) * stream['width']
    if actual == expected:
        return
    # WebM stores whole display pixels. Matroska may omit the display
    # dimensions when the nearest integer width equals the encoded width.
    rounded = int(expected + Fraction(1, 2))
    omitted = output['container'] == 'mkv' and rounded == stream['width']
    if actual == rounded and (output['container'] == 'webm' or omitted):
        return
    raise ValueError('Transcode changed the displayed aspect ratio.')


@dataclass(frozen=True)
class ConversionReview:
    source: Path
    identity: tuple[int, ...]
    location: OutputReview
    mode: str
    start_us: int
    end_us: int
    interval_us: int
    indexes: tuple[int, ...]
    settings: RenderSettings
    format: str
    omit_other_streams: bool
    metadata: str

    @property
    def paths(self):
        return self.location.paths

    @property
    def video(self):
        return next(s for s in json.loads(self.metadata)['streams']
                    if s['type'] == 'video' and not s['attached_picture'])

    @property
    def size(self):
        stream = self.video
        w, h = stream['width'], stream['height']
        if self.mode != 'rewrap' and abs(stream['rotation']) == 90:
            w, h = h, w
        return output_size(self.settings, (w, h))

    def estimated_frames(self):
        """Planning only. A sparse source can contain empty sampling intervals."""
        if self.indexes:
            return len(self.indexes)
        if self.mode == 'frames' and not self.interval_us:
            return self.video['frames'] if not (self.start_us or self.end_us) else None
        stop = self.end_us or json.loads(self.metadata)['duration_us']
        if not stop or stop <= self.start_us:
            return None
        length = stop - self.start_us
        if self.interval_us:
            return math.ceil(Fraction(length, self.interval_us))
        rate = Fraction(self.settings.rate or str(self.settings.output_fps))
        return math.ceil(length * rate / 1_000_000)

    def raw_demand(self):
        if self.mode != 'transcode' or self.settings.codec_id not in RAW_BYTES:
            return None
        frames = self.estimated_frames()
        if not frames:
            raise ValueError('Uncompressed video needs a known duration. Supply an end time or frame indexes.')
        return uncompressed_demand(self.settings, *self.size, frames), frames

    def summary(self):
        video = self.video
        report = json.loads(self.metadata)
        streams = [{**s, 'action': 'copy' if self.mode == 'rewrap' else
                    'convert' if s['index'] == video['index'] else 'omit'} for s in report['streams']]
        raw = self.raw_demand()
        frames = self.estimated_frames() if self.mode != 'rewrap' else None
        size = None
        if self.mode == 'transcode' and frames:
            size = estimate_bytes(self.settings, *self.size, frames, self.settings.output_fps)
        elif self.mode == 'frames' and self.format == 'dpx' and frames:
            size = dpx_bytes(*self.size, frames)
        elif self.mode == 'rewrap':
            size = report.get('bytes')
        return dict(mode=self.mode, streams=streams, input_container=report['container'],
                    estimated_bytes=size, estimated_frames=frames,
                    **(dict(playback_bytes_per_second=raw[0][1]) if raw else {}),
                    input_duration_us=report['duration_us'], width=self.size[0], height=self.size[1],
                    format=self.format if self.mode == 'frames' else self.paths[0].suffix[1:],
                    codec_id=self.settings.codec_id if self.mode == 'transcode' else None,
                    output_fps=(self.settings.rate or str(self.settings.output_fps)) if self.mode == 'transcode' else None,
                    start_us=self.start_us, end_us=self.end_us or None, interval_us=self.interval_us or None,
                    indexes=list(self.indexes), metadata=(
                        'Source container tags are omitted. Copied streams may still contain embedded metadata.'
                        if self.mode == 'rewrap' else 'Source title, camera and location tags are omitted.'))


def review_conversion(input_path, destination, *, mode='frames', start='0', end='', interval='', indexes=(),
                      output_fps='24', format='png', codec_id='ffv1_mkv', omit_other_streams=False,
                      scale='original', project_path=None, runner=None):
    if mode not in _MODES or type(omit_other_streams) is not bool:
        raise ValueError('Choose frames, transcode or rewrap and an explicit stream policy.')
    if not isinstance(format, str) or format not in PHOTO_FORMATS:
        raise ValueError('Unknown photo format.')
    if (not isinstance(indexes, (list, tuple)) or len(indexes) > 1024 or
            any(type(n) is not int or not 0 <= n < 10_000_000 for n in indexes)
            or tuple(indexes) != tuple(sorted(set(indexes)))):
        raise ValueError('Choose up to 1024 distinct, increasing zero-based frame indexes.')
    begin = _seconds(start)
    stop = _seconds(end) if end != '' else 0
    step = _seconds(interval) if interval != '' else 0
    if (end != '' and stop <= begin) or (interval != '' and not step):
        raise ValueError('End must follow start and interval must be positive.')
    if indexes and (begin or stop or step):
        raise ValueError('Choose frame indexes or a time interval.')
    if mode != 'frames' and format != 'png':
        raise ValueError('Choose a photo format only when extracting frames.')
    if mode != 'transcode' and (codec_id != 'ffv1_mkv' or output_fps != '24'):
        raise ValueError('Output frame rate and movie codec apply to transcoding only.')
    if mode == 'rewrap' and (begin or stop or step or indexes or omit_other_streams or scale != 'original'):
        raise ValueError('Rewrap copies complete streams. Choose transcode to trim, sample or omit streams.')
    settings = _preset(output_fps, codec_id, scale)
    source = Path(input_path).expanduser().absolute()
    identity = _identity(source)
    check_input_folder(source)
    source = source.resolve(strict=True)
    target = Path(destination).expanduser().absolute()
    if not str(destination).strip() or target.name in ('', '.', '..') or target.resolve() == source:
        raise ValueError('Choose a new destination different from the source video.')
    protected = Path(project_path).expanduser().resolve() if project_path is not None else None
    protect_project_files((target,), protected)
    prior = _output_identity(target)
    if prior[1] is not None:
        raise ValueError('The destination already exists. Conversions never merge or overwrite.')
    parent = target.parent.resolve()
    location = OutputReview('', (target,), (prior,), parent, _directory_id(parent), protected)
    if mode == 'transcode' and target.suffix != CODECS[codec_id].extension:
        raise ValueError(f'This video profile requires a {CODECS[codec_id].extension} file.')
    report = inspect_video(source, runner=runner)
    if _identity(source) != identity:
        raise ValueError('Video changed during review.')
    streams = report['streams']
    pictures = [s for s in streams if s['type'] == 'video' and not s['attached_picture']]
    if len(pictures) != 1:
        raise ValueError('Choose a video with one main picture stream.')
    video, = pictures
    if mode == 'rewrap':
        destination_type = target.suffix[1:]
        family = {'mp4', 'mov'} if report['container'] in ('mov', 'mp4') else {'mkv', 'webm'}
        if (destination_type not in family or destination_type == report['container'] or
                any(s['codec'] not in _REWRAP[destination_type] or s['attached_picture'] for s in streams)):
            raise ValueError('Rewrap needs compatible streams in MOV ↔ MP4 or WebM ↔ MKV.')
    else:
        if len(streams) > 1 and not omit_other_streams:
            types = ', '.join(f"{s['type']} ({s['codec']})" for s in streams if s['index'] != video['index'])
            raise ValueError(f'This would omit {types}. Explicitly omit other streams or choose a compatible rewrap.')
        if not video['decoder_available']:
            raise ValueError('No packaged CPU decoder for this video.')
        if video['rotation'] not in (-180, -90, 0, 90, 180):
            raise ValueError('Only quarter-turn video orientation is supported.')
        if video['color_transfer'] in ('smpte2084', 'arib-std-b67'):
            raise ValueError('HDR transfer conversion is unavailable. Use a colour-managed editor.')
        if indexes and video['frames'] and indexes[-1] >= video['frames']:
            raise ValueError('Selected frame lies outside the declared video.')
    review = ConversionReview(source, identity, location, mode, begin, stop, step, tuple(indexes),
                              settings, format, omit_other_streams, json.dumps(report, sort_keys=True))
    review.size
    review.raw_demand()
    return review


def _command(review, target):
    binary = native_executable()
    if not binary:
        raise ValueError('Video conversion requires the packaged native worker.')
    temporary = target.parent / f'.ptm-job-{uuid.uuid4().hex}' / target.name
    command = [str(binary), '--ptm-native=1', '--convert-video', str(review.source),
               '--conversion-mode', review.mode, '--output', str(target), '--temporary', str(temporary),
               '--memory-mib', worker_limits(gpus=())[0], '--timeout-ms', '3600000']
    if review.mode != 'rewrap':
        settings = review.settings
        codec = PHOTO_FORMATS[review.format] if review.mode == 'frames' else delivery_codec(settings)
        command += ['--start-us', str(review.start_us), '--end-us', str(review.end_us),
                    '--interval-us', str(review.interval_us), '--indexes', ','.join(map(str, review.indexes)) or '-',
                    '--omit-other-streams', str(int(review.omit_other_streams)), '--scale', settings.scale,
                    '--output-fps', settings.rate or str(settings.output_fps), '--encoder', codec.codec,
                    '--pixel-format', codec.pix_fmt]
        options = codec.options(settings.crf)
        for key, value in zip(options[::2], options[1::2]):
            command += ['--option', key.lstrip('-').removesuffix(':v'), value]
    return command


def _timing(review, staged, cancelled):
    """Stream the private worker's source-index and presentation-time map."""
    path = staged.parent / '.ptm-video-timing'
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 1 <= info.st_size <= 320_000_000:
            raise ValueError('Invalid video timing record.')
        width, height = review.size
        video = review.video
        base = Fraction(video['time_base'])
        continuous = review.mode == 'transcode' and not (review.indexes or review.interval_us)
        header = stream.readline(100)
        geometry = f"{width} {height} {video['time_base']}".encode()
        if continuous:
            prefix = b'PTM2 ' + geometry + b' '
            rate = header[len(prefix):]
            if not header.startswith(prefix) or not re.fullmatch(rb'[1-9][0-9]{0,6}/[1-9][0-9]{0,6}\n', rate):
                raise ValueError('Converted size or timing differs from the review.')
            rate = Fraction(rate.decode().strip())
            if not math.isclose(rate, review.settings.output_fps, rel_tol=1e-6) or (
                    review.settings.rate and rate != Fraction(review.settings.rate)):
                raise ValueError('Converted frame rate differs from the review.')
            # Use a common integer clock. A nominal presentation may differ
            # from its encoded timestamp by half an input time-base unit.
            scale = base.denominator * rate.numerator
            tick = review.start_us * scale
            step = 1_000_000 * base.denominator * rate.denominator
            unit = 1_000_000 * base.numerator * rate.numerator
        elif header != b'PTM1 ' + geometry + b'\n':
            raise ValueError('Converted size or timing differs from the review.')
        previous_bin = -1
        last = (-1, -1)
        count = 0
        while line := stream.readline(64):
            if cancelled():
                raise ValueError('Video conversion cancelled.')
            if not re.fullmatch(rb'[0-9]{1,8} [0-9]{1,19}\n', line):
                raise ValueError('Invalid selected video frame.')
            index, pts = map(int, line.split())
            if (index >= 10_000_000 or count >= 10_000_000 or index < last[0] or pts < last[1]
                    or (index == last[0]) != (pts == last[1]) or not continuous and index == last[0]
                    or (index == 0) != (pts == 0) or video['frames'] and index >= video['frames']
                    or review.indexes and (count >= len(review.indexes) or index != review.indexes[count])):
                raise ValueError('Converted frame order differs from the plan.')
            # A duration-preserving transcode can hold the picture already on
            # screen at the trim point. An extraction begins at the next picture.
            if continuous:
                if (review.end_us and tick >= review.end_us * scale or pts * unit > tick + unit // 2 or
                        count and index != last[0] and pts * unit < tick - step - unit // 2):
                    raise ValueError('Converted picture differs from the requested presentation time.')
                tick += step
            else:
                us = pts * base.numerator * 1_000_000 // base.denominator
                if us < review.start_us or (review.end_us and us >= review.end_us):
                    raise ValueError('Converted frame falls outside the reviewed interval.')
                if review.interval_us:
                    current = (us - review.start_us) // review.interval_us
                    if current <= previous_bin:
                        raise ValueError('More than one frame selected in a sampling interval.')
                    previous_bin = current
            last = (index, pts)
            count += 1
            yield index, pts
        if not count or review.indexes and len(review.indexes) != count:
            raise ValueError('The requested range did not yield every selected frame.')


def _verify_files(review, folder, runner, status):
    extension = PHOTO_FORMATS[review.format].extension
    size = review.size
    cancelled = runner._cancelled.is_set
    if not stat.S_ISDIR(folder.lstat().st_mode):
        raise ValueError('The staged video frame directory changed.')
    with os.scandir(folder) as entries:
        count = sum(1 for _ in entries) - (review.format != 'png')
    if not 1 <= count <= 10_000_000:
        raise ValueError('Unexpected number of extracted photographs.')
    manifest = review.summary()
    digest = hashlib.sha256()
    manifest.update(version=1, count=count, pattern=f'frame-%08d{extension}', frame_map='frames.csv',
                    source_index_base=0, first_number=1, time_base=review.video['time_base'])
    with _journal(folder, review.format, size, count) as (journal, colour), (
            folder / 'frames.csv').open('x', newline='', encoding='utf-8') as stream:
        rows = csv.writer(stream)
        rows.writerow(('path', 'source_index', 'relative_pts', 'bytes', 'sha256'))
        for tick, (index, pts) in enumerate(_timing(review, folder, cancelled), 1):
            path = folder / f'frame-{tick:08}{extension}'
            _record_photo(digest, path)
            if journal is None:
                colour, checksum, length = _verify_png(path, size, cancelled)
            else:
                checksum, length = _verify_digest(path, size, journal, cancelled)
            if manifest.setdefault('colour', colour) != colour:
                raise ValueError('Extracted colour declarations changed in the video.')
            rows.writerow((path.name, index, pts, length, checksum))
            status('Verifying', tick, count)
        if tick != count:
            raise ValueError('Extracted file count differs from the timing map.')
        stream.flush()
        os.fsync(stream.fileno())
        frame_map = _stamp(os.fstat(stream.fileno()))
    atomic_write_text(folder / 'manifest.json', json.dumps(manifest, indent=2, allow_nan=False) + '\n', overwrite=False)
    return count, digest.digest(), frame_map, _stamp((folder / 'manifest.json').lstat())


@freeze_runtime_preferences
def convert_video(review, runner, *, validate_only=False, status=None, log=None):
    """Execute exactly one reviewed local conversion and publish only a verified result."""
    paths = ()
    unchecked = ()
    cancelled = runner._cancelled.is_set
    try:
        if not isinstance(review, ConversionReview) or type(validate_only) is not bool:
            raise ValueError('Review the video conversion and supply a boolean validation choice.')
        location = review.location
        paths = location.paths
        target, = paths
        def report(phase, frame=0, total=None):
            if status:
                status(phase, 1, 1, target.name, frame, total)
            if cancelled():
                raise ValueError('Video conversion cancelled.')

        def check_source():
            check_input_folder(review.source)
            if _identity(review.source) != review.identity:
                raise ValueError('The source video changed. Review the conversion again.')
            location.check(0)
            protect_project_files(paths, location.project_path)

        frames = review.mode == 'frames'
        owned = set()
        verified = None

        def validate_frames(staged):
            count, digest, frame_map, manifest = verified
            if (_directory_id(staged) not in owned or _stamp((staged / 'frames.csv').lstat()) != frame_map
                    or _stamp((staged / 'manifest.json').lstat()) != manifest):
                raise ValueError('The extracted frame directory or manifest changed before publication.')
            _check_numbered(staged, review.format, count, digest, cancelled, other_files=2)

        def execute(staged, overwrite):
            nonlocal verified
            if overwrite:
                raise ValueError('Video conversion requires a new file or folder.')
            check_source()
            report('Checking')
            command = _command(review, staged)
            with DECODE_LOCK:
                if runner.run(command + ['--preflight', '1'], on_log=log):
                    raise ValueError('Video conversion preflight failed. Check the worker log.')
            check_source()
            if validate_only:
                return 0

            observed = None
            def observe():
                nonlocal observed
                stamp = _stamp(staged.lstat(), directory=True)
                if observed and stamp[:2] != observed:
                    raise ValueError('The extracted frame directory was replaced.')
                observed = stamp[:2]
                return stamp

            def notify(callback, *args):
                # The worker publishes the whole folder at once. A callback may cancel or move it.
                try:
                    before = observe() if frames else None
                except FileNotFoundError:
                    before = None
                if before is None:
                    return callback(*args)
                try:
                    return callback(*args)
                finally:
                    if _stamp(staged.lstat(), directory=True) != before:
                        owned.clear()
                        raise ValueError('The extracted frame directory changed during delivery.')

            report('Rendering')
            with DECODE_LOCK:
                on_log = (lambda text: notify(log, text)) if log else None
                progress = lambda *args: notify(report, 'Rendering', *args) if status else report('Rendering', *args)
                if runner.run(command, on_progress=progress, on_log=on_log):
                    raise ValueError('Video conversion failed. Check the worker log.')
            if frames:
                # A failed worker may have encountered a destination created by someone else.
                owned.add(observe()[:2])
            check_source()
            if frames:
                progress = (lambda *args: notify(report, *args)) if status else report
                verified = _verify_files(review, staged, runner, progress)
                check_source()
            return 0

        def verify(staged):
            nonlocal unchecked
            report('Verifying')
            if review.mode == 'rewrap':
                output = inspect_video(staged, runner=runner)
                expected = json.loads(review.metadata)['streams']
                if output['container'] != target.suffix[1:] or len(output['streams']) != len(expected):
                    raise ValueError('Rewrapped video has the wrong container or stream count.')
                if output.get('comment_sha256'):
                    raise ValueError('Rewrapped video retained a container comment.')
                for src, dst in zip(expected, output['streams']):
                    _verify_rewrap_stream(src, dst)
            else:
                count = sum(1 for _ in _timing(review, staged, cancelled))
                # RGB/YUV conversion can change the matrix. Use the negotiated
                # encoder input, never a guess based on the source's primaries.
                matrix = getattr(runner, 'output_color_space', None)
                tags = {}
                if matrix in _MATRICES:
                    tags['color_space'] = matrix
                else:
                    unchecked = ('Output colour matrix',)
                output = verify_video(staged, review.settings, *review.size, count, runner=runner,
                                      expected_tags=tags, expected_comment='')
                _verify_transcode_aspect(review.video, output)
            check_source()

        with (nullcontext(True) if validate_only else _export_lock()) as acquired:
            if not acquired:
                raise ValueError('Another export is running or the delivery lock is unavailable.')
            check_source()
            check_output_storage(location.directory)
            if demand := review.raw_demand():
                check_uncompressed_space(location.directory, [demand], log)
            if review.mode == 'frames' and review.format == 'dpx' and (estimate := review.estimated_frames()):
                check_dpx_space(location.directory, dpx_bytes(*review.size, estimate), estimate, log)
            if location.directory_id is None:
                location = replace(location, directory_id=_directory_id(location.directory))
            warnings = []
            code = _run_destination(location, 0, runner, execute, validate_only=validate_only,
                                    sources=(review.source,), warnings=warnings,
                                    verify=None if frames else verify,
                                    cleanup_safe=lambda fd: only_created_folders(fd, owned),
                                    validate_staged=validate_frames if frames else None)
            if code:
                raise ValueError('Video conversion did not finish.')
        if validate_only:
            return RenderResult(planned=paths, message='Video conversion preflight passed.',
                                unchecked=('Decode beyond the initial frame', 'Final output size and future free space'))
        message = 'Video conversion finished.'
        if unchecked:
            message += ' The worker reported no recognized colour matrix to verify.'
        try:
            _sync_directory(location.directory)
        except OSError:
            message += ' Folder sync failed and durability is unconfirmed.'
        return RenderResult(paths, planned=paths, message=message + ''.join(warnings), unchecked=unchecked)
    except Exception as error:
        return RenderResult(failed=paths[0] if paths else None, planned=paths, success=False, cancelled=cancelled(),
                            message='Video conversion cancelled.' if cancelled() else f'Video conversion failed. {error}')


def add_arguments(commands):
    command = commands.add_parser('convert-video', help='Extract frames, transcode or rewrap one local movie.')
    command.add_argument('path', type=Path)
    command.add_argument('--output', type=Path, required=True, help='New folder for frames or a new movie file.')
    command.add_argument('--mode', choices=_MODES, default='frames')
    command.add_argument('--format', choices=tuple(PHOTO_FORMATS), default='png')
    command.add_argument('--codec', dest='codec_id', choices=tuple(k for k, v in CODECS.items() if not v.hardware),
                         default='ffv1_mkv')
    command.add_argument('--output-fps', default='24', help='Transcode rate. Accepts exact broadcast fractions.')
    command.add_argument('--scale', choices=_SCALES, default='original')
    command.add_argument('--indexes', default='', help='Comma-separated zero-based frame numbers.')
    command.add_argument('--start', default='0', help='Seconds from the first presentation, inclusive.')
    command.add_argument('--end', default='', help='Exclusive end in seconds.')
    command.add_argument('--interval', default='', help='Pack the first frame in each nonempty interval, in seconds.')
    command.add_argument('--omit-other-streams', action='store_true', help='Allow a video-only result without audio or subtitles.')
    command.add_argument('--validate-only', action='store_true')
    command.add_argument('--json', action='store_true', default=argparse.SUPPRESS)


def dispatch(args, emit):
    runner = FFmpegRunner()
    previous = signal.signal(signal.SIGINT, lambda *_: runner.cancel())
    try:
        indexes = [int(value) for value in args.indexes.split(',')] if args.indexes else []
        review = review_conversion(args.path, args.output, mode=args.mode, start=args.start, end=args.end,
                                   interval=args.interval, indexes=indexes, output_fps=args.output_fps,
                                   format=args.format, codec_id=args.codec_id, omit_other_streams=args.omit_other_streams,
                                   scale=args.scale, runner=runner)
        result = convert_video(review, runner, validate_only=args.validate_only,
                               log=lambda message: print(message, file=sys.stderr))
    finally:
        signal.signal(signal.SIGINT, previous)
    emit(dict(success=result.success, completed=list(map(str, result.completed)), planned=list(map(str, result.planned)),
              failed=str(result.failed) if result.failed else None, cancelled=result.cancelled, message=result.message,
              unchecked=result.unchecked, conversion=review.summary()), args.json, validation=args.validate_only)
    return 130 if result.cancelled else (0 if result.success else 1)
