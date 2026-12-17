"""Transform geometry in the native renderer: argument planning and guarded pixel checks.

Planning tests use a fake worker. Media tests run only in the primary guarded native queue
(PTM_TEST_RENDERER); the CUDA comparison also needs PTM_TEST_GPU=cuda.
"""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess

import pytest

transform = pytest.importorskip('timelapse_maker.transform')

from timelapse_maker.engine import RenderSettings, Sequence, find_sequences
from timelapse_maker.native import native_command, straighten_arguments
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import Project
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.straighten import inverse_matrix
from test_frame_preview import Runner, png
from test_native import native_binary, pixels  # noqa: F401  (fixture)

guarded = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires primary guarded native queue')
cuda = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER') or os.environ.get('PTM_TEST_GPU') != 'cuda',
                          reason='requires the primary guarded native queue and PTM_TEST_GPU=cuda')
W, H = 96, 64
MARKER = (30, 18, 42, 30)  # x0, y0, x1, y1: centre (36, 24), offset (-12, -8) from the canvas centre
GRAY = 20000


def settings(**changes):
    return replace(RenderSettings(codec_id='ffv1_mkv', input_fps=24, output_fps=24, transform_enabled=True), **changes)


def override(piece, x=0., y=0., zoom=1., rotation=0., flip_h=False, flip_v=False, fill=False):
    return (piece, x, y, zoom, zoom, rotation, flip_h, flip_v, fill)


def value(command, flag):
    return command[command.index(flag) + 1]


def floats(text):
    return tuple(map(float, text.split(',')))


# ---- planning (fake worker, no media) ----

@pytest.fixture
def fake(tmp_path, monkeypatch):
    worker = tmp_path / 'worker'; worker.touch(); worker.chmod(0o700)
    monkeypatch.setenv('TIMELAPSE_RENDERER', str(worker))
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cpu')
    frames = []
    for index in range(12):
        frame = tmp_path / f'A{index:03d}.png'; frame.write_bytes(png()); frames.append(frame)  # 8x6
    return Sequence(tmp_path, 'A', '.png', 0, 3, tuple(frames))


def plan(sequence, edited):
    return native_command(sequence, edited, sequence.frames[0].parent / 'out.mkv', [])


def test_neutral_transform_keeps_the_plain_path(fake):
    assert straighten_arguments(settings(), fake.frames[0]) == []
    assert '--geometry-inverse' not in plan(fake, settings())
    assert '--geometry-inverse' not in plan(fake, settings(transform_enabled=False, transform_position=(.5, 0.)))


def test_position_emits_translation_inverse_and_black_border(fake):
    command = plan(fake, settings(transform_position=(.5, 0.)))
    assert floats(value(command, '--geometry-inverse')) == pytest.approx((1, 0, -4, 0, 1, 0, 0, 0, 1))
    assert value(command, '--geometry-border') == 'black'
    assert '--geometry-pieces' not in command


@pytest.mark.parametrize('changes,border', [
    (dict(transform_zoom=(2., 2.)), 'clamp'),                      # canvas fully covered
    (dict(transform_rotation=10.), 'black'),                        # rotation opens the corners
    (dict(transform_rotation=10., transform_fill=True), 'clamp'),   # Zoom to fill covers them
    (dict(transform_zoom=(2., 2.), transform_position=(.4, 0.)), 'clamp'),  # still covers the canvas
    (dict(transform_zoom=(2., 2.), transform_position=(.75, 0.)), 'black'),
    (dict(transform_flip_horizontal=True), 'clamp'),
])
def test_border_is_black_only_when_the_canvas_is_uncovered(fake, changes, border):
    edited = settings(**changes)
    command = plan(fake, edited)
    assert value(command, '--geometry-border') == border
    expected = inverse_matrix(transform.geometry_matrix(edited, (8, 6), piece=0))
    assert floats(value(command, '--geometry-inverse')) == pytest.approx(expected)


def test_piece_overrides_emit_a_tick_schedule(fake):
    edited = settings(trim_cuts=((3, 5),), trim_splits=(8,), transform_pieces=(override(2, x=.5),))
    command = plan(fake, edited)
    entries = [entry.split(':') for entry in value(command, '--geometry-pieces').split(';')]
    # Pieces (0,3), (5,8), (8,12): piece 2 starts at kept position 6, which is output tick 6.
    ticks = dict(transform.piece_ticks(edited, 12))
    assert [int(tick) for tick, _ in entries] == [0, 6] and ticks == {0: 0, 3: 1, 6: 2}
    assert floats(entries[0][1]) == pytest.approx((1, 0, 0, 0, 1, 0, 0, 0, 1))
    assert floats(entries[1][1]) == pytest.approx((1, 0, -4, 0, 1, 0, 0, 0, 1))
    assert floats(value(command, '--geometry-inverse')) == floats(entries[0][1])
    assert value(command, '--geometry-border') == 'black'


