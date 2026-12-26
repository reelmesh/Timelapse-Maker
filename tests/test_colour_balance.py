"""White balance and tint stay in the shared exposure curve, from project edits to RGB16 proof."""
from dataclasses import replace

import pytest

from timelapse_maker import reference_exposure, rendering
from timelapse_maker.deflicker import Analysis, CHANNELS, HEADER, curve_key, ev_anchors, write_curve
from timelapse_maker.engine import RenderSettings, find_sequences, render_settings_from_dict
from timelapse_maker.operations import ProjectSession, apply_edit
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import Project, SequenceRef, load_project, save_project
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.scopes import measure
from test_cleanup_pipeline import sequence_of
from test_color_drift_nodes import write_file, rows_of
from test_native import _profiled_png, native_binary, pixels


@pytest.mark.parametrize('field,value', [
    ('balance', True), ('balance', 2.001), ('tint', -1.01), ('tint', float('nan')),
    ('tint_nodes', [[3, .2], [3, .4]]), ('tint_nodes', [[3, 1.01]]),
    ('reference', False), ('reference', 1.5), ('reference', -1)
])
def test_shared_colour_validation(field, value):
    with pytest.raises(ValueError, match='Colour drift'):
        render_settings_from_dict({'color_drift_' + field: value})


def test_project_round_trip_and_curve_identity(tmp_path):
    seq = sequence_of(tmp_path, 5)
    ref = SequenceRef.of(seq)
    original = Project(selected_sequences=(ref,)).with_clips((ref,))
    session = ProjectSession(original)
    session.set_catalog((seq,))
    patch = {'color_drift_balance': -.3, 'color_drift_tint': .25, 'color_drift_reference': 2,
             'color_drift_tint_nodes': [[2, -.4]], 'color_drift_enabled': True}
    apply_edit(session, {'clip': session.clip_id(ref), 'timing': patch})
    path = tmp_path / 'colour.tlmaker'
    save_project(session.current, path)
    after = load_project(path).settings_for(ref)
    assert after.color_drift_tint_nodes == ((2, -.4),)
    for field in patch:
        assert curve_key(after) != curve_key(replace(after, **{field: getattr(RenderSettings(), field)}))
    assert session.undo() == original


def test_match_preserves_neutrality_and_combines_tint_and_balance_nodes(tmp_path):
    channels = write_file(tmp_path / 'rgb', b'PTMRGB01', CHANNELS,
                          [(-4., -4., -4., 1.), (-3.5, -4., -4.25, 1.), (-1., -2., -1., 1.),
                           (-5., -4., -3., .2), (-2., -2., -2., 1.)])
    target = tmp_path / 'curve'
    stats = write_curve(target, 5, channels=channels, color=(3, 1), reference=0, cuts=((2, 3),))
    assert stats['colour_reference_available'] and stats['colour_unreliable_frames'] == 1
    assert rows_of(target) == [(0.,) * 3, (-.5, 0., .25), (0.,) * 3, (0.,) * 3, (0.,) * 3]
    write_curve(target, 5, channels=channels, color=(3, .5), reference=0, cuts=((2, 3),),
                balance=.5, tint=.1, color_nodes=ev_anchors(((21, .3),), 20, 5),
                tint_nodes=ev_anchors(((21, -.2),), 20, 5))
    gained = rows_of(target)
    assert gained[0] == pytest.approx((.35, 0., -.15))
    assert gained[1] == pytest.approx((.05, 0., -.375))
    assert gained[2] == (0.,) * 3


@pytest.mark.parametrize('reference', [-1, 0, 1, 2, 4])
def test_unreliable_or_cut_reference_keeps_manual_corrections_without_a_silent_auto_fit(tmp_path, reference):
    channels = write_file(tmp_path / 'rgb', b'PTMRGB01', CHANNELS,
                          [(-18., -4., -3., 1.), (-3., -4., -3., 1.), (-3., -4., -3., 0.), (-5., -3., -3., 1.)])
    target = tmp_path / 'curve'
    report = write_curve(target, 4, channels=channels, color=(5, 1), reference=reference, cuts=((1, 2),), tint=.25)
    assert not report['colour_reference_available'] and report['colour_unreliable_frames'] == 3
    assert rows_of(target) == [(.25, 0., .25), (0.,) * 3, (.25, 0., .25), (.25, 0., .25)]


