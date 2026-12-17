"""Mid-clip cuts reach export, combined export, playback, preview and deflicker."""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess

import pytest

from timelapse_maker.combined import delivery_comment, render_combined
from timelapse_maker.deflicker import GAIN, HEADER, SAMPLE, curve_key, write_corrections
from timelapse_maker.engine import RenderSettings, Sequence, TimingMap, cut_select_filter, find_sequences
from timelapse_maker.native import native_command
from timelapse_maker.playback import _kept_index, _window_indices
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import Project, SequenceRef, Timing
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary, pixels  # noqa: F401  (fixture)

CUTS = ((5, 10), (20, 25))
KEPT = [*range(0, 5), *range(10, 20), *range(25, 30)]
guarded = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires primary guarded native queue')


def fake_sequence(tmp_path, count=30):
    return Sequence(tmp_path, 'A', '.tif', 1, 4, tuple(tmp_path / f'A{i + 1:04d}.tif' for i in range(count)))


@pytest.fixture
def fake_renderer(tmp_path, monkeypatch):
    binary = tmp_path / 'renderer'
    binary.write_text(''); binary.chmod(0o700)
    monkeypatch.setenv('TIMELAPSE_RENDERER', str(binary))
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cpu')


def plan(tmp_path, settings):
    command = native_command(fake_sequence(tmp_path), settings, tmp_path / 'out.mkv', [])
    return command, command[command.index('--filter') + 1], command[command.index('--gpu-filter') + 1]


