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
    pieces = preview.draws[area, 40][1]
    assert len(pieces) == len(preview.triangles) > 100
    times = []
    for value in range(20, 25):
        started = time.perf_counter()
        preview.append(Gtk.Snapshot(), area, _texture(value), settings, size, h, .5, .5, 0, 0)
        times.append(time.perf_counter() - started)
        assert preview.draws[area, 40][1] is pieces  # only the texture changed
    print(f'\nmesh frame swap median {sorted(times)[2] * 1000:.1f} ms for {len(pieces)} triangles')
    preview.append(Gtk.Snapshot(), area, _texture(30), settings, size, h, .6, .6, 0, 0)
    assert preview.draws[area, 40][1] is not pieces  # zoom changes the screen geometry
    preview.clear()
    assert not preview.draws and not preview.nodes


def _gradient(width=320, height=200):
    data = bytes(v for y in range(height) for x in range(width)
                 for v in (x * 255 // (width - 1), y * 255 // (height - 1), (x // 16 + y // 16) % 2 * 200))
    return Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(data), width * 3)


def _pixels(node, width, height):
    from gi.repository import Graphene, Gsk
    renderer = Gsk.CairoRenderer.new()
    renderer.realize_for_display(Gdk.Display.get_default())
    try:
        texture = renderer.render_texture(node, Graphene.Rect().init(0, 0, width, height))
    finally:
        renderer.unrealize()
    downloader = Gdk.TextureDownloader.new(texture)
    downloader.set_format(Gdk.MemoryFormat.R8G8B8)
    data, stride = downloader.download_bytes()
    data = data.get_data()
    return [data[y * stride + x] for y in range(height) for x in range(width * 3)]


def test_affine_stage_is_one_texture_matching_the_mesh():
    """Stabilize, Level and Crop without Lens or Warp: one exact transformed texture instead of 3,200 triangles."""
    settings = RenderSettings(straighten_enabled=True, straighten_angle=3.0, stabilize_enabled=True)
    size, placement = (320, 200), (1.06, -7.5, -4.25)   # a Stabilize shift with its fill zoom
    h = straighten_matrix(settings, size)
    flat = WarpPreview()
    snapshot = Gtk.Snapshot()
    flat.append(snapshot, object(), _gradient(), settings, size, h, 1, 1, 0, 0, placement=placement)
    assert flat.triangles == () and not flat.draws   # no mesh built
    mesh = WarpPreview()
    mesh.append(Gtk.Snapshot(), object(), _gradient(), settings, size, h, 1, 1, 0, 0, placement=placement)
    mesh.fields = {k: (*v[:3], False) for k, v in mesh.fields.items()}   # force the reference mesh
    reference = Gtk.Snapshot()
    mesh.append(reference, object(), _gradient(), settings, size, h, 1, 1, 0, 0, placement=placement)
    assert len(mesh.triangles) > 1000
    a, b = _pixels(snapshot.to_node(), *size), _pixels(reference.to_node(), *size)
    inner = [abs(p - q) for i, (p, q) in enumerate(zip(a, b)) if 6 <= (i // 3) % 320 < 314 and 6 <= i // 960 < 194]
    assert sum(inner) / len(inner) < 2, sum(inner) / len(inner)


def test_uncovered_clamped_border_and_lens_keep_the_mesh_coarse_while_moving():
    lens = RenderSettings(straighten_enabled=True, straighten_angle=3.0, lens_manual_enabled=True, lens_manual_amount=.2)
    size = (640, 400)
    h = straighten_matrix(lens, size)
    preview, area = WarpPreview(), object()
    preview.append(Gtk.Snapshot(), area, _texture(10), lens, size, h, .5, .5, 0, 0, coarse=True)
    coarse = preview.triangles
    assert 0 < len(coarse) <= 200
    preview.append(Gtk.Snapshot(), area, _texture(11), lens, size, h, .5, .5, 0, 0)
    assert len(preview.triangles) > 1000   # at rest: the full mesh
    pieces = preview.draws[area, 10][1]
    preview.append(Gtk.Snapshot(), area, _texture(12), lens, size, h, .5, .5, 0, 0, coarse=True)
    assert preview.triangles is coarse and preview.draws[area, 10][1] is pieces   # both densities stay cached
    # Stabilize without fill zoom uncovers an edge: Level's clamped border still needs the mesh.
    shifted = RenderSettings(stabilize_enabled=True)
    identity = straighten_matrix(shifted, size)
    preview.append(Gtk.Snapshot(), area, _texture(13), shifted, size, identity, .5, .5, 0, 0, placement=(1., 20., 0.))
    assert preview.triangles
    preview.append(Gtk.Snapshot(), area, _texture(14), shifted, size, identity, .5, .5, 0, 0, placement=(1.2, -20., -10.))
    assert preview.triangles == ()   # zoomed enough to cover: exact single texture again
