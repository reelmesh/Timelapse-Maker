"""Focused framing controls; no window, native worker, or media decoding."""
from dataclasses import replace
from types import SimpleNamespace

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
import pytest

from timelapse_maker.engine import RenderSettings
from timelapse_maker.lens import camera_choices, camera_lenses, lens_choices, validate_lens
from timelapse_maker.project import Warp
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


# Level's manual rotation moved to Transform (docs/TRANSFORM.md); its drag tests are in tests/test_transform_ui.py.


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
