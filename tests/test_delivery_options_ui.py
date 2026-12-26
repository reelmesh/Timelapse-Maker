"""Guarded GTK control switching, history and compact layout."""
import pytest


def test_encoder_changes_preserve_compatible_settings_and_history(tmp_path, monkeypatch):
    from timelapse_maker import app
    from test_relink_ui import window_for_test, settle
    from test_m3_viewer import snapshot
    if app.Gdk.Display.get_default() is None:
        pytest.skip('requires guarded Wayland')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    try:
        window.tabs['Export'].set_active(True)
        settle()
        controls = window.delivery_options.controls
        controls['enc_profile'].set_active_id('main')
        controls['rate_control'].set_active_id('bitrate')
        controls['bitrate_kbps'].set_value(2400)
        controls['sharpen'].set_value(10)
        settle()
        settings = window._settings()
        assert settings.enc_profile == 'main' and settings.bitrate_kbps == 2400
        assert settings.sharpen == 10 and not window.crf.get_sensitive()
        window.format_choice.set_active_id('webm')
        settle()
        assert window._settings().enc_profile == ''
        assert window._settings().bitrate_kbps == 2400
        assert window.delivery_options.rows['two_pass'].get_visible()
        controls['two_pass'].set_active(True)
        settle()
        assert window.history.current.settings.two_pass
        window._apply_project(window.history.undo())
        settle()
        assert not window._settings().two_pass
        window._apply_project(window.history.redo())
        settle()
        assert window._settings().two_pass
        window.format_choice.set_active_id('mov')
        settle()
        assert window._settings().rate_control == 'quality'
        assert not window._settings().two_pass
        assert window._settings().sharpen == 10
        assert not window.delivery_options.rows['two_pass'].get_visible()
        controls['metadata_mode'].set_active_id('custom')
        controls['metadata_comment'].set_text('Dawn · Camera 1')
        controls['metadata_comment'].emit('activate')
        settle()
        assert window.history.current.settings.metadata_comment == 'Dawn · Camera 1'
        assert window.history.current.settings.metadata_mode == 'custom'
        window.set_default_size(1024, 720)
        panel = window.delivery_options
        window.advanced_encoding.set_expanded(True)
        settle()
        controls['metadata_comment'].grab_focus()
        settle()
        assert panel.rows['metadata_comment'].get_visible()
        assert panel.rows['sharpen'].get_first_child().get_label() == 'Sharpen (%)'
        assert 'public comment' in panel.note.get_label()
        snapshot(window, tmp_path / 'advanced-delivery-compact.png')
        assert panel.get_mapped() and panel.get_width() > 0
        assert 'hardware AV1' in panel.details.get_label()
        assert 'second pass' in panel.details.get_label()
    finally:
        window._stop_background_work()
        window.destroy()
        settle()


def test_long_profile_choices_focus_selection_scroll_and_return_on_escape():
    from timelapse_maker.app import Gdk, Gtk
    from timelapse_maker.export_ui import Choice
    from test_relink_ui import settle
    if Gdk.Display.get_default() is None:
        pytest.skip('requires guarded Wayland')
    window = Gtk.Window(default_width=320, default_height=420)
    choice = Choice({str(i): f'Profile {i}' for i in range(26)})
    choice.set_active_id('22')
    window.set_child(choice)
    try:
        window.present()
        settle()
        choice.popup()
        settle()
        scroll = choice.menu.get_child()
        assert isinstance(scroll, Gtk.ScrolledWindow)
        assert choice.buttons['22'].has_focus()
        assert 0 < scroll.get_height() < scroll.get_vadjustment().get_upper()
        assert choice._navigate(None, Gdk.KEY_Home, 0, 0)
        assert choice.buttons['0'].has_focus()
        assert choice._navigate(None, Gdk.KEY_Down, 0, 0)
        assert choice.buttons['1'].has_focus()
        assert choice._navigate(None, Gdk.KEY_End, 0, 0)
        assert choice.buttons['25'].has_focus()
        assert choice._navigate(None, Gdk.KEY_Escape, 0, 0)
        settle()
        assert choice.get_active_id() == '22' and not choice.menu.get_visible()
        assert window.get_focus() == choice or window.get_focus().is_ancestor(choice)
        choice.popup()
        settle()
        choice.buttons['25'].emit('clicked')
        settle()
        assert choice.get_active_id() == '25' and not choice.menu.get_visible()
        assert window.get_focus() == choice or window.get_focus().is_ancestor(choice)
        choice.set_choices({'25': 'Main', '26': 'Alternative'})
        assert isinstance(choice.menu.get_child(), Gtk.Box)
    finally:
        window.destroy()
        settle()
