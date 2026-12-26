"""Opt-in guarded camera check. See docs/plan/PHOTO_QUALIFICATION.md for limits and invocation."""
import base64
from dataclasses import replace
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.engine.camera_guard import camera_sequence
from benchmarks.engine.live_workflow import GLib, pump, settle, shoot, wait_preview
from timelapse_maker import proof, rendering, subject_tracking
from timelapse_maker.app import Gdk
from timelapse_maker.engine import RenderSettings, TimingMap, find_sequences
from timelapse_maker.gui_control import GuiControl
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import Project
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.stabilize import StabilizeSession
from timelapse_maker.straighten import _project
from timelapse_maker.viewer import viewport


COUNT, FPS = 8, 24
SOURCE = 4592, 2584
CROP = 248, 140, 4096, 2304
NODES = ((4, 0.), (5, .5))
INDICES = 0, 1, 4, 5, 6, 7, 7, 7


def _inventory(files):
    rows = []
    for path in files:
        info = path.stat()
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').digest()
        rows.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, digest))
    return rows


def _grid(width, height):
    for y in range(16, height - 16, 9):
        for x in range(16, width - 16, 9):
            yield x, y


def _sample(texture, width, height):
    assert (texture.get_width(), texture.get_height()) == (width, height)
    downloader = Gdk.TextureDownloader.new(texture)
    downloader.set_format(Gdk.MemoryFormat.R8G8B8)
    data, stride = downloader.download_bytes()
    rgb = data.get_data()
    return bytes(rgb[y * stride + 3 * x + channel] for x, y in _grid(width, height) for channel in range(3))


def _paused(w, patch, report):
    """Observe the PNG before GTK decodes it. Only the real proof worker supplies pixels."""
    w._select_edit_tool('crop')
    w.view_modes['split'].set_active(True)
    w.guide_thirds.set_active(False)
    w.guide_safe.set_active(False)
    w._set_crop(CROP)
    w._commit_project_from_ui()
    w._set_timing_settings(replace(w._settings(), input_fps=FPS, output_fps=FPS, codec_id='ffv1_mkv',
        scale='original', lens_profile=None, trim_cuts=((2, 4),), hold_seconds=2 / FPS,
        ramp_enabled=True, ramp_window=5, ramp_nodes=NODES))
    wait_preview(w)
    project, sequence = w._project_from_ui(), w._preview_sequence()
    settings = project.settings_for(w.active_ref)
    assert settings.crop_enabled and (settings.crop_x, settings.crop_y, settings.crop_width, settings.crop_height) == CROP
    assert settings.ramp_enabled and settings.ramp_nodes == NODES
    clock = TimingMap(settings, COUNT)
    assert (clock.moving_frames, clock.output_frames, clock.hold_frames) == (6, 8, 2)
    control, received, checks = GuiControl(w), {}, []

    def observe(*args, output_frame, region, **kwargs):
        metadata, png = frame_preview(*args, output_frame=output_frame, region=region, **kwargs)
        if region:
            received[output_frame, region] = (metadata, png)
        return metadata, png

    patch.setattr(proof, 'frame_preview', observe)
    w.proof.set_final(True)
    w.proof.select('1:1')
    area = w.output_area
    for tick, source in enumerate(INDICES):
        assert w.timeline_editor.seek(tick)
        position = w.timeline_editor.timeline.locate(tick)
        assert position.local_frame == tick and position.hold == (tick >= 6)
        assert position.source_index == clock.source_index(tick) == source
        assert pump(lambda: w.proof.status.startswith('Ready') and w.proof.runner is None and w.proof.images
                    and w.proof.key and w.proof.key[3] == tick and not w._still_runner and not w._still_pending, 30)
        settle()
        assert not w._playing and w._preview_index == tick
        current = w._shown_path == w._preview_path == sequence.frames[source]
        assert current, f'Stale source at tick {tick}'
        assert w.proof.key[0] is area and w.proof.key[3:6] == (tick, settings, 'Final result')
        (region, texture), = w.proof.images
        width, height = area.get_width(), area.get_height()
        assert viewport(w, area).scale == 1 and 64 <= width <= 1152 and 64 <= height <= 1152
        x, y, scale = w._viewer_geometry(area, width, height, *CROP[2:])
        assert scale == 1 and region == (-x, -y, width, height)
        if checks:
            assert tuple(report['region']) == region
        report['region'] = region
        metadata, png = received.pop((tick, region))
        assert (metadata['source_index'], metadata['output_frame'], metadata['output_frames']) == (source, tick, 8)
        assert (metadata['source_width'], metadata['source_height']) == SOURCE
        assert (metadata['output_width'], metadata['output_height']) == CROP[2:]
        assert (metadata['width'], metadata['height'], metadata['bit_depth']) == (width, height, 16)
        assert metadata['sampling'] == 'output-pixels' and tuple(metadata['region']) == region
        shot = control._capture('output')
        painted = Gdk.Texture.new_from_bytes(GLib.Bytes.new(base64.b64decode(shot['png_base64'], validate=True)))
        checks.append((png, _sample(texture, width, height), _sample(painted, width, height)))
        report['paused_frames'] += 1
    return project, sequence, settings, checks


