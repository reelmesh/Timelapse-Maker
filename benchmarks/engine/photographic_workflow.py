"""Opt-in guarded P5 camera check. Measure consistency, not scene or tracking accuracy.

The only retained artifact is photographic.json. All linked photos, native records, scopes
and the short lossless reference stay in private scratch or memory.
"""
from contextlib import closing
from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import pytest

from benchmarks.engine.camera_guard import camera_sequence
from timelapse_maker import rendering, scopes, subject_tracking
from timelapse_maker.deflicker import ExposureSession, GAIN3, HEADER, SAMPLE
from timelapse_maker.engine import RenderSettings, TimingMap, find_sequences
from timelapse_maker.metadata import inspect_file
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import Project, SequenceRef
from timelapse_maker.ramp import ramp_corrections
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.stabilize import StabilizeSession
from timelapse_maker.straighten import IDENTITY, _project


SOURCE, OUTPUT = (4592, 2584), (320, 180)
COUNT, FPS = 10, 24
KEPT = (0, 1, 2, 3, 6, 7, 8, 9)
INDICES = (*KEPT, 9, 9)
SETTINGS = RenderSettings(
    codec_id='ffv1_mkv', scale='custom', custom_width=OUTPUT[0], custom_height=OUTPUT[1],
    input_fps=FPS, output_fps=FPS, trim_cuts=((4, 6),), hold_seconds=2 / FPS,
    ramp_enabled=True, ramp_window=5, deflicker_enabled=True, deflicker_window=5,
    deflicker_passes=3, deflicker_reject_motion=True, deflicker_region=(192, 256, 960, 1024),
    deflicker_regions=((1728, 768, 1024, 1024, .5), (3376, 1248, 960, 1024, 1.5)),
    color_drift_enabled=True, color_drift_reference=0, color_drift_window=5,
    stabilize_enabled=True, stabilize_model='similarity', stabilize_reference=0,
    stabilize_fill=True, stabilize_zoom_limit=1.05, stabilize_region=(96, 96, 2096, 2392),
    stabilize_regions=((2400, 96, 2096, 2392),), stabilize_exclusions=((1840, 1050, 900, 450),))


def _inventory(files):
    rows = []
    for path in files:
        info = path.stat()
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').digest()
        rows.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, digest))
    return rows


def _records(path, magic, record):
    with path.open('rb') as stream:
        assert HEADER.unpack(stream.read(HEADER.size)) == (magic, COUNT, record.size)
        rows = [record.unpack(stream.read(record.size)) for _ in range(COUNT)]
        assert not stream.read(1)
    return rows


def _exposure(sequence, root, runner, report):
    with closing(ExposureSession()) as session:
        session.prepare(sequence, SETTINGS, root, runner)
        session.verify(runner)
        analysis, stats = session.analysis, session.summary
        assert analysis.references is not None
        assert (stats['frames'], stats['cut_frames']) == (len(KEPT), COUNT - len(KEPT))
        assert 0 <= stats['passes_applied'] <= SETTINGS.deflicker_passes
        assert 0 <= stats['residual_after_ev'] <= stats['residual_before_ev']
        assert all(index in KEPT for index, _ in session.marks)
        ramp, metadata = ramp_corrections(sequence, SETTINGS, cuts=SETTINGS.trim_cuts)
        assert all(stats[key] == value for key, value in metadata.items())
        samples = _records(analysis.samples, b'PTMLUMA1', SAMPLE)
        gains = _records(session.curve, b'PTMEXPO3', GAIN3)
        for index, (red, green, blue) in enumerate(gains):
            if index not in KEPT:
                assert red == green == blue == 0
                continue
            assert max(abs(red), abs(green), abs(blue)) <= 4
            assert max(abs(red - green), abs(blue - green)) <= 1 + 1e-10
            # The capture ramp precedes the bounded brightness fit. Unusable areas contribute no fit.
            base = max(-4., min(4., ramp[index])) if ramp is not None else 0.
            assert abs(green - base) <= (1 + 1e-10 if samples[index][1] >= .25 else 1e-10)
            if not stats['colour_reference_available'] or index == SETTINGS.color_drift_reference:
                assert red == green == blue
        report['exposure'] = {key: stats[key] for key in (
            'ramp_available', 'ramp_missing_frames', 'unreliable_frames', 'colour_reference_available',
            'colour_unreliable_frames', 'motion_frames', 'clipping_frames', 'limited_frames',
            'protected_changes', 'passes_applied', 'residual_before_ev', 'residual_after_ev')}
        report['exposure'].update(regions=1 + len(SETTINGS.deflicker_regions),
            peak_channel_ev=max(abs(gain) for row in gains for gain in row),
            peak_colour_ev=max(max(abs(r - g), abs(b - g)) for r, g, b in gains))
        # A reference cut out of the edit disables matching. Recover without remeasuring.
        cut = replace(SETTINGS, color_drift_reference=4)
        session.prepare(sequence, cut, root, runner)
        assert not session.summary['colour_reference_available']
        assert session.summary['colour_unreliable_frames'] == len(KEPT)
        assert all(r == g == b for r, g, b in _records(session.curve, b'PTMEXPO3', GAIN3))
        # Manual warmth and tint remain active when matching cannot use a cut reference.
        session.prepare(sequence, replace(cut, color_drift_balance=.25, color_drift_tint=.125), root, runner)
        for index, (red, green, blue) in enumerate(_records(session.curve, b'PTMEXPO3', GAIN3)):
            if index not in KEPT:
                assert red == green == blue == 0
            elif abs(green) < 4:
                assert abs(red - min(4., green + .25)) < 1e-10 and abs(blue - green) < 1e-10
        session.prepare(sequence, SETTINGS, root, runner)
        assert session.analysis is analysis and _records(session.curve, b'PTMEXPO3', GAIN3) == gains
        report['cut_reference_disabled_and_restored'] = True


