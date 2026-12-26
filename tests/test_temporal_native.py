"""Bounded RGB16 temporal processing through export, paused proof and the native trust boundary."""
from dataclasses import replace
import zlib

import pytest

from test_cleanup_native import write_frames, command, run, uniform, H, W, np
from test_metadata import png, chunk
from test_native import native_binary, pixels
from timelapse_maker.engine import RenderSettings, find_sequences, TimingMap
from timelapse_maker.native import cleanup_arguments, denoise_window
from timelapse_maker.pacing import apply_timing
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import Project, SequenceRef
from timelapse_maker.rendering import render_project
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.temporal import EFFECTS, shutter_widths


def export(root, seq, settings):
    p = Project(settings=replace(settings, codec_id='ffv1_mkv'), selected_sequences=(SequenceRef.of(seq),))
    logs = []
    result = render_project(p, [seq], root / 'video', FFmpegRunner(), root / 'analysis',
                            log=logs.append, full_verification=True)
    assert result.success, (result.message, logs)
    return pixels(result.completed[0], W, H)


def still(root, seq, settings, tick):
    meta, image = frame_preview(Project(settings=settings), seq, root / 'cache', FFmpegRunner(), output_frame=tick)
    assert meta['source_index'] == TimingMap(settings, seq.frame_count).source_index(tick)
    path = root / 'sample.png'
    path.write_bytes(image)
    return pixels(path, W, H)[0]


def photos(root, images):
    write_frames(root / 'photos', images)
    return find_sequences(root / 'photos')[0]


def encode(value):
    return round(65535 * (value * 12.92 if value < .0031308 else 1.055 * value ** (1 / 2.4) - .055))


@pytest.mark.parametrize('name', EFFECTS)
def test_constant_fields_exact_at_cut_and_fixed_hold(tmp_path, native_binary, name):
    samples = [uniform(v) for v in (251, 251, 251, 15639, 65531, 65531, 65531)]
    seq = photos(tmp_path, samples)
    s = RenderSettings(trim_cuts=((3, 4),), hold_seconds=.125, temporal_effects=((name, 5, .7),))
    result = export(tmp_path, seq, s)
    assert len(result) == 9
    assert (result[:3] == 251).all() and (result[3:] == 65531).all()
    assert np.array_equal(still(tmp_path, seq, s, 4), result[4])


@pytest.mark.parametrize('name, expected', [('average', 1/3), ('median', 0), ('exposure', .5),
                                            ('blur', .5), ('blend', 0), ('trails', 1)])
def test_moving_point_in_linear_light(tmp_path, native_binary, name, expected):
    images = [uniform(0) for _ in range(5)]
    for i, image in enumerate(images):
        image[1, i, 0] = 65535
    seq = photos(tmp_path, images)
    s = RenderSettings(temporal_effects=((name, 3, 1.),))
    result = export(tmp_path, seq, s)
    assert abs(int(result[2, 1, 2, 0]) - encode(expected)) <= 1
    assert np.array_equal(still(tmp_path, seq, s, 2), result[2])
    if name == 'trails':
        assert result[2, 1, 0, 0] == 65535 and result[3, 1, 0, 0] == 0
    if name == 'blend':
        assert result[2, 1, 1, 0] == 65535


def test_seeking_replays_trails_from_bounded_reset_and_obeys_splits(tmp_path, native_binary):
    images = [uniform(0) for _ in range(17)]
    for i, image in enumerate(images):
        image[i+2, i, 0] = 65535
    seq = photos(tmp_path, images)
    s = RenderSettings(trim_start=1, trim_splits=(12,), denoise_enabled=True,
                       temporal_effects=(('trails', 8, .83), ('average', 5, .34), ('blur', 7, .3)))
    result = export(tmp_path, seq, s)
    assert result[7, 3, 1, 0] and not result[11, 12, 10, 0]
    for tick in (15, 7, 8, 9, 0, 4):
        assert np.array_equal(still(tmp_path, seq, s, tick), result[tick])


@pytest.mark.parametrize('method, value', [('previous', 0), ('next', 65535), ('blend', encode(.5))])
def test_replacement_does_not_change_duration(tmp_path, native_binary, method, value):
    images = [uniform(v) for v in (9876, 0, 4000, 65535, 5101)]
    seq = photos(tmp_path, images)
    s = apply_timing(RenderSettings(trim_start=1), 5, mode='repair', method=method, frame=2)
    result = export(tmp_path, seq, s)
    assert len(result) == 4 and abs(int(result[1, 0, 0, 0]) - value) <= 1
    assert np.array_equal(still(tmp_path, seq, s, 1), result[1])


@pytest.mark.parametrize('denoise, effects', [
    (True, ()), (False, (('average', 7, 1.),)),
    (True, (('trails', 4, .9), ('blend', 7, .5), ('exposure', 7, .6), ('blur', 5, .2))),
])
def test_repaired_edges_feed_every_window_and_seek(tmp_path, native_binary, denoise, effects):
    images = [uniform(10000) for _ in range(9)]
    images[1][:] = 65535
    images[7][:] = 11000  # Close enough to affect the motion-aware denoiser.
    seq = photos(tmp_path, images)
    s = RenderSettings(denoise_enabled=denoise, denoise_frames=7, denoise_strength=1.,
                       temporal_effects=effects, gap_repairs=((1, 'previous', 0, 0), (7, 'next', 8, 8)))
    assert denoise_window(s, 9, 4) == (0, 9, 4)
    result = export(tmp_path, seq, s)
    assert (result == 10000).all()
    for tick in (4, 8, 0):
        assert np.array_equal(still(tmp_path, seq, s, tick), result[tick])


