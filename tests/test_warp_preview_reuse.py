"""A new frame at an unchanged view reuses the corrected-preview mesh; guarded GTK runtime."""
import time

import pytest

from timelapse_maker.app import Gdk, GLib, Gtk
from timelapse_maker.engine import RenderSettings
from timelapse_maker.straighten import straighten_matrix
from timelapse_maker.warp_preview import WarpPreview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK runtime')


def _texture(value):
    data = GLib.Bytes.new(bytes([value]) * (640 * 400 * 3))
    return Gdk.MemoryTexture.new(640, 400, Gdk.MemoryFormat.R8G8B8, data, 640 * 3)


def test_new_frame_reuses_mesh_pieces_and_view_change_rebuilds():
    settings = RenderSettings(straighten_enabled=True, straighten_angle=3.0, lens_manual_enabled=True, lens_manual_amount=.2)
    size = (640, 400)
    h = straighten_matrix(settings, size)
    preview, area = WarpPreview(), object()
    preview.append(Gtk.Snapshot(), area, _texture(10), settings, size, h, .5, .5, 0, 0)
    pieces = preview.draws[area][1]
    assert len(pieces) == len(preview.triangles) > 100
    times = []
    for value in range(20, 25):
        started = time.perf_counter()
        preview.append(Gtk.Snapshot(), area, _texture(value), settings, size, h, .5, .5, 0, 0)
        times.append(time.perf_counter() - started)
        assert preview.draws[area][1] is pieces  # only the texture changed
    print(f'\nmesh frame swap median {sorted(times)[2] * 1000:.1f} ms for {len(pieces)} triangles')
    preview.append(Gtk.Snapshot(), area, _texture(30), settings, size, h, .6, .6, 0, 0)
    assert preview.draws[area][1] is not pieces  # zoom changes the screen geometry
    preview.clear()
    assert not preview.draws and not preview.nodes
