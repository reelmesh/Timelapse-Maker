"""Numerical, native and persistence checks of weighted references and repeated fitting."""
from dataclasses import replace
import math
from pathlib import Path
import threading

import pytest

from timelapse_maker import analysis_cache, reference_exposure as areas
from timelapse_maker.deflicker import (Analysis, ExposureSession, GAIN3, HEADER, SAMPLE, curve_key,
                                      write_curve)
from timelapse_maker.engine import RenderSettings, find_sequences, render_settings_from_dict
from timelapse_maker.operations import ProjectSession, apply_edit
from timelapse_maker.project import Project, SequenceRef, load_project, save_project
from timelapse_maker.rendering import validate_project_sources
from timelapse_maker.runner import FFmpegRunner
from test_cleanup_pipeline import sequence_of
from test_deflicker import gains, samples_file
from test_native import native_binary


def test_residual_fits_improve_flicker_over_existing_ramp_without_moving_endpoints(tmp_path):
    base = [-6 + i * .01 for i in range(301)]
    ramp = [.8 * math.sin(i / 30) for i in range(len(base))]
    signal = [v + (-.3 if i % 2 else .3) for i, v in enumerate(base)]
    path = samples_file(tmp_path / 'signal', [(a - b, 1) for a, b in zip(signal, ramp)])
    def correct(passes):
        output = tmp_path / 'curve'
        report = write_curve(output, len(base), samples=path, ramp=ramp, deflicker=(25, .7), passes=passes)
        corrected = [v - r + d for v, r, d in zip(signal, ramp, gains(output))]
        error = math.sqrt(sum((a - b) ** 2 for a, b in zip(corrected, base)) / len(base))
        return report, corrected, error
    _, _, single = correct(1)
    stats, corrected, repeated = correct(4)
    assert 1 < stats['passes_applied'] <= 4
    assert stats['residual_after_ev'] < stats['residual_before_ev'] * .1
    assert repeated < single * .3
    assert (corrected[0], corrected[-1]) == pytest.approx((base[0], base[-1]), abs=.055)
    assert corrected[-1] - corrected[0] == pytest.approx(3., abs=.001)


def test_stable_light_change_is_not_smoothed_away_and_flat_result_stalls(tmp_path):
    observed = [-5 + (i >= 60) + (-.25 if i % 2 else .25) for i in range(120)]
    source = samples_file(tmp_path / 'signal', [(v, 1.) for v in observed])
    target = tmp_path / 'curve'
    stats = write_curve(target, len(observed), samples=source, deflicker=(25, .7), passes=4)
    values = [a + b for a, b in zip(observed, gains(target))]
    assert stats['protected_changes'] == 1
    assert values[60] - values[59] == pytest.approx(1., abs=.12)
    source = samples_file(source, [(-6 + i * .01, 1.) for i in range(120)])
    stats = write_curve(target, 120, samples=source, deflicker=(25, 1), passes=4)
    assert stats['passes_applied'] == 0 and gains(target) == [0.] * 120


def test_total_cap_cut_confidence_and_cancellation_during_a_later_fit(tmp_path):
    values = [(-4 + .25 * (-1)**i, 1) for i in range(81)]
    values[21] = (-12., 1.)
    values[44] = (-3., 0.)
    path = samples_file(tmp_path / 'source', values)
    target = tmp_path / 'curve'
    args = dict(samples=path, deflicker=(19, .5), cuts=((3, 5),), passes=4)
    stats = write_curve(target, len(values), **args)
    g = gains(target)
    assert stats['limited_frames'] >= 1 and g[21] == 1 and max(map(abs, g)) <= 1
    assert stats['unreliable_frames'] == 1 and g[44] == g[3] == g[4] == 0
    before = target.read_bytes()
    calls = 0
    def cancelled():
        nonlocal calls
        calls += 1
        return calls > 170
    with pytest.raises(ValueError, match='cancelled'):
        write_curve(target, len(values), **args, cancelled=cancelled)
    assert target.read_bytes() == before and not list(tmp_path.glob('.exposure-*'))


def _reference(level, *, hand=False, clipped=False):
    pattern = (96,) * 8 + (160,) * 8 if hand else (128,) * 16
    return areas.REFERENCE.pack(level, .75 if clipped else 1., level, level, level,
                                .25 if clipped else 0., 1. if clipped else .35, *pattern)


def _signals(file, count):
    with file.open('wb') as handle:
        handle.write(HEADER.pack(b'PTMREFS1', count, 2 * areas.REFERENCE.size))
        for i in range(count):
            handle.write(_reference(-6. if i == 8 else -4., hand=i in (8, 10), clipped=i == 11))
            handle.write(_reference(-2., hand=i == 10))


def _settings(**changes):
    return replace(RenderSettings(deflicker_enabled=True, deflicker_region=(2, 0, 40, 20),
                                  deflicker_regions=((50, 0, 40, 20, 3.),)), **changes)


def test_hand_rejection_preserves_brightness_when_a_darker_area_drops_out_and_flags_clipping(tmp_path):
    data = Analysis(tmp_path / 'samples', 'source', 15, 0, None, tmp_path / 'rgb', tmp_path, tmp_path / 'refs')
    _signals(data.references, 15)
    def combine(reject):
        areas.combine(data, _settings(deflicker_reject_motion=reject), (), lambda: False)
        return list(SAMPLE.iter_unpack(data.samples.read_bytes()[HEADER.size:]))
    assert combine(False)[8] == pytest.approx((-3., 1.))
    samples = combine(True)
    assert samples[8] == pytest.approx(samples[7]) and samples[8] == pytest.approx((-2.5, 1.))
    assert samples[10][1] == 0
    target = tmp_path / 'curve'
    write_curve(target, data.frame_count, samples=data.samples, channels=data.channels,
                deflicker=(9, .7), color=(5, .5), passes=3)
    shifts = list(GAIN3.iter_unpack(target.read_bytes()[HEADER.size:]))
    assert shifts[10] == (0., 0., 0.)
    marks, report = areas.review_marks(data, target, (), lambda: False)
    assert report['motion_frames'] == 2 and report['clipping_frames'] == 1
    assert dict(marks)[8] == areas.MOTION and dict(marks)[10] & areas.UNRELIABLE
    assert dict(marks)[11] & areas.CLIPPED