def test_match_uses_only_shared_reliable_regions(tmp_path):
    analysis = Analysis(tmp_path / 'samples', 'source', 3, 0, None, tmp_path / 'rgb', tmp_path, tmp_path / 'refs')
    record = reference_exposure.REFERENCE
    settings = RenderSettings(deflicker_regions=((20, 10, 4, 4, 2.),))
    def region(red, good=True):
        return record.pack(-4., float(good), red, -4., -4., 0., .2, *([128] * 16))
    with analysis.references.open('wb') as file:
        file.write(HEADER.pack(b'PTMREFS1', 3, record.size * 2))
        file.write(region(-4.) + region(-6., False))
        file.write(region(-4.5) + region(-3.))
        file.write(region(-4., False) + region(-4.))
    reference_exposure.combine(analysis, settings, (), lambda: False)
    first = tmp_path / 'matched'
    stats = write_curve(first, 3, channels=analysis.channels, color=(5, 1), reference=0, areas=(analysis, settings))
    assert stats['colour_unreliable_frames'] == 1
    assert rows_of(first) == [(0.,) * 3, (.5, 0., 0.), (0.,) * 3]


def test_cpu_reference_patch_matches_lossless_and_inspected_output_across_trim(native_binary, tmp_path):
    np = pytest.importorskip('numpy')
    source = tmp_path / 'photos'
    source.mkdir()
    tones = [(12000, 12000, 12000), (33000, 33000, 33000), (35000, 33000, 29000),
             (19000, 19000, 19000), (24000, 25500, 26900)]
    for i, tone in enumerate(tones):
        frame = np.empty((48, 96, 3), dtype=np.uint16)
        frame[:, :48] = tone
        frame[:, 48:] = (8200, 19000, 39123)
        _profiled_png(source / f'A{i:03}.png', frame, None)
    sequence, = find_sequences(source)
    ref = SequenceRef.of(sequence)
    settings = RenderSettings(codec_id='ffv1_mkv', trim_start=1, trim_cuts=((3, 4),),
                              color_drift_enabled=True, color_drift_reference=1, deflicker_region=(0, 0, 48, 48))
    project = Project(settings=settings, selected_sequences=(ref,))
    root = tmp_path / 'cache'
    result = rendering.render_project(project, [sequence], tmp_path / 'output', FFmpegRunner(), root)
    assert result.success, result.message
    movie, = result.completed
    actual = pixels(movie, 96, 48).astype('int32')
    assert len(actual) == 3
    def linear(rgb):
        return ((np.asarray(rgb) / 65535 + .055) / 1.055) ** 2.4
    for tick, index in enumerate((1, 2, 4)):
        tone = tones[index]
        gain = linear(tone[1]) / linear(tone)
        patch = linear((8200, 19000, 39123)) * gain
        expected = np.rint((1.055 * patch ** (1 / 2.4) - .055) * 65535)
        assert np.abs(actual[tick, :, :48] - tone[1]).max() <= 1
        assert np.abs(actual[tick, :, 48:] - expected).max() <= 1
        for region in (None, (0, 0, 96, 48)):
            metadata, png = frame_preview(project, sequence, root, FFmpegRunner(), output_frame=tick, region=region)
            assert metadata['source_index'] == index
            still = tmp_path / 'proof.png'
            still.write_bytes(png)
            assert np.array_equal(pixels(still, 96, 48)[0], actual[tick])
            sample = measure(png)
            assert sample.highlights == sample.shadows == 0
            assert sample.histogram[1][tone[1] >> 8] >= 48 * 48