def _ffmpeg(*args, data=None):
    result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-xerror', '-threads', '1',
                             '-filter_threads', '1', *args], input=data, capture_output=True, timeout=90)
    assert result.returncode == 0, 'Independent CPU decode or tracking crop failed'
    return result.stdout


def _png_rgb(png):
    return _ffmpeg('-i', 'pipe:0', '-frames:v', '1', '-pix_fmt', 'rgb48le', '-threads', '1',
                   '-f', 'rawvideo', 'pipe:1', data=png)


def _reference(movie, region, report):
    result = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
        'stream=codec_name,pix_fmt,width,height,avg_frame_rate,time_base:packet=pts',
        '-of', 'json', str(movie)], capture_output=True, timeout=20)
    assert result.returncode == 0, 'Cannot inspect CPU export'
    info = json.loads(result.stdout)
    video, = info['streams']
    assert video['codec_name'] == 'ffv1' and video['pix_fmt'] == 'gbrp16le'
    assert (video['width'], video['height']) == CROP[2:] and Fraction(video['avg_frame_rate']) == FPS
    base = Fraction(video['time_base'])
    pts = [int(packet['pts']) for packet in info['packets']]
    report.update(time_base=(base.numerator, base.denominator), pts=pts)
    assert len(pts) == len(INDICES) and pts[0] == 0 and all(a < b for a, b in zip(pts, pts[1:]))
    assert all(abs(tick * base - Fraction(i, FPS)) <= base / 2 for i, tick in enumerate(pts))

    # One full-size CPU decode. Hash all full frames, returning just the visible rectangle to Python.
    x, y, width, height = region
    hashes = movie.with_suffix('.framehash')
    output = ('-map', '0:v:0', '-frames:v', '9', '-fps_mode', 'passthrough',
              '-threads', '1', '-pix_fmt', 'rgb48le')
    rgb = _ffmpeg('-i', str(movie), *output, '-f', 'framehash', '-hash', 'sha256', str(hashes),
                  *output, '-vf', f'crop={width}:{height}:{x}:{y}:exact=1', '-f', 'rawvideo', 'pipe:1')
    frames = []
    for line in hashes.read_text().splitlines():
        if line.startswith('#'):
            continue
        size, digest = line.split(',')[-2:]
        assert int(size) == CROP[2] * CROP[3] * 6 and len(digest.strip()) == 64
        frames.append(digest.strip())
    assert len(frames) == len(pts) and frames[1] != frames[2] and len(set(frames[5:])) == 1
    assert len(rgb) == width * height * 6 * len(pts)
    report['held_matches'] = 2
    return memoryview(rgb)


