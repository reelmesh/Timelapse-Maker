from types import SimpleNamespace

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0"); gi.require_version("Gdk", "4.0")
from gi.repository import Gdk  # noqa: E402

from timelapse_maker.straighten_ui import StraightenEditor  # noqa: E402


def _event(kind):
    return SimpleNamespace(get_event_type=lambda: kind)


@pytest.mark.parametrize("current", [None, Gdk.EventType.BUTTON_PRESS, Gdk.EventType.BUTTON_RELEASE])
def test_rotation_event_survives_missing_event_argument(current):
    calls = []
    editor = SimpleNamespace(begin_rotation=lambda: calls.append("begin"), end_rotation=lambda: calls.append("end"))
    controller = SimpleNamespace(get_current_event=lambda: None if current is None else _event(current))
    assert StraightenEditor.rotation_event(editor, controller, None) is False
    assert calls == {None: [], Gdk.EventType.BUTTON_PRESS: ["begin"], Gdk.EventType.BUTTON_RELEASE: ["end"]}[current]


def test_invalid_drag_reports_once_on_release(monkeypatch):
    import timelapse_maker.straighten_ui as module
    from timelapse_maker.engine import RenderSettings
    from timelapse_maker.project import Straighten
    toasts = []
    owner = SimpleNamespace(play_button=SimpleNamespace(set_active=lambda value: None), _settings=RenderSettings,
                            _preview_size=(96, 64), _toast=toasts.append, _commit_project_from_ui=lambda: None,
                            _redraw_viewers=lambda: None, _straighten=Straighten.of(RenderSettings()))
    monkeypatch.setattr(module, 'validate_straighten', lambda *a: (_ for _ in ()).throw(ValueError('pole')))
    editor = SimpleNamespace(owner=owner, sync=lambda: None, _drag_error=None,
                             _drag=('a', 1, (10., 10., 20., 10.), (20., 10.), 1., (0, 0, 96, 64), owner._straighten))
    editor.apply = lambda *a, **k: StraightenEditor.apply(editor, *a, **k)
    editor.move = lambda *a: StraightenEditor.move(editor, *a)
    for step in range(30): editor.move(step, step)
    assert toasts == []
    StraightenEditor.end(editor, 31, 31)
    assert toasts == ['pole']


def test_toast_shows_only_the_latest_message():
    gi.require_version('Adw', '1')
    from timelapse_maker.app import MainWindow
    added = []
    window = SimpleNamespace(toast_overlay=SimpleNamespace(add_toast=added.append))
    for message in ('pole', 'pole', 'pole', 'other'):
        MainWindow._toast(window, message)
    assert [toast.get_title() for toast in added] == ['pole', 'other']