def test_sparse_repairs_preserve_untouched_pixels_through_cuts_and_hold(tmp_path, native_binary):
    images = [uniform((i + 1) * 2073) for i in range(13)]
    seq = photos(tmp_path, images)
    settings = RenderSettings(trim_cuts=((4, 6),), gap_repairs=((2, 'previous', 1, 1),
                              (9, 'next', 10, 10)), hold_seconds=.125, input_fps=24, output_fps=24)
    result = export(tmp_path, seq, settings)
    order = [0, 1, 1, 3, 6, 7, 8, 10, 10, 11, 12, 12, 12, 12]
    assert np.array_equal(result, np.stack([images[i] for i in order]))
    for tick in (0, 2, 4, 7, 13):
        assert np.array_equal(still(tmp_path, seq, settings, tick), result[tick])


@pytest.mark.parametrize('rate, speed, preset, order', [
    (12, 1., 'linear', [2, 2, 1, 1, 3, 3, 6, 6, 8, 8, 7, 7]),
    (24, 2., 'ease_in', [2, 3, 7]),
])
def test_repaired_target_ticks_exclude_the_tail_cut_before_hold(tmp_path, native_binary, rate, speed, preset, order):
    images = [uniform(1000 + i * 317) for i in range(12)]
    seq = photos(tmp_path, images)
    # Keep 1, 2, 3, 6, 7, 8. Swap both end pairs using their originals. Removed
    # 9 and 10 must never win the final tick, even when easing rounds it down.
    settings = RenderSettings(trim_start=1, trim_end=10, trim_cuts=((4, 6), (9, 11)),
                              gap_repairs=((1, 'next', 2, 2), (2, 'previous', 1, 1),
                                           (7, 'next', 8, 8), (8, 'previous', 7, 7)),
                              hold_seconds=.125, input_fps=rate, output_fps=24,
                              retime_enabled=True, retime_speed=speed, retime_preset=preset)
    result = export(tmp_path, seq, settings)
    assert np.array_equal(result, np.stack([images[i] for i in order + [7] * 3]))
    for tick in (0, len(order) - 1, len(result) - 1):
        assert np.array_equal(still(tmp_path, seq, settings, tick), result[tick])


def test_adjacent_replacements_keep_their_named_originals(tmp_path, native_binary):
    seq = photos(tmp_path, [uniform(v) for v in (0, 65535, 0, 0)])
    s = RenderSettings(gap_repairs=((0, 'next', 1, 1), (1, 'previous', 0, 0),
                                    (2, 'blend', 1, 3), (3, 'previous', 2, 2)))
    result = export(tmp_path, seq, s)
    assert result[:, 0, 0, 0].tolist() == [65535, 0, encode(.5), 0]
    for tick in (0, 1, 2, 3):
        assert np.array_equal(still(tmp_path, seq, s, tick), result[tick])


@pytest.mark.parametrize('window, expected', [(3, 0), (5, .5), (7, 1/3)])
def test_trailing_blend_uses_only_previous_photos_inside_piece(tmp_path, native_binary, window, expected):
    seq = photos(tmp_path, [uniform(v) for v in (0, 65535, 0, 0, 65535, 0)])
    s = RenderSettings(trim_splits=(4,), temporal_effects=(('blend', window, 1.),))
    result = export(tmp_path, seq, s)
    assert abs(int(result[3, 0, 0, 0]) - encode(expected)) <= 1
    assert (result[4:] == 65535).all()
    for tick in (3, 4, 5):
        assert np.array_equal(still(tmp_path, seq, s, tick), result[tick])


@pytest.mark.parametrize('count, operation', [
    (1, ('--temporal', 'average,3,.5')),
    (2, ('--replace-frames', '1,previous')),
])
def test_preflight_validates_linear_light_transfer_before_render(tmp_path, native_binary, count, operation):
    # SMPTE 240M is a real SDR tag, outside the transfer functions used by temporal processing.
    data = png(chunk(b'cICP', bytes((1, 7, 0, 1))), chunk(b'IDAT', zlib.compress(bytes((640 * 6 + 1) * 480))))
    for i in range(1, count + 1):
        (tmp_path / f'A{i:04d}.png').write_bytes(data)
    output = tmp_path / 'out' / 'test.mkv'
    args = command(native_binary, tmp_path / 'A%04d.png', output, count, '--denoise-frames', '3',
                   '--denoise-strength', '0', *operation)
    for extra in (['--preflight', '1'], []):
        assert 'Unsupported source transfer' in run([*args, *extra], ok=False).stderr
        assert not output.exists()


def test_motion_blur_tracks_the_output_clock():
    s = RenderSettings(retime_enabled=True, retime_speed=4., temporal_effects=(('blur', 7, .7),))
    timing = TimingMap(s, 100)
    assert shutter_widths(timing, 10, 30) == shutter_widths(timing, 0, 100)[10:40] == '5' * 30
    assert '--shutter' in cleanup_arguments(s, 100)


@pytest.mark.parametrize('extra', [
    ('--temporal', 'median,5,1.0'), ('--temporal', 'average,3,nan'), ('--temporal', 'blur,3,.4'),
    ('--temporal', 'average,3,.4;average,3,.4'), ('--replace-frames', '2,next'),
    ('--replace-frames', '1,blend', '--denoise-breaks', '1'), ('--replace-frames', '0,previous'),
])
def test_temporal_worker_rejects_bad_windows_before_publication(tmp_path, native_binary, extra):
    pattern = write_frames(tmp_path / 'photos', [uniform(0)] * 3)
    output = tmp_path / 'out' / 'test.mkv'
    run(command(native_binary, pattern, output, 3, '--denoise-frames', '3', '--denoise-strength', '0', *extra), ok=False)
    assert not output.exists()
