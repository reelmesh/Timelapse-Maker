"""A new frame at an unchanged view reuses the corrected-preview mesh; guarded GTK runtime."""
from dataclasses import replace
import time

import pytest

from timelapse_maker.app import Gdk, GLib, Gtk
from timelapse_maker.engine import RenderSettings
from timelapse_maker.lens import lens_choices
from timelapse_maker.straighten import _project, inverse_matrix, straighten_matrix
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


def test_subject_tracking_uses_source_pixels_outside_crop_without_moving_the_crop():
    size = 320, 200
    settings = RenderSettings(stabilize_enabled=True, stabilize_model='similarity',
                              crop_enabled=True, crop_x=50, crop_y=40, crop_width=220, crop_height=120)
    h = straighten_matrix(settings, size)
    placement = (1., 0., 20., 0., 1., 10., 0., 0., 1.)
    preview = WarpPreview()
    snapshot = Gtk.Snapshot()
    preview.append(snapshot, object(), _gradient(), settings, size, h, 1, 1, 0, 0, placement=placement)
    pixels = _pixels(snapshot.to_node(), *size)

    def colour(x, y):
        i = 3 * (y * size[0] + x)
        return pixels[i:i+3]

    assert colour(49, 80) == colour(270, 80) == [0, 0, 0]
    for x, y in ((51, 41), (110, 130), (268, 158)):
        assert colour(x, y)[:2] == pytest.approx([(x-20) * 255 / 319, (y-10) * 255 / 199], abs=2)


@pytest.mark.parametrize('skew', [0., .00025])
def test_tracking_rotation_and_perspective_display_the_mapped_photo_on_cairo(skew):
    size = 320, 200
    settings = RenderSettings(stabilize_enabled=True, stabilize_model='perspective' if skew else 'similarity')
    projection = (1., -.1, 10., .1, 1., -16., skew, -.5*skew, 1.)
    preview = WarpPreview()
    snapshot = Gtk.Snapshot()
    preview.append(snapshot, object(), _gradient(), settings, size, straighten_matrix(settings, size),
                   1, 1, 0, 0, placement=projection)
    pixels = _pixels(snapshot.to_node(), *size)
    assert bool(preview.triangles) == bool(skew)
    for x, y in ((52, 48), (103, 158), (261, 120)):
        u, v = _project(inverse_matrix(projection), (x+.5, y+.5))
        i = 3 * (y * size[0] + x)
        assert pixels[i:i+2] == pytest.approx([(u-.5)*255/319, (v-.5)*255/199], abs=3)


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


def test_calibrated_crop_drag_reuses_projection_then_refines_the_selected_region(monkeypatch):
    """The benchmark's 4K crop on a 12 MP source should move without rebuilding its lens field or GSK paths."""
    from timelapse_maker import warp_preview
    size = 4592, 2584
    profile, = lens_choices(dict(camera_make="Panasonic", camera_model="DMC-G7",
                                 lens="Lumix G 14mm f/2.5 Asph.", focal_length_mm=14), size)
    initial = RenderSettings(lens_profile=profile, crop_enabled=True, crop_x=320, crop_y=180,
                             crop_width=3840, crop_height=2160)
    texture = _texture(110)
    preview, area = WarpPreview(), object()
    compile_lens = warp_preview.compile_lens
    calls = []

    def compile_once(settings, size):
        calls.append(settings.crop_x)
        return compile_lens(settings, size)

    monkeypatch.setattr(warp_preview, "compile_lens", compile_once)

    def show(settings, coarse=True, frame=texture, placement=None):
        scale = 720 / settings.crop_width
        preview.append(Gtk.Snapshot(), area, frame, settings, size, straighten_matrix(settings, size),
                       scale, scale, -settings.crop_x * scale, -settings.crop_y * scale,
                       coarse=coarse, placement=placement)
        return preview.nodes[area][1]

    projected = show(initial)
    paths = preview.draws[area, 10][1]
    assert projected is not None and 0 < len(paths) <= 200
    for step in range(1, 25):
        edited = replace(initial, crop_x=initial.crop_x + step * 2, crop_y=initial.crop_y + step,
                         crop_width=initial.crop_width - step * 4)
        assert show(edited) is projected
        assert preview.draws[area, 10][1] is paths
    assert calls == [initial.crop_x]
    assert show(edited, coarse=False) is not projected
    assert len(preview.draws[area, 40][1]) == len(preview.triangles) > 1000
    assert calls == [initial.crop_x, edited.crop_x]
    # The moved viewport is reusable, never a texture from another frame or motion offset.
    node = show(edited)
    shifted = show(edited, placement=(1., 1., 0.))
    assert shifted is not node
    assert show(edited, frame=_texture(140), placement=(1., 1., 0.)) is not shifted
    assert show(replace(edited, lens_distortion_strength=.6)) is not node
    preview.clear()
    assert not (preview.fields or preview.nodes or preview.geometries or preview.draws)


