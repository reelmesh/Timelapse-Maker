"""Opt-in installed GTK presentation smoke check; primary guarded queue only."""
import hashlib
import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_INSTALLED_CHECK'),
                               reason='installed qualification only')


def _verify_payload(package):
    from timelapse_maker import native

    assert package.is_relative_to('/app/')
    assert Path(native.__file__).resolve().parent == package
    root = Path(__file__).resolve().parents[1]
    source = root / 'timelapse_maker'
    assert source.resolve() != package
    record = Path(os.environ.get('PTM_UI_EVIDENCE', root / 'benchmarks/engine/pipeline-validation-2026-12-26.json'))
    assert record.is_absolute() and record.is_file(), 'Supply the frozen pipeline validation manifest'
    evidence = json.loads(record.read_text())
    hashes = evidence['source_sha256']
    modules = {path.name for path in source.glob('*.py')}
    assert {'app.py', 'pan_zoom_ui.py', 'straighten_ui.py', 'warp_ui.py', 'lens_ui.py'} <= modules
    assert {path.name for path in package.glob('*.py')} == modules
    required = modules | {'workspace.css'}
    assert required <= hashes.keys(), required - hashes.keys()
    for name, digest in hashes.items():
        assert not Path(name).is_absolute() and '..' not in Path(name).parts, name
        path = (package / name).resolve(strict=True)
        assert path.is_relative_to(package), name
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, name
        if name in required:
            assert hashlib.sha256((source / name).read_bytes()).hexdigest() == digest, name
    renderer = Path('/app/bin/timelapse-render')
    assert native.native_executable() == renderer == renderer.resolve(strict=True)
    with renderer.open('rb') as binary:
        assert hashlib.file_digest(binary, 'sha256').hexdigest() == evidence['renderer_sha256']


def _bounds(widget, parent, *, scrolls=False):
    valid, rect = widget.compute_bounds(parent)
    assert valid and widget.get_mapped() and rect.get_width() > 0 and rect.get_height() > 0, widget
    left, top = rect.get_x(), rect.get_y()
    right, bottom = left + rect.get_width(), top + rect.get_height()
    assert 0 <= left < right <= parent.get_width(), (widget, left, right, parent.get_width())
    if not scrolls:
        assert 0 <= top < bottom <= parent.get_height(), (widget, top, bottom, parent.get_height())
    return left, top, right, bottom


def _exercise_layout(tmp_path, monkeypatch):
    import timelapse_maker.app as app
    from test_m3_viewer import image_sequence, snapshot, until
    from test_relink_ui import settle, window_for_test
    from test_workspace import confirm_import, wait_preview

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'preferences'))
    source = image_sequence(tmp_path)
    photo = source / 'A001.png'
    original = hashlib.sha256(photo.read_bytes()).digest()
    window = window_for_test(full=True)
    settings = window.settings_store
    remembered = {key: settings.get_user_value(key)
                  for key in ('last-input-folder', 'last-output-folder') if settings is not None}
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        window._drop_folder(None, app.Gio.File.new_for_path(str(source)), 0, 0)
        wait_preview(window)
        confirm_import(window, framing=False)
        reference, = window.history.current.selected_sequences

        def check_photo():
            until(lambda: window._shown_path == window._preview_path == photo)
            assert window.preview_pixbuf is not None and not window._still_error
            assert window._preview_size == (1800, 1200)
            assert window.active_ref == reference and window._preview_index == 0
            assert window.history.current.selected_sequences == (reference,)

        def visit(page, workspace):
            revision = window.history.revision
            window._page_buttons[page].set_active(True)
            wait_preview(window)
            settle()
            assert window.workspace.get_visible_child_name() == workspace
            assert window._page_buttons[page].get_active()
            check_photo()
            # Arming a correction may edit the project. Changing pages alone must not.
            assert window.history.revision == revision

        for size, width, height in (('normal', 1440, 960), ('compact', 1180, 760)):
            window.set_default_size(width, height)
            visit('Media', 'Sequences')
            assert (window.get_width(), window.get_height()) == (width, height)
            toolbar = [button for button, _, _ in window._toolbar_buttons]
            assert all(button.get_valign() == app.Gtk.Align.CENTER for button in toolbar)
            # The visible page buttons fill the bottom bar. The old internal Export tab is hidden.
            for button in [*toolbar, *window._page_buttons.values()]:
                _bounds(button, window)
                parent = button.get_parent()
                _, top, _, bottom = _bounds(button, parent)
                assert abs((top + bottom - parent.get_height()) / 2) <= 1, button
            _bounds(window.frame_inspector, window)
            bottom = 0
            for value in window.detail_values:
                _, top, _, new_bottom = _bounds(value, window.details_scroll)
                assert top >= bottom and value.get_text() not in ('', '—')
                bottom = new_bottom
            snapshot(window, tmp_path / f'installed-ui-polish-{size}-media.png')
            visit('Edit', 'Framing')
            for tool in ('crop', 'pan_zoom', 'straighten', 'warp', 'lens'):
                assert window._rail_tool(tool)
                row = window.inspector.rows[tool]
                until(row.revealer.get_child_revealed)
                settle()
                check_photo()
                panel = window.crop_panel if tool == 'crop' else getattr(window, tool + '_editor')
                assert row.expanded and window.inspector.active == tool and window.tool_rail.buttons[tool].get_active()
                _bounds(row.header, window.inspector._scroller)
                _, top, _, bottom = _bounds(panel, window.inspector._scroller, scrolls=True)
                assert top < window.inspector._scroller.get_height() and bottom > 0
                _bounds(window.timeline_editor, window)
                assert (window.get_width(), window.get_height()) == (width, height)
                snapshot(window, tmp_path / f'installed-ui-polish-{size}-{tool}.png')
            visit('Deliver', 'Export')
            assert (window.get_width(), window.get_height()) == (width, height)
            _bounds(window.delivery_left, window)
            _, _, settings_right, _ = _bounds(window.delivery_settings, window, scrolls=True)
            preview_left, _, preview_right, preview_bottom = _bounds(window.export_preview, window)
            queue_left, _, _, _ = _bounds(window.planned_files, window)
            assert settings_right <= preview_left < preview_right <= queue_left
            for button in (window.render_button, window.enqueue_button, window.export_cancel):
                _bounds(button, window)
            _, top, _, _ = _bounds(window.timeline_editor, window)
            assert top >= preview_bottom and window.timeline_editor.area.get_mapped()
            snapshot(window, tmp_path / f'installed-ui-polish-{size}-export.png')
        assert hashlib.sha256(photo.read_bytes()).digest() == original
    finally:
        window._stop_background_work(); window.destroy(); settle()
        for key, value in remembered.items():
            if value is None: settings.reset(key)
            else: settings.set_value(key, value)
        if settings is not None:
            settings.apply()
        app.Gio.Settings.sync()


def test_installed_ui_polish_layout(tmp_path, monkeypatch):
    import timelapse_maker.app as app
    _verify_payload(Path(app.__file__).resolve().parent)
    assert not os.environ.get('GSETTINGS_SCHEMA_DIR')
    assert app.Gdk.Display.get_default() is not None
    _exercise_layout(tmp_path, monkeypatch)