def test_preview_passes_only_the_matrix_of_its_piece(fake):
    edited = settings(trim_splits=(6,), transform_pieces=(override(1, x=.5),))
    for output_frame, shift in ((0, 0.), (5, 0.), (6, -4.), (11, -4.)):
        runner = Runner()
        frame_preview(Project(settings=edited), fake, fake.frames[0].parent / f'p{output_frame}', runner,
                      output_frame=output_frame)
        command = runner.commands[0]
        assert '--geometry-pieces' not in command
        if shift:
            assert floats(value(command, '--geometry-inverse')) == pytest.approx((1, 0, shift, 0, 1, 0, 0, 0, 1))
        else:
            assert '--geometry-inverse' not in command  # piece 0 is neutral


def test_transform_requires_native_cpu_or_cuda(fake, monkeypatch):
    edited = settings(transform_rotation=5.)
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'hip')
    with pytest.raises(ValueError, match='CPU or CUDA'):
        plan(fake, edited)
    monkeypatch.setenv('TIMELAPSE_RENDERER', 'ffmpeg')
    with pytest.raises(ValueError, match='native renderer'):
        native_command(fake, edited, fake.frames[0].parent / 'out.mkv', ['ffmpeg'])


# ---- guarded native pixels ----

@pytest.fixture
def marker_sequence(tmp_path, native_binary):
    np = pytest.importorskip('numpy')
    image = np.full((H, W, 3), GRAY, dtype='<u2')
    x0, y0, x1, y1 = MARKER
    image[y0:y1, x0:x1] = (65535, 0, 0)
    folder = tmp_path / 'source'; folder.mkdir()
    for index in range(12):
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb48le',
                        '-video_size', f'{W}x{H}', '-i', 'pipe:0', '-frames:v', '1', '-c:v', 'tiff',
                        str(folder / f'A{index + 1:04d}.tif')], input=image.tobytes(), capture_output=True, check=True)
    return find_sequences(folder)[0]


def export(sequence, edited, path, overrides=()):
    command = native_command(sequence, edited, path, [])
    for flag, text in overrides:
        command[command.index(flag) + 1] = text
    logs = []
    code = FFmpegRunner().run(command, on_log=logs.append)
    return code, '\n'.join(logs)


def centre(frame):
    np = pytest.importorskip('numpy')
    ys, xs = np.nonzero((frame[..., 0] > 40000) & (frame[..., 1] < 20000))
    assert len(xs), 'marker missing'
    return xs.mean() + .5, ys.mean() + .5


@guarded
@pytest.mark.parametrize('changes,expected', [
    (dict(transform_position=(.25, .25)), (60., 40.)),
    (dict(transform_zoom=(2., 2.)), (24., 16.)),
    (dict(transform_rotation=90.), (56., 20.)),       # (dx, dy) -> (-dy, dx) in y-down pixels
    (dict(transform_flip_horizontal=True), (60., 24.)),
    (dict(transform_flip_vertical=True), (36., 40.)),
])
def test_marker_lands_where_the_transform_moves_it(marker_sequence, tmp_path, changes, expected):
    code, logs = export(marker_sequence, settings(**changes), tmp_path / 'out.mkv')
    assert code == 0, logs
    frames = pixels(tmp_path / 'out.mkv', W, H)
    assert len(frames) == 12
    assert centre(frames[0]) == pytest.approx(expected, abs=1.)


