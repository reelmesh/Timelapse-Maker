"""Window opens at 1920 × 1080 (maximized where that cannot fit) and remembers being maximized."""
import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from timelapse_maker.app import WINDOW_HEIGHT, WINDOW_WIDTH, Gdk, _open_size, _opens_maximized


def test_open_size_rule():
    assert (WINDOW_WIDTH, WINDOW_HEIGHT) == (1920, 1080)
    assert _opens_maximized(True, (3840, 2160))           # remembered
    assert not _opens_maximized(False, (2560, 1440))      # room for a 1080p window
    assert _opens_maximized(False, (1920, 1080))          # no room once panels are counted
    assert _opens_maximized(False, (1366, 768))
    assert not _opens_maximized(False, None)              # no monitor information: plain default size
    assert _open_size(None, (3840, 2160)) == (1920, 1080)       # first start
    assert _open_size((2400, 1300), (3840, 2160)) == (2400, 1300)  # remembered
    assert _open_size((1200, 700), (3840, 2160)) == (1920, 1080)   # never under 1080p
    assert _open_size((5000, 3000), (2560, 1440)) == (2560, 1440)  # never over the monitor


def test_maximized_state_is_saved_on_close_and_restored(monkeypatch):
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    import timelapse_maker.app as app
    from uuid import uuid4
    from test_relink_ui import settle
    monkeypatch.setattr(app, '_monitor_size', lambda: (3840, 2160))  # a monitor with room to spare

    def open_window():
        application = app.Adw.Application(application_id='org.example.WindowState.t' + uuid4().hex,
                                          flags=app.Gio.ApplicationFlags.NON_UNIQUE)
        application.register(None)
        window = app.MainWindow(application); window.present(); settle()
        return window

    window = open_window()
    store = window.settings_store
    if store is None or not store.props.settings_schema.has_key('window-maximized'):
        pytest.skip('staged schema lacks window-maximized')
    try:
        window.set_default_size(2200, 1250); settle()
        window.maximize(); settle()
        window._remember_window_state()
        assert store.get_boolean('window-maximized')
        assert (store.get_int('window-width'), store.get_int('window-height')) == (2200, 1250)  # unmaximized size
    finally:
        window._stop_background_work(); window.destroy(); settle()
    window = open_window()
    try:
        assert window.is_maximized()  # restored from the last close
        assert window.get_default_size() == (2200, 1250)  # and it unmaximizes to the remembered size
        window.unmaximize(); settle()
        window._remember_window_state()
        assert not store.get_boolean('window-maximized')
    finally:
        for key in ('window-maximized', 'window-width', 'window-height'): store.reset(key)
        window._stop_background_work(); window.destroy(); settle()
