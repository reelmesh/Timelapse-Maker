"""Focused framing controls; no window, native worker, or media decoding."""
from dataclasses import replace
from types import SimpleNamespace

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
import pytest

from timelapse_maker.engine import RenderSettings
from timelapse_maker.lens import camera_choices, camera_lenses, lens_choices, validate_lens
from timelapse_maker.project import Straighten, Warp
from timelapse_maker.straighten import horizon_angle
from timelapse_maker.straighten_ui import StraightenEditor
from timelapse_maker.warp_ui import WarpEditor


def test_catalog_browsing_retains_calibration_constraints():
    camera = next(c for c in camera_choices() if (c['maker'], c['model']) == ('Panasonic', 'DMC-G7'))
    assert camera['crop'] == 2
    lens = 'Lumix G Vario 14-45mm f/3.5-5.6 Asph. Mega OIS'
    assert lens in camera_lenses(camera)
    metadata = dict(camera_make='Panasonic', camera_model='DMC-G7', lens=lens, focal_length_mm=45)
    profile, = lens_choices(metadata, (640, 480))
    validate_lens(RenderSettings(lens_profile=profile), (640, 480), metadata)
    # Lensfun parity: any raster aspect (diagonal normalization) and interpolated focal lengths.
    assert lens_choices(metadata, (4592, 2584))[0].geometry == 'full_sensor'
    assert len(lens_choices(metadata | {'focal_length_mm': 44.9}, (640, 480))[0].calibrated_focals) > 1
    with pytest.raises(ValueError, match='metadata'):
        validate_lens(RenderSettings(lens_profile=profile), (640, 480), {k:v for k,v in metadata.items() if k != 'lens'})
    assert not camera_lenses(camera | {'mount': 'Unknown'})


def rotation_editor():
    commits = []
    owner = SimpleNamespace(_straighten=Straighten(True), _commit_project_from_ui=lambda: commits.append(1))
    editor = SimpleNamespace(owner=owner, _syncing=False, _angle_drag=False, _angle_blocked=False,
                             finish_entry=lambda: True, sync=lambda: None)
    def apply(model, commit=True):
        owner._straighten=model
        if commit:owner._commit_project_from_ui()
        return True
    editor.apply=apply
    return editor, commits


def test_rotation_drag_previews_then_commits_once_and_keyboard_commits():
    editor, commits = rotation_editor()
    StraightenEditor.begin_rotation(editor)
    for value in (1, 2.5, 3):
        StraightenEditor.rotate(editor, SimpleNamespace(get_value=lambda v=value:v))
        assert editor.owner._straighten.straighten_angle == value
        assert not commits
    StraightenEditor.end_rotation(editor)
    assert len(commits) == 1
    StraightenEditor.rotate(editor, SimpleNamespace(get_value=lambda:4))
    assert len(commits) == 2


def test_rotation_rejects_invalid_pending_text_before_drag():
    editor, commits = rotation_editor()
    editor.finish_entry=lambda:False
    StraightenEditor.begin_rotation(editor)
    StraightenEditor.rotate(editor, SimpleNamespace(get_value=lambda:10))
    StraightenEditor.end_rotation(editor)
    assert editor.owner._straighten.straighten_angle == 0
    assert not commits


def test_rotation_numeric_flush_precedes_slider_value_and_clears_guide():
    editor, commits = rotation_editor()
    def finish():
        editor.owner._straighten=replace(editor.owner._straighten,straighten_angle=horizon_angle((0,0,20,2)),
                                         straighten_horizon=(0,0,20,2))
        return True
    editor.finish_entry=finish
    StraightenEditor.rotate(editor, SimpleNamespace(get_value=lambda:12))
    assert editor.owner._straighten.straighten_angle == 12
    assert editor.owner._straighten.straighten_horizon is None
    assert len(commits) == 1


def test_show_mesh_draws_when_warp_is_bypassed():
    strokes=[]
    class Context:
        def __getattr__(self, name):
            return lambda *args: strokes.append(name)
    editor=SimpleNamespace(show=SimpleNamespace(get_active=lambda:True),
        owner=SimpleNamespace(_preview_size=(640,480),_warp=Warp()),
        transform=lambda:(0,0,1,1),canvas_size=lambda:(640,480),position=lambda p:p,handles=lambda:[(.5,.5)],selected=(.5,.5))
    WarpEditor.draw(editor, Context(), 640, 480)
    assert 'stroke' in strokes and 'arc' in strokes
    strokes.clear();editor.show.get_active=lambda:False
    WarpEditor.draw(editor, Context(), 640, 480)
    assert not strokes


def test_profile_browsing_requires_explicit_override_for_missing_metadata():
    from timelapse_maker.lens_ui import LensEditor
    from timelapse_maker.project import Lens
    metadata=dict(camera_make='Panasonic',camera_model='DMC-G7',
                  lens='Lumix G 14mm f/2.5 Asph.',focal_length_mm=14)
    candidate,=lens_choices(metadata,(640,480))
    state={}
    owner=SimpleNamespace(preview_pixbuf=object(),active_ref=object(),_preview_size=(640,480),
        _preview_metadata=metadata,_lens=Lens(),_settings=lambda:RenderSettings())
    editor=SimpleNamespace(_syncing=False,owner=owner,profiles={'0':candidate},
        profile=SimpleNamespace(get_active_id=lambda:'0'),
        apply_profile=SimpleNamespace(set_sensitive=lambda v:state.update(enabled=v),set_tooltip_text=lambda v:None),
        notice=SimpleNamespace(set_label=lambda v:state.update(notice=v)))
    LensEditor.selection_changed(editor)
    assert state['enabled']
    owner._preview_metadata={k:v for k,v in metadata.items() if k!='lens'}
    LensEditor.selection_changed(editor)
    assert not state['enabled'] and 'metadata' in state['notice']
    editor.profiles={'0':replace(candidate,selection='manual')}
    LensEditor.selection_changed(editor)
    assert state['enabled']
    editor.profiles={}
    LensEditor.selection_changed(editor)
    assert not state['enabled'] and 'No calibration' in state['notice']
