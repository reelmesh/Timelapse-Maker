"""Pan & Zoom keeps RGB16 precision and uses the shared output-frame clock."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import shutil
import threading

import pytest

from timelapse_maker.combined import combined_path, render_combined
from timelapse_maker.engine import RenderSettings, Sequence, TimingMap
from timelapse_maker.native import native_command
from timelapse_maker.pan_zoom import pan_zoom_rect
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import Crop, PanZoom, Project, SequenceRef
from timelapse_maker.runner import FFmpegRunner
from test_frame_preview import Runner, png
from test_native import native_binary, pixels, rgb16_sequence

guarded = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires primary guarded native queue')


def settings(**changes):
    return replace(RenderSettings(codec_id='ffv1_mkv', pan_zoom_enabled=True,
        pan_zoom_start=(0, 0, 96, 64), pan_zoom_end=(12, 8, 48, 32)), **changes)


def test_native_planner_splits_motion_after_timing_and_keeps_bypass(tmp_path, monkeypatch):
    binary = tmp_path / 'worker'; binary.touch(); binary.chmod(0o700)
    monkeypatch.setenv('TIMELAPSE_RENDERER', str(binary))
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'auto')
    sequence = Sequence(tmp_path, 'A', '.tif', 0, 3, tuple(tmp_path / f'A{i:03}.tif' for i in range(4)))
    edited = settings(retime_enabled=True, retime_speed=.5, hold_seconds=2 / 24,
                      scale='custom', custom_width=48, custom_height=32)
    command = native_command(sequence, edited, tmp_path / 'out.mkv', [])
    value = lambda flag: command[command.index(flag) + 1]
    assert value('--backend') == 'cpu'
    assert 'setpts=' in value('--filter') and value('--filter').endswith('format=gbrp16le')
    assert 'crop=' not in value('--filter') and 'scale=' not in value('--filter')
    assert value('--gpu-filter') == 'scale=48:32:flags=lanczos,format=gbrp16le'
    assert value('--pan-moving') == str(TimingMap(edited, 4).moving_frames)
    assert value('--pan-start') == '0,0,96,64' and value('--pan-end') == '12,8,48,32'
    bypass = native_command(sequence, replace(edited, pan_zoom_enabled=False), tmp_path / 'off.mkv', [])
    assert not any(flag.startswith('--pan-') for flag in bypass)
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cuda')
    with pytest.raises(ValueError, match='CPU'):
        native_command(sequence, edited, tmp_path / 'out.mkv', [])
    monkeypatch.setenv('TIMELAPSE_RENDERER', 'ffmpeg')
    with pytest.raises(ValueError, match='native renderer'):
        native_command(sequence, edited, tmp_path / 'out.mkv', ['ffmpeg'])


def test_preview_plan_uses_output_tick_and_source_bypasses_motion(tmp_path, monkeypatch):
    binary = tmp_path / 'worker'; binary.touch(); binary.chmod(0o700)
    monkeypatch.setenv('TIMELAPSE_RENDERER', str(binary))
    frames = tuple(tmp_path / f'A{i:03}.png' for i in range(4))
    for path in frames: path.write_bytes(png())
    sequence = Sequence(tmp_path, 'A', '.png', 0, 3, frames)
    edited = settings(pan_zoom_start=(0, 0, 8, 6), pan_zoom_end=(2, 2, 4, 3), hold_seconds=2 / 24)
    project = Project(settings=edited)
    clock = TimingMap(edited, 4)
    for view in ('source', 'output'):
        runner = Runner()
        frame_preview(project, sequence, tmp_path / view, runner, view=view, output_frame=clock.output_frames - 1)
        command, = runner.commands
        assert ('--pan-frame' in command) == (view == 'output')
        if view == 'output':
            assert command[command.index('--pan-frame') + 1] == str(clock.output_frames - 1)
            assert command[command.index('--pan-moving') + 1] == str(clock.moving_frames)
            assert command[command.index('--filter') + 1] == 'format=gbrp16le'


def export(sequence, edited, path, **kwargs):
    logs = []
    code = FFmpegRunner().run(native_command(sequence, edited, path, [], **kwargs), on_log=logs.append)
    assert code == 0, logs
    return path


@guarded
@pytest.mark.parametrize('cropped', [False, True])
def test_neutral_motion_preserves_every_source_bit_and_crop(rgb16_sequence, tmp_path, cropped):
    np = pytest.importorskip('numpy')
    sequence, original = rgb16_sequence
    if not cropped:
        capabilities = json.loads(subprocess.check_output([os.environ['TIMELAPSE_RENDERER'], '--capabilities'], timeout=5))
        assert capabilities['pan_zoom'] is True
        assert capabilities['pan_zoom_backend'] == 'cpu-rgb16-lanczos'
    box = (3, 2, 72, 48) if cropped else (0, 0, 96, 64)
    edited = settings(pan_zoom_start=box, pan_zoom_end=box,
        crop_enabled=cropped, crop_x=box[0], crop_y=box[1], crop_width=box[2], crop_height=box[3])
    output = export(sequence, edited, tmp_path / 'identity.mkv')
    actual = pixels(output, box[2], box[3])
    assert np.array_equal(actual, original[:, box[1]:box[1] + box[3], box[0]:box[0] + box[2]])
    assert np.any(actual % 257), 'fixture must retain meaningful low bits'


def reference_frame(original, box, width, height):
    """Independent FFmpeg RGB16 crop/scale, using the literal array as its source."""
    np = pytest.importorskip('numpy')
    x, y, cw, ch = box
    command = ['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb48le',
        '-video_size', f'{original.shape[1]}x{original.shape[0]}', '-i', 'pipe:0', '-frames:v', '1',
        '-vf', f'format=gbrp16le,crop={cw}:{ch}:{x}:{y}:exact=1,scale={width}:{height}:flags=lanczos,format=rgb48le',
        '-f', 'rawvideo', 'pipe:1']
    result = subprocess.run(command, input=original.tobytes(), capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    return np.frombuffer(result.stdout, dtype='<u2').reshape(height, width, 3)


@guarded
@pytest.mark.parametrize('motion', ['linear', 'ease_in_out'])
def test_motion_retime_hold_preview_and_independent_rgb16_reference(rgb16_sequence, tmp_path, motion):
    np = pytest.importorskip('numpy')
    sequence, original = rgb16_sequence
    edited = settings(input_fps=12, output_fps=24, retime_enabled=True, retime_speed=1.5,
        pan_zoom_motion=motion, hold_seconds=2 / 24, scale='custom', custom_width=48, custom_height=32)
    clock = TimingMap(edited, sequence.frame_count)
    output = export(sequence, edited, tmp_path / 'motion.mkv')
    actual = pixels(output, 48, 32)
    assert len(actual) == clock.output_frames
    for tick, frame in enumerate(actual):
        box = pan_zoom_rect(edited, tick, clock.moving_frames)
        expected = reference_frame(original[clock.source_index(tick)], box, 48, 32)
        assert np.array_equal(frame, expected), (motion, tick, box, int(np.abs(frame.astype('int32') - expected).max()))
    assert np.array_equal(actual[-1], actual[-2])
    assert np.array_equal(actual[-1], actual[clock.moving_frames - 1])
    project = Project(settings=edited)
    for tick in (0, clock.moving_frames // 2, clock.output_frames - 1):
        metadata, data = frame_preview(project, sequence, tmp_path / 'preview', FFmpegRunner(), output_frame=tick)
        preview = tmp_path / f'preview-{tick}.png'; preview.write_bytes(data)
        assert metadata['source_index'] == clock.source_index(tick)
        assert np.array_equal(pixels(preview, 48, 32)[0], actual[tick])


@guarded
def test_one_moving_frame_uses_end_and_invalid_bounds_preserve_output(rgb16_sequence, tmp_path):
    np = pytest.importorskip('numpy')
    sequence, original = rgb16_sequence
    edited = settings(trim_start=2, trim_end=2, hold_seconds=2 / 24)
    path = export(sequence, edited, tmp_path / 'one.mkv')
    actual = pixels(path, 96, 64)
    expected = reference_frame(original[2], edited.pan_zoom_end, 96, 64)
    assert len(actual) == 3 and all(np.array_equal(frame, expected) for frame in actual)
    before = path.read_bytes()
    command = native_command(sequence, edited, path, [])
    command[command.index('--pan-end') + 1] = '70,40,48,32'
    logs = []
    assert FFmpegRunner().run(command, on_log=logs.append) != 0
    assert 'outside' in ''.join(logs) and path.read_bytes() == before
    assert not list(tmp_path.glob('.ptm-job-*'))


@guarded
def test_combined_motion_resets_at_clip_boundary_and_matches_separate(rgb16_sequence, tmp_path):
    np = pytest.importorskip('numpy')
    first, _ = rgb16_sequence
    folder = tmp_path / 'second'; folder.mkdir()
    paths = tuple(folder / path.name for path in first.frames)
    for source, destination in zip(first.frames, paths): destination.write_bytes(source.read_bytes())
    second = replace(first, directory=folder, frames=paths)
    a, b = SequenceRef.of(first), SequenceRef.of(second)
    base = settings(hold_seconds=1 / 24)
    reverse = replace(base, pan_zoom_start=base.pan_zoom_end, pan_zoom_end=base.pan_zoom_start)
    project = Project(settings=base, selected_sequences=(a, b), combine_sequences=True,
                      pan_zooms=((b, PanZoom.of(reverse)),))
    expected = [pixels(export(seq, edited, tmp_path / f'{index}.mkv'), 96, 64)
                for index, (seq, edited) in enumerate(((first, base), (second, reverse)))]
    logs = []
    assert render_combined(project, [first, second], tmp_path / 'combined', FFmpegRunner(),
                           tmp_path / 'cache', log=logs.append) == 0, logs
    actual = pixels(combined_path(project, tmp_path / 'combined'), 96, 64)
    assert np.array_equal(actual, np.concatenate(expected))
    assert not list((tmp_path / 'cache').iterdir())


@guarded
def test_cancel_pan_zoom_keeps_previous_destination_and_cleans_temp(rgb16_sequence, tmp_path):
    sequence, _ = rgb16_sequence
    # The first progress line arrives before the long held tail; cancelling never needs to finish it.
    edited = settings(hold_seconds=60)
    destination = tmp_path / 'cancelled.mkv'; destination.write_bytes(b'previous export')
    runner = FFmpegRunner()
    progress = []
    watchdog = threading.Timer(8, runner.cancel)
    watchdog.start()
    try:
        def cancel_after_first_input(frame, total):
            progress.append(frame)
            if frame >= 1: runner.cancel()
        result = runner.run(native_command(sequence, edited, destination, []), sequence.frame_count,
                            cancel_after_first_input)
    finally:
        watchdog.cancel(); watchdog.join()
    assert progress and result != 0 and runner._cancelled.is_set()
    assert destination.read_bytes() == b'previous export'
    assert not list(tmp_path.glob('.ptm-job-*'))


@guarded
@pytest.mark.skipif(not os.environ.get('PTM_REAL_PHOTOS'), reason='requires read-only local photo dataset')
def test_copied_real_photo_motion_preview_and_end_hold(native_binary, tmp_path):
    np = pytest.importorskip('numpy')
    from timelapse_maker.engine import find_sequences
    from timelapse_maker.metadata import inspect_file
    original = next(sequence for sequence in find_sequences(Path(os.environ['PTM_REAL_PHOTOS'])) if sequence.frame_count >= 3)
    originals = original.frames[:3]
    def signature(path):
        info = path.stat()
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                hashlib.sha256(path.read_bytes()).hexdigest())
    before = {path: signature(path) for path in originals}
    folder = tmp_path / 'copies'; folder.mkdir()
    paths = tuple(folder / f'P{index:03}{path.suffix}' for index, path in enumerate(originals))
    for source, destination in zip(originals, paths): shutil.copy2(source, destination)
    sequence = Sequence(folder, 'P', paths[0].suffix, 0, 3, paths)
    metadata = inspect_file(paths[0]); width, height = metadata['width'], metadata['height']
    cw, ch = width // 2, height // 2
    # Source aspect rounding follows the same half-pixel contract as normal model edits.
    ch = int(cw * height / width + .5)
    dw, dh = 720, max(2, int(720 * height / width + .5))
    assert dh <= 1152, 'real-photo fixture must fit the bounded preview transport'
    edited = settings(input_fps=1, output_fps=2, hold_seconds=1,
        pan_zoom_start=(0, 0, width, height), pan_zoom_end=((width - cw) // 2, (height - ch) // 2, cw, ch),
        scale='custom', custom_width=dw, custom_height=dh)
    clock = TimingMap(edited, 3)
    actual = pixels(export(sequence, edited, tmp_path / 'real-motion.mkv'), dw, dh)
    assert len(actual) == clock.output_frames and np.array_equal(actual[-1], actual[clock.moving_frames - 1])
    for tick in (0, clock.moving_frames // 2, clock.output_frames - 1):
        info, payload = frame_preview(Project(settings=edited), sequence, tmp_path / 'preview', FFmpegRunner(), output_frame=tick)
        path = tmp_path / f'real-preview-{tick}.png'; path.write_bytes(payload)
        assert info['source_index'] == clock.source_index(tick)
        assert np.array_equal(pixels(path, dw, dh)[0], actual[tick])
    assert {path: signature(path) for path in originals} == before
    assert not list((tmp_path / 'preview').iterdir()) and not list(tmp_path.glob('.ptm-job-*'))
