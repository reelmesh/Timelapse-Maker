from dataclasses import asdict, replace
import json

import pytest

from timelapse_maker.engine import RenderSettings, TimingMap, render_settings_from_dict
from timelapse_maker.pacing import apply_timing, fit_duration, paced_timing, timing_summary
from timelapse_maker.project import Timing
from timelapse_maker.retime import RetimeNode

BASE = RenderSettings()


def test_duration_targets_and_fixed_hold():
    fitted = fit_duration(BASE, 240, 5)
    assert fitted.retime_speed == 2.
    one = replace(BASE, retime_enabled=True, retime_nodes=(RetimeNode(0, 1.), RetimeNode(1, 2.)))
    assert fit_duration(one, 1, 1 / 24).retime_speed == 1.
    assert timing_summary(fitted, 240) == dict(frames=120, seconds=5., retained=240, repeated=0,
                                               dropped=120, excluded=0, hold_frames=0, replaced=0, effects=[])
    curve = (RetimeNode(0, .8), RetimeNode(.55, 1.6), RetimeNode(1, .6))
    original = replace(BASE, retime_enabled=True, retime_nodes=curve, hold_seconds=1.5)
    fitted = fit_duration(original, 240, 8)
    assert fitted.retime_nodes == curve
    clock = TimingMap(fitted, 240)
    assert clock.output_frames == 192 and clock.hold_frames == 36
    with pytest.raises(ValueError, match='hold'):
        fit_duration(original, 240, 1.)
    with pytest.raises(ValueError, match='speed'):
        fit_duration(BASE, 240, 120.)


def test_pacing_intervals_avoid_clock_resets_and_cut_discontinuities():
    settings = replace(BASE, trim_cuts=((3, 5),))
    slow = paced_timing(settings, 8, (0, 1, 2, 3, 4, 600, 602, 606), mode='interval')
    assert slow.retime_nodes[0].speed > slow.retime_nodes[-1].speed
    assert slow.retime_nodes[0].speed == slow.retime_nodes[3].speed
    with pytest.raises(ValueError, match='backwards'):
        paced_timing(BASE, 3, (11, 12, 1), mode='interval')
    with pytest.raises(ValueError, match='measurable'):
        paced_timing(BASE, 3, (0, 0, 0))
    with pytest.raises(ValueError):
        paced_timing(BASE, 3, (1, float('nan'), 2))
    changes = [0.] + [1.] * 999 + [3.] * 1000
    proposed = apply_timing(BASE, 2000, mode='progress', changes=changes, target_seconds=60)
    assert len(proposed.retime_nodes) <= 32
    assert TimingMap(proposed, 2000).output_frames == 1440


def test_adaptive_keeps_endpoints_and_larger_changes():
    changes = (0, 1, 10, 4, 5, 6, 9, 0)
    settings = apply_timing(BASE, 8, mode='adaptive', changes=changes, keep=4)
    assert TimingMap(settings, 8).kept_ranges == ((0, 1), (2, 3), (6, 8))
    with pytest.raises(ValueError, match='endpoints'):
        apply_timing(settings, 8, mode='adaptive', changes=changes, keep=3)


def test_replacement_is_a_persistent_edit_skip_shortens_and_restore_returns():
    settings = apply_timing(BASE, 6, mode='repair', method='blend', frame=2, effects=[['average', 3, .5]])
    assert settings.gap_repairs == ((2, 'blend', 1, 3),)
    assert timing_summary(settings, 6)['replaced'] == 1
    assert render_settings_from_dict(json.loads(json.dumps(asdict(settings)))) == settings
    assert Timing.of(settings).apply(BASE) == settings
    with pytest.raises(ValueError, match='cut'):
        TimingMap(replace(settings, trim_splits=(3,)), 6)
    with pytest.raises(ValueError, match='neighbours'):
        apply_timing(BASE, 6, mode='repair', method='previous', frame=0)
    cut = apply_timing(settings, 6, mode='repair', method='skip', frame=2)
    assert not cut.gap_repairs and TimingMap(cut, 6).output_frames == 5
    restored = apply_timing(cut, 6, mode='repair', method='restore', frame=2)
    assert TimingMap(restored, 6).output_frames == 6


@pytest.mark.parametrize('effects', [
    [['other', 3, 1]], [['average', 3, .3]] * 2, [['median', True, .5]], [['median', 7, True]],
    [['exposure', 3, -1]], [['average', 15, .2]], [['blur', 5, float('nan')]], [['trails', 10001, 1.]],
])
def test_invalid_effects_rejected_by_project_and_operation(effects):
    with pytest.raises(ValueError):
        apply_timing(BASE, 6, effects=effects)
    with pytest.raises(ValueError):
        render_settings_from_dict({'temporal_effects': effects})
