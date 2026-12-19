"""A tool's progress bar in the real window's CSS draws its blue fill over the grey trough, in proportion."""
import pytest
from gi.repository import GdkPixbuf

from timelapse_maker.app import Gdk, Gtk
from test_relink_ui import settle, window_for_test

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK runtime')


def _fill_end(bar, png):
    """Last blue column on the trough row (the bottom of the bar, under its text)."""
    capture = Gtk.Snapshot()
    Gtk.WidgetPaintable.new(bar).snapshot(capture, bar.get_width(), bar.get_height())
    assert bar.get_native().get_renderer().render_texture(capture.to_node(), None).save_to_png(str(png))
    pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(png))
    pixels, n, stride, y = pixbuf.get_pixels(), pixbuf.get_n_channels(), pixbuf.get_rowstride(), pixbuf.get_height() - 3
    blue = [x for x in range(pixbuf.get_width()) if pixels[y * stride + x * n + 2] > 180]   # @selection #8fb6e3
    return max(blue) if blue else None


def test_stabilize_progress_bar_fill_follows_the_fraction(tmp_path):
    window = window_for_test(full=True)
    try:
        window.set_default_size(1600, 1000); window.present(); settle()
        window._select_edit_tool('stabilize'); settle()
        bar = window.stabilize_editor.progress
        for done in (13, 60):
            window.stabilize_editor.set_status('Analyzing camera motion…', done, 115); settle()
            assert bar.get_mapped() and bar.get_width() > 100
            end = _fill_end(bar, tmp_path / f'{done}.png')
            assert end is not None and end == pytest.approx(bar.get_width() * done / 115, abs=6)
    finally:
        window._stop_background_work(); window.destroy(); settle()