def test_reuse_measurements_for_weights_strength_passes_and_rejection_but_recheck_box_changes(tmp_path, monkeypatch):
    sequence = sequence_of(tmp_path, 15)
    class Writer:
        _cancelled = threading.Event()
        calls = 0
        def run(self, command, frames, **kwargs):
            self.calls += 1
            _signals(Path(command[command.index('--output') + 1]), frames)
            return 0
    monkeypatch.setattr(areas, 'analysis_command', lambda _, __, dest, region: [
        '--analyze-luminance', '1', '--output', str(dest), '--crop-x', '2', '--crop-y', '0',
        '--crop-width', '40', '--crop-height', '20'])
    runner, session = Writer(), ExposureSession()
    try:
        base = _settings()
        session.prepare(sequence, base, tmp_path, runner)
        data = session.analysis
        for key, value in (('deflicker_weight', 2.), ('deflicker_strength', .2), ('deflicker_passes', 3),
                           ('deflicker_reject_motion', True), ('deflicker_regions', ((50, 0, 40, 20, 1.5),))):
            changed = replace(base, **{key: value})
            session.prepare(sequence, changed, tmp_path, runner)
            assert session.analysis is data and runner.calls == 1 and session.curve_key != curve_key(base)
        moved = replace(base, deflicker_regions=((51, 0, 40, 20, 1.5),))
        session.prepare(sequence, moved, tmp_path, runner)
        assert runner.calls == 2 and session.analysis is not data and not data.references.exists()
    finally:
        session.close()
    command = areas.analysis_command(None, None, tmp_path / 'out', None)
    def key(x):
        return analysis_cache.analysis_path(tmp_path, 'source', [*command, '--exposure-references',
                                            f'primary;{x},0,40,20'], [(None, b'PTMREFS1', 144)])
    assert key(50) != key(51)


@pytest.mark.parametrize('bad', [
    {'deflicker_passes': 5}, {'deflicker_passes': True}, {'deflicker_passes': 0},
    {'deflicker_reject_motion': 1}, {'deflicker_weight': float('nan')}, {'deflicker_weight': 0},
    {'deflicker_regions': [[0, 0, 20, 20, 2.]] * 4}, {'deflicker_regions': [[10, 10, 5, 1, .2]]},
    {'deflicker_regions': [[0, 0, 20, 20, True]]}, {'deflicker_regions': [[0, 0, 20, 20]]},
])
def test_invalid_references_refused_during_deserialization(bad):
    with pytest.raises(ValueError):
        render_settings_from_dict(bad)


def test_project_edit_roundtrip_undo_and_source_dimensions(tmp_path):
    sequence = sequence_of(tmp_path, 8)
    ref = SequenceRef.of(sequence)
    before = Project(selected_sequences=(ref,), active_sequence=ref)
    session = ProjectSession(before)
    session.sequences = (sequence,)
    patch = {'clip': 1, 'timing': {'deflicker_enabled': True, 'deflicker_region': [2, 0, 40, 20],
                                   'deflicker_regions': [[50, 0, 40, 20, 3.]], 'deflicker_passes': 3,
                                   'deflicker_reject_motion': True}}
    project = apply_edit(session, patch, expected_revision=0)
    assert project.settings_for(ref) == _settings(deflicker_passes=3, deflicker_reject_motion=True)
    assert session.undo() == before and session.redo() == project
    path = tmp_path / 'source.tlmaker'
    save_project(project, path)
    assert load_project(path) == project
    with pytest.raises(ValueError, match='reference area'):
        validate_project_sources(project, [sequence], lambda _: (64, 32))


def test_native_single_decode_multiple_areas_reject_occlusion_and_preserve_sources(native_binary, tmp_path):
    from PIL import Image, ImageDraw
    folder = tmp_path / 'photographs'
    folder.mkdir()
    for i in range(17):
        level = 100 if i % 2 else 120
        image = Image.new('RGB', (96, 32), (level,) * 3)
        if i == 9:
            ImageDraw.Draw(image).rectangle((2, 0, 21, 19), fill=(40,) * 3)
        if i == 13:
            ImageDraw.Draw(image).rectangle((50, 0, 89, 19), fill=(255,) * 3)
        image.save(folder / f'F{i:03}.png')
    sequence, = find_sequences(folder)
    original = [path.read_bytes() for path in sequence.frames]
    runner, session = FFmpegRunner(), ExposureSession()
    try:
        settings = _settings(deflicker_reject_motion=True, deflicker_passes=3)
        session.prepare(sequence, settings, tmp_path / 'analysis', runner)
        assert session.analysis.references.stat().st_size == HEADER.size + 17 * 2 * areas.REFERENCE.size
        assert dict(session.marks)[9] & areas.MOTION and dict(session.marks)[13] & areas.CLIPPED
        assert session.graph[9][1] == pytest.approx(session.graph[7][1], abs=.001)
        session.verify(runner)
        runner.cancel()
        with pytest.raises(ValueError, match='cancelled'):
            session.prepare(sequence, replace(settings, deflicker_passes=2), tmp_path / 'analysis', runner)
    finally:
        session.close()
    assert not list((tmp_path / 'analysis').iterdir())
    assert original == [path.read_bytes() for path in sequence.frames]