def _tracking(sequence, root, runner, report):
    settings = SETTINGS
    with closing(StabilizeSession()) as session:
        try:
            session.prepare(sequence, settings, root, runner)
        except ValueError as error:
            # Only documented low-detail rejections permit trying the simpler model.
            reason = next((message for message in ('Too few stable detail points',
                           'The reference needs more distributed detail', 'No reliable matches beyond the reference')
                           if message in str(error)), None)
            if not reason:
                raise
            report['similarity_rejected'] = True
            report['reason'] = reason
            session.close()
            settings = replace(settings, stabilize_model='translation', stabilize_reference=None,
                               stabilize_region=None, stabilize_regions=(), stabilize_exclusions=())
            session.prepare(sequence, settings, root, runner)
        session.verify(runner)
        stats = session.summary
        assert stats['frames'] == COUNT and 1 <= session.zoom <= settings.stabilize_zoom_limit
        assert 0 <= stats['correction_fraction'] <= 1
        reliable = {index: ok for index, *_, ok in stats['graph']}
        assert sum(not ok for ok in reliable.values()) == stats['unreliable_frames']
        offsets = [session.offset(index) for index in range(COUNT)]
        if settings.stabilize_model == 'similarity':
            assert tuple(reliable) == KEPT and offsets[4] == offsets[5] == IDENTITY
            for prior, index in zip(KEPT, KEPT[1:]):
                if not reliable[index]:
                    assert offsets[index] == offsets[prior]
            for index in KEPT:
                for corner in subject_tracking._corners(SOURCE):
                    point = _project(offsets[index], corner)
                    assert all(-.0001 <= p <= side + .0001 for p, side in zip(point, SOURCE))
        else:
            for index in KEPT:
                assert all(abs(d) <= side * (1 - 1 / session.zoom) / 2 + .0001
                           for d, side in zip(offsets[index], SOURCE))
        report['tracking'] = dict(model=settings.stabilize_model, zoom=session.zoom,
            uncertain_retained=sum(not reliable[index] for index in KEPT),
            correction_fraction=stats['correction_fraction'], required_zoom=stats['required_zoom'],
            max_fit_rms_px=stats.get('max_fit_rms'), crop_loss=1 - 1 / session.zoom ** 2)
    return settings


def _hashes(movie=None, png=None):
    """Compare independently decoded RGB16 frames without returning images to Python."""
    process = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-xerror', '-threads', '1',
        '-filter_threads', '1', '-i', str(movie) if movie else 'pipe:0', '-map', '0:v:0',
        '-fps_mode', 'passthrough', '-threads', '1', '-pix_fmt', 'rgb48le',
        '-f', 'framehash', '-hash', 'sha256', 'pipe:1'], input=png, capture_output=True, timeout=30)
    assert process.returncode == 0, 'Independent CPU decode failed'
    hashes = []
    for line in process.stdout.decode().splitlines():
        if not line.startswith('#'):
            size, digest = line.split(',')[-2:]
            assert int(size) == math.prod(OUTPUT) * 6 and len(digest.strip()) == 64
            hashes.append(digest.strip())
    return hashes


