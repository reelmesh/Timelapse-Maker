"""Media · Edit · Deliver page bar over the internal workflow tabs; run in the guarded runtime."""
import pytest

from timelapse_maker.app import Gdk, GdkPixbuf, Gio, Gtk
from test_relink_ui import settle, window_for_test
from test_workspace import wait_preview


def _photos(tmp_path):
    source = tmp_path / 'photos'; source.mkdir()
    for index in range(1, 4):
        photo = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
        photo.fill(0x558877ff); photo.savev(str(source / f'A{index:03}.png'), 'png', [], [])
    return source


def _visible_tabs(window):
    return [name for name, tab in window.tabs.items() if tab.get_visible()]


def test_page_bar_drives_workflow_tabs_and_context(tmp_path, monkeypatch):
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        pages = window._page_buttons
        assert pages['Media'].get_active() and _visible_tabs(window) == ['Import', 'Sequences']
        # Before an import is confirmed, Edit is refused and the bar returns to Media.
        window._drop_folder(None, Gio.File.new_for_path(str(_photos(tmp_path))), 0, 0); wait_preview(window)
        pages['Edit'].set_active(True); settle()
        assert pages['Media'].get_active() and window.workspace.get_visible_child_name() == 'Import'
        window._confirm_import(); settle(); wait_preview(window)
        pages['Edit'].set_active(True); settle(); wait_preview(window)
        assert window.workspace.get_visible_child_name() == 'Framing'
        # Edit has the tool rail instead of Framing/Timing tabs.
        assert _visible_tabs(window) == [] and not window.page_context.get_visible()
        window.tabs['Timing'].set_active(True); settle()
        assert pages['Edit'].get_active()
        pages['Deliver'].set_active(True); settle()
        assert window.workspace.get_visible_child_name() == 'Export' and not window.page_context.get_visible()
        # Returning to Edit restores the last Edit tab; the shortcut action reaches the same buttons.
        window.activate_action('win.show-page', GLib_variant('Edit')); settle(); wait_preview(window)
        assert window.workspace.get_visible_child_name() == 'Timing' and pages['Edit'].get_active()
        window.activate_action('win.show-page', GLib_variant('Media')); settle()
        assert window.workspace.get_visible_child_name() == 'Sequences'
        # Legacy tab driving (used by tools, tests and automation) keeps the page bar in step.
        window.tabs['Export'].set_active(True); settle()
        assert pages['Deliver'].get_active()
        assert window.monitor_label.get_parent() is window.page_bar
        assert 'render-action' in window.render_button.get_css_classes()
    finally:
        window.destroy(); settle()


def GLib_variant(text):
    from timelapse_maker.app import GLib
    return GLib.Variant.new_string(text)


def test_icon_style_preference_toggles_mono_class(tmp_path):
    from timelapse_maker.preferences import DEFAULTS, update_preferences
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    update_preferences(DEFAULTS)
    window = window_for_test(full=True)
    try:
        assert not window.has_css_class('icons-mono')
        update_preferences({'icon-style': 'mono'}); settle()
        assert window.has_css_class('icons-mono')
        update_preferences({'interface-scale': 0.8}); settle()
        assert window.interface_scale.scale == pytest.approx(0.8)
    finally:
        update_preferences(DEFAULTS); settle()
        window.destroy(); settle()


def test_media_and_deliver_layout(tmp_path, monkeypatch):
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(_photos(tmp_path))), 0, 0); wait_preview(window)
        assert window.folder_tree.get_parent() is window.import_tree_slot and not window.page_context.get_visible()
        # Included cards show it with the whole card (border and background), not only the checkbox.
        cards = [item for item in window._bound_cards if item.check is not None]
        assert cards and all(item.get_child().has_css_class('selected') == item.check.get_active() for item in cards)
        cards[0].check.set_active(False); settle()
        assert not cards[0].get_child().has_css_class('selected')
        cards[0].check.set_active(True); settle()
        assert cards[0].get_child().has_css_class('selected')
        window._confirm_import(); settle(); wait_preview(window)
        window._page_buttons['Media'].set_active(True); settle(); wait_preview(window)
        assert window.workspace.get_visible_child_name() == 'Sequences'
        assert window.folder_tree.get_parent() is window.sequences_tree_slot
        assert window.details_scroll.is_ancestor(window.frame_inspector)
        # Hovering the sequence list only highlights rows; passing the pointer over it must not load a clip.
        assert not window.sequence_list.get_single_click_activate()
        # The table columns and the way back to the import selection.
        labels = [w.get_label() for w in _walk(window.sequence_list) if isinstance(w, Gtk.Label)]
        assert '3' in labels and '24 fps' in labels and '—' in labels
        assert any(' × ' in (label or '') for label in labels)  # Resolution column
        # Output mode sits centre stage in the footer; one sequence cannot be combined.
        assert window.sequence_mode.get_ancestor(Gtk.CenterBox) is not None
        assert window.order_model.get_n_items() == 1 and not window.sequence_mode.buttons['combined'].get_sensitive()
        # The viewer filmstrip scrubs: a press jumps, a drag follows the pointer.
        drag = next(c for c in _controllers(window.filmstrip) if isinstance(c, Gtk.GestureDrag))
        width = window.filmstrip.get_width()
        shown = window.preview_pixbuf
        drag.emit('drag-begin', width - 1, 5)
        # Never a dark viewer while scrubbing: the last frame stays until the new one (decoded or cached) lands.
        assert window.preview_pixbuf is not None
        wait_preview(window)
        settle()
        assert window.preview_pixbuf is not shown and window._preview_path == window._preview_frames[-1]
        assert window.preview_slider.get_value() == window.preview_slider.get_adjustment().get_upper()
        drag.emit('drag-begin', 0, 5); settle()
        assert window.preview_slider.get_value() == 0
        # The shared timeline follows Deliver (under the output preview) and comes back to Edit.
        window._page_buttons['Deliver'].set_active(True); settle()
        assert window.timeline_editor.get_parent() is window.deliver_timeline_slot
        assert window.timeline_editor.get_mapped() and window.timeline_editor.get_width() > 0
        window._page_buttons['Edit'].set_active(True); settle(); wait_preview(window)
        assert window.timeline_editor.get_parent() is window.edit_split
        window._page_buttons['Media'].set_active(True); settle(); wait_preview(window)
        window._refresh_free_space(str(tmp_path))
        assert window.free_space.get_label().startswith('Free space at destination')
        change = [w for w in _walk(window.sequences_page) if isinstance(w, Gtk.Button) and w.get_label() == 'Change selection…']
        change[0].emit('clicked'); settle()
        assert window.workspace.get_visible_child_name() == 'Import'
        assert window.render_button.is_ancestor(window.delivery_body)
    finally:
        window._stop_background_work(); window.destroy(); settle()


def _walk(widget):
    stack = [widget]
    while stack:
        current = stack.pop(); yield current
        child = current.get_first_child()
        while child: stack.append(child); child = child.get_next_sibling()


def _controllers(widget):
    controllers = widget.observe_controllers()
    return [controllers.get_item(i) for i in range(controllers.get_n_items())]

