from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from timelapse_maker.engine import RenderSettings
from timelapse_maker.timeline import EDIT_KINDS, edit_kinds

BASE = RenderSettings()


def test_defaults_have_no_edits():
    assert edit_kinds(BASE) == frozenset()
    assert edit_kinds(BASE, frame_count=10, size=(100, 50)) == frozenset()


@pytest.mark.parametrize('kind, values', [
    ('lens', dict(lens_manual_enabled=True, lens_manual_amount=.1)),
    ('crop', dict(crop_enabled=True, crop_x=4, crop_y=0, crop_width=40, crop_height=20)),
    ('straighten', dict(straighten_enabled=True, straighten_angle=2.)),
    ('straighten', dict(straighten_enabled=True, straighten_angle=2)),
    ('pan_zoom', dict(pan_zoom_enabled=True, pan_zoom_start=(0, 0, 40, 20), pan_zoom_end=(10, 10, 20, 10))),
    ('warp', dict(warp_enabled=True, warp_points=((.5, .5, .1, 0.),))),
    ('trim', dict(trim_start=1)),
    ('trim', dict(hold_seconds=1.)),
    ('trim', dict(trim_end=5)),
    ('retime', dict(retime_enabled=True, retime_speed=2.)),
    ('deflicker', dict(deflicker_enabled=True)),
    ('ramp', dict(ramp_enabled=True)),
    ('color_drift', dict(color_drift_enabled=True)),
    ('spots', dict(spots_enabled=True, spots=((5., 5., 2.),))),
    ('stabilize', dict(stabilize_enabled=True)),
    ('denoise', dict(denoise_enabled=True)),
])
def test_each_kind(kind, values):
    assert edit_kinds(replace(BASE, **values), frame_count=10) == {kind}


def test_inert_settings_are_not_edits():
    inert = [dict(lens_manual_enabled=True), dict(straighten_enabled=True), dict(warp_enabled=True),
             dict(retime_enabled=True), dict(deflicker_enabled=True, deflicker_strength=0.),
             dict(lens_manual_amount=.1), dict(trim_end=9), dict(spots_enabled=True),
             dict(color_drift_enabled=True, color_drift_strength=0.), dict(denoise_enabled=True, denoise_strength=0.),
             dict(spots=((5., 5., 2.),))]
    for values in inert:
        assert edit_kinds(replace(BASE, **values), frame_count=10) == frozenset(), values
    full = replace(BASE, crop_enabled=True, crop_width=100, crop_height=50)
    assert edit_kinds(full, size=(100, 50)) == frozenset()
    assert edit_kinds(full) == {'crop'}  # Unknown source size: an enabled rect counts.


def test_lens_profile_and_names():
    profiled = SimpleNamespace(**{**asdict(BASE), 'lens_profile': object()})
    assert edit_kinds(profiled) == {'lens'}
    assert set(EDIT_KINDS) == {'lens', 'crop', 'straighten', 'transform', 'pan_zoom', 'warp', 'trim', 'retime', 'deflicker',
                               'ramp', 'color_drift', 'spots', 'stabilize', 'denoise'}
