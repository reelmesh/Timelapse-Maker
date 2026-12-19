"""Tool editors fit the ~352 px Inspector column (usable ~320 px) without the full window."""
from types import SimpleNamespace

import pytest

LIMIT = 340


@pytest.fixture
def gtk():
    import gi
    gi.require_version('Gtk', '4.0'); gi.require_version('Gdk', '4.0'); gi.require_version('Adw', '1')
    from gi.repository import Gdk, Gtk
    if Gdk.Display.get_default() is None:  # Gtk.init_check() returns True even without a display
        pytest.skip('requires a display')
    from pathlib import Path
    import timelapse_maker
    provider = Gtk.CssProvider()  # the app's own sizes, unscaled
    provider.load_from_path(str(Path(timelapse_maker.__file__).with_name('workspace.css')))
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                              Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    return Gtk


def owner(Gtk):
    # Constructors only keep `owner`, except Retime, which packs these shared window controls.
    return SimpleNamespace(retime_enabled=Gtk.CheckButton(label='Apply retime'),
                           retime_speed=Gtk.SpinButton.new_with_range(.1, 8, .1),
                           input_fps=Gtk.SpinButton.new_with_range(.1, 120, 1))


def natural_width(Gtk, widget):
    if widget.get_parent() is None:
        Gtk.Box(css_classes=['inspector']).append(widget)  # Inspector font size applies
    return widget.measure(Gtk.Orientation.HORIZONTAL, -1)[1]


@pytest.mark.parametrize('module, name', [
    ('pan_zoom_ui', 'PanZoomEditor'), ('straighten_ui', 'StraightenEditor'), ('warp_ui', 'WarpEditor'),
    ('lens_ui', 'LensEditor')])
def test_inspector_editor_width(gtk, module, name):
    import importlib
    editor = getattr(importlib.import_module('timelapse_maker.' + module), name)(owner(gtk))
    assert natural_width(gtk, editor) <= LIMIT


def test_retime_without_graph(gtk):
    from timelapse_maker.retime_ui import RetimeEditor
    editor = RetimeEditor(owner(gtk))
    assert editor.graph_panel.get_parent() is editor and editor.graph.get_parent() is editor.graph_panel
    assert editor.graph.get_vexpand() and 0 < editor.graph.get_size_request()[1] <= 160
    for node_control in (editor.add, editor.remove, editor.frame, editor.speed, *editor.modes.values()):
        assert node_control.is_ancestor(editor.graph_panel)   # node controls ride above the graph
    gtk.Box.remove(editor, editor.graph_panel)  # as app.py moves it; `editor.remove` is the Remove-node button
    assert natural_width(gtk, editor) <= LIMIT


def test_deflicker_controls_width(gtk):
    from timelapse_maker.deflicker_ui import DeflickerEditor
    editor = DeflickerEditor(owner(gtk))
    assert editor.graph.get_vexpand() and 0 < editor.graph.get_size_request()[1] <= 160
    assert not editor.controls.is_ancestor(editor.graph) and editor.graph.get_parent() is not None
    assert natural_width(gtk, editor.controls) <= LIMIT


def test_trim_controls_width(gtk):
    from timelapse_maker.timing_ui import TrimEditor
    editor = TrimEditor(owner(gtk))
    assert editor.controls.get_halign() == gtk.Align.START
    # Natural width is the stage's single row; the minimum is what an Inspector column can wrap it to.
    assert editor.controls.measure(gtk.Orientation.HORIZONTAL, -1)[0] <= LIMIT