def test_filter_chain_without_cuts_has_no_select(tmp_path, fake_renderer):
    command, cpu, gpu = plan(tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert 'clip(N-' not in cpu and 'clip(N-' not in gpu
    assert command[command.index('--frames') + 1] == '30'


@pytest.mark.parametrize('extra', [{}, dict(retime_enabled=True, retime_speed=2, retime_preset='ease_in')])
def test_cut_select_precedes_retime_in_both_graphs(tmp_path, fake_renderer, extra):
    settings = RenderSettings(codec_id='ffv1_mkv', trim_start=2, trim_cuts=CUTS, **extra)
    command, cpu, gpu = plan(tmp_path, settings)
    select = cut_select_filter(settings)
    assert select and cpu.startswith(select + ',settb=') and gpu.startswith(select + ',settb=')
    # Decoding stays the contiguous In..Out slice; select drops the cut frames.
    assert command[command.index('--start') + 1] == '3'
    assert command[command.index('--frames') + 1] == '28'


def test_pan_zoom_plan_counts_kept_frames(tmp_path, fake_renderer):
    settings = RenderSettings(codec_id='ffv1_mkv', trim_cuts=CUTS, pan_zoom_enabled=True,
                              pan_zoom_start=(0, 0, 32, 32), pan_zoom_end=(8, 8, 16, 16))
    command, cpu, _ = plan(tmp_path, settings)
    assert cpu.startswith(cut_select_filter(settings) + ',') and cpu.endswith('format=gbrp16le')
    assert command[command.index('--pan-moving') + 1] == str(len(KEPT))


def test_playback_windows_skip_cut_frames():
    timing = TimingMap(RenderSettings(trim_cuts=CUTS), 30)
    assert _window_indices(timing, 0, 30) == tuple(KEPT)
    assert [i + 3 for i in _window_indices(timing, 3, 12)] == [3, 4, 10, 11]
    assert _kept_index(timing, 5) == 5 and _kept_index(timing, 10) == 5 and _kept_index(timing, 29) == 19
    shifted = TimingMap(RenderSettings(trim_start=2, trim_end=27, trim_cuts=CUTS), 30)
    assert _kept_index(shifted, 3) == 3  # slice position 3 is source 5 (cut) -> source 10
    assert _kept_index(shifted, 18) == 13  # source 20 (cut) -> source 25
    assert _kept_index(shifted, 25) == 15 and _kept_index(shifted, 26) is None  # Out is source 27


def test_playback_display_order_matches_output(tmp_path):
    timing = TimingMap(RenderSettings(trim_cuts=CUTS), 30)
    assert [timing.source_index(i) for i in range(timing.moving_frames)] == KEPT


def test_preview_rejects_cut_override_for_output_only(tmp_path):
    seq = fake_sequence(tmp_path)
    project = Project(settings=RenderSettings(codec_id='ffv1_mkv'), timings=((SequenceRef.of(seq), Timing(trim_cuts=CUTS)),))
    with pytest.raises(ValueError, match='cut from the output'):
        frame_preview(project, seq, tmp_path / 'cache', None, source_index=7)
    # The source view still inspects cut frames (it then fails only because the file is missing).
    with pytest.raises(ValueError, match='Source frame is missing'):
        frame_preview(project, seq, tmp_path / 'cache', None, source_index=7, view='source')


def samples(path, values):
    with open(path, 'wb') as f:
        f.write(HEADER.pack(b'PTMLUMA1', len(values), SAMPLE.size))
        for value in values:
            f.write(SAMPLE.pack(value, 1.))


def gains(path):
    data = path.read_bytes()
    return [GAIN.unpack_from(data, HEADER.size + i * GAIN.size)[0] for i in range((len(data) - HEADER.size) // GAIN.size)]


def test_deflicker_fit_uses_only_kept_frames(tmp_path):
    flicker = [-5 + .3 * ((i * 7) % 3 - 1) for i in range(30)]
    values = [-1. if any(a <= i < b for a, b in CUTS) else flicker[i] for i in range(30)]
    samples(tmp_path / 'all.ptm', values)
    samples(tmp_path / 'kept.ptm', [values[i] for i in KEPT])
    summary = write_corrections(tmp_path / 'all.ptm', tmp_path / 'cut.exp', window=5, strength=1, cuts=CUTS)
    write_corrections(tmp_path / 'kept.ptm', tmp_path / 'kept.exp', window=5, strength=1)
    cut, kept = gains(tmp_path / 'cut.exp'), gains(tmp_path / 'kept.exp')
    assert len(cut) == 30 and summary['frames'] == 20 and summary['cut_frames'] == 10
    assert [cut[i] for i in KEPT] == pytest.approx(kept)
    assert all(cut[i] == 0 for i in range(30) if i not in KEPT)


def test_deflicker_rejects_cuts_outside_analysis(tmp_path):
    samples(tmp_path / 'all.ptm', [-5.] * 10)
    with pytest.raises(ValueError, match='cuts'):
        write_corrections(tmp_path / 'all.ptm', tmp_path / 'c.exp', window=3, cuts=((8, 12),))


def test_curve_key_changes_with_cuts():
    assert curve_key(RenderSettings()) != curve_key(RenderSettings(trim_cuts=CUTS))


def test_delivery_comment_reports_cuts(tmp_path):
    seq = fake_sequence(tmp_path)
    project = Project(settings=RenderSettings(codec_id='ffv1_mkv'), timings=((SequenceRef.of(seq), Timing(trim_cuts=CUTS)),))
    clip = json.loads(delivery_comment(project, [seq]))['clips'][0]
    assert clip['cuts'] == [[5, 10], [20, 25]] and clip['output_frames'] == 20


# Native pixel checks: tiny solid-colour frames, one distinct colour per source frame.

def colour(prefix, index):
    base = 1000 if prefix == 'A' else 33000
    return (base + index * 900, 60000 - index * 1300, (index * 7919 + base) % 65536)


def solid_sequence(folder, prefix, count):
    np = pytest.importorskip('numpy')
    folder.mkdir(exist_ok=True)
    for index in range(count):
        image = np.empty((32, 32, 3), '<u2'); image[...] = colour(prefix, index)
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb48le',
                        '-video_size', '32x32', '-i', 'pipe:0', '-frames:v', '1', '-c:v', 'tiff',
                        str(folder / f'{prefix}{index + 1:04d}.tif')], input=image.tobytes(), capture_output=True, check=True)
    return [s for s in find_sequences(folder) if s.prefix == prefix][0]


def centre_colours(path):
    return [tuple(int(v) for v in frame[16, 16]) for frame in pixels(path, 32, 32)]


@guarded
@pytest.mark.parametrize('motion', [False, True])
def test_native_export_contains_exactly_kept_frames(native_binary, tmp_path, motion):
    seq = solid_sequence(tmp_path / 'photos', 'A', 30)
    settings = RenderSettings(codec_id='ffv1_mkv', trim_cuts=CUTS)
    if motion:  # geometry/motion path: --filter feeds the Pan & Zoom sampler
        settings = replace(settings, pan_zoom_enabled=True, pan_zoom_start=(0, 0, 32, 32), pan_zoom_end=(8, 8, 16, 16))
    output = tmp_path / 'out.mkv'
    command = native_command(seq, settings, output, [])
    logs = []
    assert FFmpegRunner().run(command, 30, None, logs.append) == 0, logs
    actual = centre_colours(output)
    assert len(actual) == 20
    if motion:  # Pan & Zoom resampling shifts colours by up to ~20 code values even without cuts: match nearest
        nearest = [min(range(30), key=lambda i: sum(abs(a - e) for a, e in zip(got, colour('A', i)))) for got in actual]
        assert nearest == list(KEPT), nearest
    else:
        assert actual == [colour('A', i) for i in KEPT], actual


@guarded
def test_native_combined_export_honours_one_clips_cuts(native_binary, tmp_path):
    a = solid_sequence(tmp_path / 'photos', 'A', 30)
    b = solid_sequence(tmp_path / 'photos', 'B', 6)
    project = Project(settings=RenderSettings(codec_id='ffv1_mkv'), selected_sequences=(SequenceRef.of(a), SequenceRef.of(b)),
                      combine_sequences=True, timings=((SequenceRef.of(a), Timing(trim_cuts=((5, 10),))),))
    logs = []
    assert render_combined(project, [a, b], tmp_path / 'out', FFmpegRunner(), tmp_path / 'cache', log=logs.append) == 0, logs
    output = next(Path(tmp_path / 'out').iterdir())
    expected = [colour('A', i) for i in range(30) if not 5 <= i < 10] + [colour('B', i) for i in range(6)]
    assert centre_colours(output) == expected