def _compare(reference, checks, neutral, report):
    width, height = report['region'][2:]
    size = width * height * 6
    for tick, (png, texture, painted) in enumerate(checks):
        frame = reference[tick * size:(tick + 1) * size]
        pixels = _png_rgb(png)
        assert len(pixels) == size
        identical = pixels == frame
        error = 0 if identical else max(abs(a - b) for a, b in zip(frame.cast('H'), memoryview(pixels).cast('H')))
        expected = bytes((value + 128) // 257 for x, y in _grid(width, height)
                         for value in struct.unpack_from('<HHH', frame, (y * width + x) * 6))
        assert len(expected) == len(texture) == len(painted) > 0
        texture_error = max(abs(a - b) for a, b in zip(expected, texture))
        paint_error = max(abs(a - b) for a, b in zip(expected, painted))
        report['samples'].append((tick, INDICES[tick], size // 2, error, len(expected), texture_error, paint_error))
        assert error == 0 and texture_error <= 1 and paint_error <= 1, f'Proof differs at output frame {tick}'
        if tick == 3:
            assert len(neutral) == size
            gain = sum(frame.cast('H')) - sum(memoryview(neutral).cast('H'))
            report['manual_step_rgb16_sum_delta'] = gain
            assert gain > 0, 'Removing the manual exposure step did not reduce brightness'


def _shift(root, png, region, report):
    """Overlapping crops give an exact translation, without interpolation or invented border pixels."""
    folder = root / 'shift'
    folder.mkdir()
    width, height = (extent // 2 * 2 - 16 for extent in region[2:])
    for i, (x, y) in enumerate(((8, 8), (4, 11))):
        _ffmpeg('-i', 'pipe:0', '-frames:v', '1', '-vf', f'crop={width}:{height}:{x}:{y}:exact=1',
                '-threads', '1', '-pix_fmt', 'rgb48be', str(folder / f'Detail{i:03}.png'), data=png)
    sequence, = find_sequences(folder)
    session = StabilizeSession()
    try:
        settings = RenderSettings(stabilize_model='similarity', stabilize_enabled=True, stabilize_fill=False)
        session.prepare(sequence, settings, root / 'track', FFmpegRunner())
        matrix = session.offset(1)
        errors = [math.dist(_project(matrix, (x, y)), (x + 4, y - 3))
                  for x, y in subject_tracking._corners((width, height))]
        report.update(shift=(4, -3), corner_error_px=errors, unreliable=session.summary['unreliable_frames'])
        assert report['unreliable'] == 0 and max(errors) <= 1
    finally:
        session.close()


def test_real_detail(tmp_path, monkeypatch):
    originals = camera_sequence(tmp_path, desktop=True, cpu_preview=True).frames[:COUNT]
    before = _inventory(originals)
    report = dict(photos=COUNT, input=SOURCE, crop=CROP, fps=FPS, paused_frames=0, samples=[])
    try:
        with TemporaryDirectory(dir=tmp_path) as directory:
            root = Path(directory)
            monkeypatch.setenv('TIMELAPSE_HW_DECODE', '0')
            monkeypatch.setenv('XDG_STATE_HOME', str(root / 'state'))
            with shoot(root, monkeypatch, COUNT, 'exclusive') as (window, _, _):
                project, sequence, settings, checks = _paused(window, monkeypatch, report)
            result = rendering.render_project(project, [sequence], root / 'output', FFmpegRunner(), root / 'render')
            assert result.success, 'CPU reference export failed'
            movie, = result.completed
            region = report['region']
            reference = _reference(movie, region, report)
            neutral = Project(settings=replace(settings, ramp_nodes=()))
            _, png = frame_preview(neutral, sequence, root / 'neutral', FFmpegRunner(), output_frame=3, region=region)
            _compare(reference, checks, _png_rgb(png), report)
            _shift(root, checks[0][0], region, report)
    finally:
        report['originals_unchanged'] = int(before == _inventory(originals))
        (tmp_path / 'detail.json').write_text(json.dumps(report, indent=2))
        assert report['originals_unchanged']
