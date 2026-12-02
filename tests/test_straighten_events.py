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
