import pytest
from timelapse_maker.app import Gdk, GdkPixbuf, GLib, Gtk
from timelapse_maker import palette
from timelapse_maker.trim_view import Pane, TrimView
from test_relink_ui import settle

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK runtime')


def solid(rgb, width=160, height=90):
    return Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(bytes(rgb) * width * height), width * 3)


def render(panes, path, width=800, height=400, mode='Roll'):
    view = TrimView(); view.set_mode(mode); view.set_panes(panes)
    window = Gtk.Window(default_width=width, default_height=height); window.set_child(view); window.present()
    try:
        for _ in range(40):
            settle()
            if view.get_mapped() and view.get_width() > 0 and view.get_height() > 0: break
        settle()  # one more frame: a just-mapped widget may not have drawn yet
        shot = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(view).snapshot(shot, view.get_width(), view.get_height())
        assert window.get_renderer().render_texture(shot.to_node(), None).save_to_png(str(path))
        return view, view.frame_rects(view.get_width(), view.get_height()), GdkPixbuf.Pixbuf.new_from_file(str(path))
    finally:
        window.destroy(); settle()


def rgb(image, x, y):
    index = round(y) * image.get_rowstride() + round(x) * image.get_n_channels()
    return tuple(image.get_pixels()[index:index + 3])


def close(actual, expected, tolerance=6):
    return max(abs(a - b) for a, b in zip(actual, expected)) <= tolerance


def centre(rect):
    x, y, w, h = rect
    return x + w / 2, y + h / 2


def to8(colour):
    return tuple(round(c * 255) for c in colour)


def test_two_panes_moving_border_and_placeholder(tmp_path):
    red, blue = (220, 30, 30), (30, 30, 220)
    panes = [Pane('Outgoing · out', 'Frame 124 · 00:00:05:04', solid(red), moving=True),
             Pane('Incoming · in', 'Frame 131 · 00:00:05:11', solid(blue))]
    view, rects, image = render(panes, tmp_path / 'two.png')
    assert close(rgb(image, *centre(rects[0])), red) and close(rgb(image, *centre(rects[1])), blue)
    assert rects[0][3] == rects[1][3] and rects[0][0] + rects[0][2] < rects[1][0]
    x, y, w, h = rects[0]
    assert close(rgb(image, x - 1, y + h / 2), to8(palette.SELECTION))
    assert view.accessible_label == 'Trim view: Roll, outgoing frame 124, incoming frame 131'

    panes[1] = Pane('Incoming · in', 'Frame 131', None)
    _, rects, image = render(panes, tmp_path / 'loading.png')
    placeholder = rgb(image, rects[1][0] + 4, rects[1][1] + 4)
    assert close(placeholder, to8(palette.PANEL)) and not close(placeholder, blue, 60)


def test_four_panes_fit_small_viewer_and_mode_label(tmp_path):
    colours = [(220, 30, 30), (30, 220, 30), (30, 30, 220), (220, 220, 30)]
    panes = [Pane(f'Pane {i}', f'Frame {i}', solid(c), moving=i == 1) for i, c in enumerate(colours)]
    view, rects, image = render(panes, tmp_path / 'four.png', width=600, height=300, mode='Slip')
    for rect, colour in zip(rects, colours):
        assert rect[2] > 20 and close(rgb(image, *centre(rect)), colour)
    assert all(a[0] + a[2] < b[0] for a, b in zip(rects, rects[1:])) and rects[-1][0] + rects[-1][2] <= 600
    assert view.accessible_label.startswith('Trim view: Slip, pane 0 frame 0')
    view.set_mode('Slide')
    assert view.accessible_label.startswith('Trim view: Slide,')