@guarded
def test_uncovered_area_is_black(marker_sequence, tmp_path):
    np = pytest.importorskip('numpy')
    code, logs = export(marker_sequence, settings(transform_position=(.25, 0.)), tmp_path / 'out.mkv')
    assert code == 0, logs
    frame = pixels(tmp_path / 'out.mkv', W, H)[0]
    assert np.all(frame[:, :24] == 0) and np.all(frame[:, 24:, 0] != 0)
    code, logs = export(marker_sequence, settings(transform_rotation=30.), tmp_path / 'rotated.mkv')
    assert code == 0, logs
    rotated = pixels(tmp_path / 'rotated.mkv', W, H)[0]
    assert np.all(rotated[0, 0] == 0) and np.all(rotated[H - 1, W - 1] == 0)
    assert np.abs(rotated[H // 2, W // 2].astype(int) - GRAY).max() <= 2


@guarded
@pytest.mark.parametrize('cut', [False, True])
def test_piece_override_switches_at_its_output_tick(marker_sequence, tmp_path, cut):
    if cut:  # pieces (0,3), (5,8), (8,12); piece 2 first appears at output tick 6
        edited = settings(trim_cuts=((3, 5),), trim_splits=(8,), transform_pieces=(override(2, x=.25),))
        count = 10
    else:
        edited = settings(trim_splits=(6,), transform_pieces=(override(1, x=.25),))
        count = 12
    code, logs = export(marker_sequence, edited, tmp_path / 'out.mkv')
    assert code == 0, logs
    frames = pixels(tmp_path / 'out.mkv', W, H)
    assert len(frames) == count
    assert [round(centre(frame)[0]) for frame in frames] == [36] * 6 + [60] * (count - 6)


@guarded
def test_piece_override_switches_with_pan_zoom(marker_sequence, tmp_path):
    edited = settings(trim_splits=(6,), transform_pieces=(override(1, x=.25),), pan_zoom_enabled=True,
                      pan_zoom_start=(0, 0, W, H), pan_zoom_end=(0, 0, W, H), pan_zoom_motion='linear')
    code, logs = export(marker_sequence, edited, tmp_path / 'out.mkv')
    assert code == 0, logs
    frames = pixels(tmp_path / 'out.mkv', W, H)
    assert [round(centre(frame)[0]) for frame in frames] == [36] * 6 + [60] * 6


@guarded
def test_preview_renders_the_piece_under_the_frame(marker_sequence, tmp_path):
    edited = settings(trim_splits=(6,), transform_pieces=(override(1, x=.25),))
    for output_frame, expected in ((2, 36.), (8, 60.)):
        metadata, data = frame_preview(Project(settings=edited), marker_sequence, tmp_path / f'cache{output_frame}',
                                       FFmpegRunner(), output_frame=output_frame)
        path = tmp_path / f'preview{output_frame}.png'; path.write_bytes(data)
        assert (metadata['width'], metadata['height']) == (W, H)
        assert centre(pixels(path, W, H)[0])[0] == pytest.approx(expected, abs=1.)


@guarded
@pytest.mark.parametrize('pieces', ['0:1,0,0,0,1,0,0,0,1;0:1,0,0,0,1,0,0,0,1',   # ticks must ascend
                                    '3:1,0,0,0,1,0,0,0,1',                        # and start at 0
                                    '0:1,0,0,0,1,0,0,0,1;6:0,0,0,0,0,0,0,0,1'])   # singular matrix
def test_invalid_piece_schedule_fails_before_output(marker_sequence, tmp_path, pieces):
    destination = tmp_path / 'out.mkv'; destination.write_bytes(b'previous export')
    edited = settings(trim_splits=(6,), transform_pieces=(override(1, x=.25),))
    code, logs = export(marker_sequence, edited, destination, (('--geometry-pieces', pieces),))
    assert code != 0, logs
    assert destination.read_bytes() == b'previous export' and not list(tmp_path.glob('.ptm-job-*'))


@guarded
def test_capabilities_advertise_geometry_pieces():
    capabilities = json.loads(subprocess.check_output([os.environ['PTM_TEST_RENDERER'], '--capabilities'], timeout=5))
    assert capabilities['geometry_pieces'] is True


@cuda
def test_cuda_switches_pieces_like_cpu(marker_sequence, tmp_path, monkeypatch):
    np = pytest.importorskip('numpy')
    edited = settings(trim_cuts=((3, 5),), trim_splits=(8,), transform_rotation=7.,
                      transform_pieces=(override(2, x=.1, zoom=1.3, rotation=-20., flip_h=True),))
    decoded = {}
    for backend in ('cpu', 'cuda'):
        monkeypatch.setenv('TIMELAPSE_BACKEND', backend)
        code, logs = export(marker_sequence, edited, tmp_path / f'{backend}.mkv')
        assert code == 0 and f'spatial_backend={backend}' in logs, logs
        decoded[backend] = pixels(tmp_path / f'{backend}.mkv', W, H).astype('int32')
    cpu, gpu = decoded['cpu'], decoded['cuda']
    assert cpu.shape == gpu.shape == (10, H, W, 3)
    assert not np.array_equal(cpu[5], cpu[6])  # the piece switch happened
    assert int(np.abs(cpu - gpu).max()) <= 1