def test_crop_moves_over_corrected_pixels_including_both_edges():
    """Lens samples beyond the raw crop rectangle. Neither moving nor settled views may cut these taps off."""
    size = 320, 200
    texture = _gradient(*size)
    settings = RenderSettings(lens_manual_enabled=True, lens_manual_amount=.2)
    preview, area = WarpPreview(), object()
    h = straighten_matrix(settings, size)
    full = Gtk.Snapshot()
    preview.append(full, area, texture, settings, size, h, 1, 1, 0, 0)
    reference = _pixels(full.to_node(), *size)
    width, height, top = 192, 132, 34
    for left, moving in ((60, True), (77, True), (77, False)):
        crop = replace(settings, crop_enabled=True, crop_x=left, crop_y=top,
                       crop_width=width, crop_height=height)
        view = Gtk.Snapshot()
        preview.append(view, area, texture, crop, size, h, 1, 1, -left, -top, coarse=moving)
        rendered = _pixels(view.to_node(), width, height)
        for x in (1, 48, 96, 142, width - 2):
            for y in (1, height // 2, height - 2):
                actual = 3 * (y * width + x)
                expected = 3 * ((top + y) * size[0] + left + x)
                # Smooth red/green ramps bound projection errors without depending on the blue checker phase.
                assert rendered[actual:actual + 2] == pytest.approx(reference[expected:expected + 2], abs=4)


@pytest.mark.parametrize("strength", [.0065, -.0065])
def test_shallow_radial_preview_keeps_the_crop_within_the_screen_error_budget(strength):
    from math import dist
    from types import SimpleNamespace
    from timelapse_maker.lens import compile_lens
    size = 4592, 2584
    lens = RenderSettings(lens_manual_enabled=True, lens_manual_amount=strength, crop_enabled=True,
                          crop_x=220, crop_y=102, crop_width=3840, crop_height=2160)
    field = compile_lens(lens, size)
    cache, texture, area = WarpPreview(), _texture(40), object()
    boxes = []
    screen = SimpleNamespace(append_texture=lambda _, rect: boxes.append(rect), push_clip=lambda _: None,
                             pop=lambda: None)
    cache.append(screen, area, texture, lens, size, straighten_matrix(lens, size),
                 .1, .1, -22, -10.2, coarse=True)
    box, = boxes
    assert not cache.triangles
    for ix in range(17):
        for iy in range(17):
            x, y = size[0] * ix / 16, size[1] * iy / 16
            u, v = field.map_point(x, y)
            actual = (box.get_x() + u * box.get_width() / size[0], box.get_y() + v * box.get_height() / size[1])
            assert dist(actual, (x * .1 - 22, y * .1 - 10.2)) <= .65
    for scale, moving in ((.1, False), (.5, True)):
        cache.append(Gtk.Snapshot(), area, texture, lens, size, straighten_matrix(lens, size),
                     scale, scale, 0, 0, coarse=moving)
        assert cache.triangles


def _check_mesh(cache, field, scale, tolerance):
    from math import dist
    for vertices, transform in cache.triangles:
        inverse = inverse_matrix((*transform, 0., 0., 1.))
        centre = tuple(sum(axis) / 3 for axis in zip(*vertices))
        assert dist(_project(inverse, centre), field.map_point(*centre)) * scale <= tolerance
        for a, b in zip(vertices, vertices[1:] + vertices[:1]):
            x, y = ((v + u)/2 for v, u in zip(a, b))
            assert dist(_project(inverse, (x, y)), field.map_point(x, y)) * scale <= tolerance


def test_mild_lens_uses_display_scale_without_losing_sample_placement():
    from timelapse_maker.lens import compile_lens
    size = 4592, 2584
    lens = RenderSettings(lens_manual_enabled=True, lens_manual_amount=.0065)
    field = compile_lens(lens, size)
    cache, texture, area = WarpPreview(), _texture(40), object()
    counts = []
    for scale, moving, tolerance in ((.1, True, .65), (.2, True, .65), (.1, False, .1), (2., False, .1)):
        cache.append(Gtk.Snapshot(), area, texture, lens, size, straighten_matrix(lens, size),
                     scale, scale, 0, 0, coarse=moving)
        counts.append(len(cache.triangles))
        _check_mesh(cache, field, scale, tolerance)
    assert 0 == counts[0] < counts[1] < counts[2] < counts[3] <= 40 * 23 * 2


@pytest.mark.parametrize('strength,device_scale', [(.0135, 1), (-.0135, 2)])
def test_radial_zoom_spends_only_spare_triangles_at_rest(strength, device_scale):
    from timelapse_maker.lens import compile_lens
    from timelapse_maker.warp_preview import _lens_columns, _mesh_rows

    size = 4592, 2584
    lens = RenderSettings(lens_manual_enabled=True, lens_manual_amount=strength)
    field = compile_lens(lens, size)
    area = type('Viewer', (), {'get_scale_factor': lambda self: device_scale})()
    cache, texture, h = WarpPreview(), _texture(40), straighten_matrix(lens, size)
    scale = 2 / device_scale
    cache.append(Gtk.Snapshot(), area, texture, lens, size, h, scale, scale, 0, 0, coarse=True)
    assert 0 < len(cache.triangles) <= 200
    cache.append(Gtk.Snapshot(), area, texture, lens, size, h, scale, scale, 0, 0)
    assert 40 * 23 * 2 < len(cache.triangles) <= 3200
    _check_mesh(cache, field, 2., .1)
    assert _lens_columns(field, (0, 0, *size), 1., False) <= 40
    for width, height in ((2550, 2550), (2450, 2584), (4592, 358)):
        cols = _lens_columns(field, (0, 0, width, height), 8., False)
        assert 2 * cols * _mesh_rows(cols, width, height) <= 3200
