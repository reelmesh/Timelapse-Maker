"""Stage isolation and crop-local geometry preserve stored coordinate contracts."""
from dataclasses import replace
import pytest
from timelapse_maker.engine import RenderSettings
from timelapse_maker.framing_pipeline import TOOLS, framing_domain, framing_matrix, stage_settings
from timelapse_maker.straighten import _project
from timelapse_maker.warp import compile_warp


def settings(**changes):
    return replace(RenderSettings(crop_enabled=True,crop_x=10,crop_y=8,crop_width=64,crop_height=40,
        straighten_enabled=True,straighten_auto_fill=False,transform_enabled=True,transform_flip_horizontal=True,
        pan_zoom_enabled=True,pan_zoom_start=(10,8,64,40),pan_zoom_end=(18,12,32,20),
        warp_enabled=True,warp_points=((.5,.5,.01,.01),),lens_manual_enabled=True,lens_manual_amount=.02,
        spots_enabled=True,spots=((5.,5.,2.),),stabilize_enabled=True),**changes)


@pytest.mark.parametrize('tool',TOOLS)
def test_stage_source_is_previous_output_and_retains_saved_edits(tool):
    original=settings()
    before=stage_settings(original,tool)
    after=stage_settings(original,tool,output=True)
    index=TOOLS.index(tool)
    if index: assert before==stage_settings(original,TOOLS[index-1],output=True)
    for i,name in enumerate(('spots_enabled','stabilize_enabled','lens_manual_enabled','crop_enabled','straighten_enabled','transform_enabled','pan_zoom_enabled','warp_enabled')):
        assert getattr(before,name)==(i<index)
        assert getattr(after,name)==(i<=index)
    assert before.pan_zoom_start==original.pan_zoom_start
    assert before.warp_points==original.warp_points
    assert original==settings()


def test_crop_defines_straighten_center_and_warp_canvas_without_rewriting_coordinates():
    edited=settings()
    assert framing_domain(edited,(96,64))==(10,8,64,40)
    matrix=framing_matrix(edited,(96,64))
    assert _project(matrix,(10,8))==pytest.approx((74,8))
    assert _project(matrix,(74,48))==pytest.approx((10,48))
    assert compile_warp(edited,(96,64)).size==(64,40)
    assert edited.pan_zoom_start==(10,8,64,40)


def test_guides_outside_crop_rejected_instead_of_silently_remapped():
    # Perspective uses its edges, so ones outside the crop must be redrawn rather than remapped.
    edited=settings(straighten_mode='perspective',straighten_angle=0,
                    straighten_edge_a=(0.,8.,4.,48.),straighten_edge_b=(90.,8.,86.,48.))
    with pytest.raises(ValueError,match='cropped source'):
        framing_matrix(edited,(96,64))
    # Rotation uses only the angle: a horizon outside a later crop still renders.
    framing_matrix(settings(straighten_horizon=(0.,20.,90.,20.),straighten_angle=0),(96,64))