def _compare(sequence, settings, root, runner, report):
    timing = TimingMap(settings, COUNT)
    assert (timing.moving_frames, timing.hold_frames) == (len(KEPT), 2)
    assert tuple(timing.source_index(i) for i in range(timing.output_frames)) == INDICES
    project = Project(settings=settings, selected_sequences=(SequenceRef.of(sequence),))
    rendered = rendering.render_project(project, [sequence], root / 'output', runner, root / 'render')
    assert rendered.success, 'CPU reference export failed'
    movie, = rendered.completed
    probe = subprocess.run(['ffprobe', '-v', 'error', '-threads', '1', '-of', 'json',
        '-select_streams', 'v:0', '-show_entries', 'stream=codec_name,pix_fmt,width,height', str(movie)],
        capture_output=True, timeout=15)
    assert probe.returncode == 0, 'Cannot inspect the CPU reference'
    video, = json.loads(probe.stdout)['streams']
    assert video['codec_name'] == 'ffv1' and video['pix_fmt'] == 'gbrp16le'
    assert (video['width'], video['height']) == OUTPUT
    frames = _hashes(movie=movie)
    assert len(frames) == len(INDICES) and len(set(frames[len(KEPT) - 1:])) == 1
    report.update(output_frames=len(frames), held_matches=2, verified_ticks=[])
    for tick in (4, 3, 9, 7, 0, 4):
        # Force fresh native measurements for the final repeat after unrelated seeks.
        runner.refresh_analysis = bool(report['verified_ticks']) and tick == 4
        meta, png = frame_preview(project, sequence, root / 'preview', runner,
                                  output_frame=tick, region=(0, 0, *OUTPUT))
        assert (meta['output_frame'], meta['source_index'], meta['output_frames']) == (tick, INDICES[tick], len(frames))
        assert (meta['source_width'], meta['source_height']) == SOURCE
        assert (meta['width'], meta['height'], meta['bit_depth']) == (*OUTPUT, 16)
        matches = _hashes(png=png) == [frames[tick]]
        assert matches, f'RGB16 proof differs at tick {tick}'
        if tick == 3:
            signal = scopes.measure(png)
            assert all(sum(bins) == math.prod(OUTPUT) for bins in
                       (*signal.histogram, *signal.parade, signal.waveform))
            report['sampled_output'] = dict(tick=tick, pixels=math.prod(OUTPUT),
                                             shadows=signal.shadows, highlights=signal.highlights)
        report['verified_ticks'].append(tick)


@pytest.mark.parametrize("start", [0, 55])
def test_photographic_workflow(tmp_path, monkeypatch, start):
    originals = camera_sequence(tmp_path, cpu_preview=True).frames[start:start + COUNT]
    monkeypatch.setenv('TIMELAPSE_HW_DECODE', '0')
    before = _inventory(originals)
    report = dict(start=start, photos=COUNT, input=SOURCE, output=OUTPUT, fps=FPS, cut_photos=COUNT - len(KEPT),
                  similarity_rejected=False, ground_truth=False, completed=False)
    try:
        with TemporaryDirectory(dir=tmp_path) as directory:
            root = Path(directory)
            folder = root / 'photos'
            folder.mkdir()
            for index, original in enumerate(originals):
                header = inspect_file(original)
                assert header['format'] in ('JPEG', 'MPO') and (header['width'], header['height']) == SOURCE
                (folder / f'shot{index:04}.jpg').symlink_to(original)
            sequence, = find_sequences(folder)
            runner = FFmpegRunner()
            runner.analysis_cache = root / 'measurements'
            _exposure(sequence, root / 'exposure', runner, report)
            settings = _tracking(sequence, root / 'tracking', runner, report)
            _compare(sequence, settings, root, runner, report)
            report['completed'] = True
    finally:
        report['originals_unchanged'] = before == _inventory(originals)
        (tmp_path / 'photographic.json').write_text(json.dumps(report, indent=2, allow_nan=False))
        assert report['originals_unchanged']
