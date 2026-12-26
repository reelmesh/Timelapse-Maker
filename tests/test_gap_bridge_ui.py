"""Join takes is opt-in. The new folder and project edit have distinct lifetimes."""
import json
import threading

import pytest

from timelapse_maker.app import Gdk, GdkPixbuf, Gio, _ScanRequest
from timelapse_maker.project import SequenceRef, load_project
from test_m3_viewer import snapshot, until
from test_relink_ui import window_for_test, settle
from test_workspace import wait_io, wait_preview, confirm_import

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires GTK')


@pytest.fixture
def takes(tmp_path, monkeypatch):
    folder = tmp_path / 'originals'
    folder.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for n in (1, 2, 4, 5):
        image.fill(0x003080ff + n * 0x20000000)
        image.savev(str(folder / f'CAM{n:04}.png'), 'png', [], [])
    before = {p: p.read_bytes() for p in folder.iterdir()}
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache' / 'preview')
    try:
        window.set_default_size(1024, 720)
        window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0)
        wait_preview(window)
        window.import_selection.select_all()
        confirm_import(window, framing=False)
        until(lambda: window.bridge_button.get_mapped())
        window.bridge_button.emit('clicked')
        settle()
        dialog = window._bridge_dialog
        assert dialog.pairs[0].missing == 1
        dialog.parent = tmp_path
        dialog.folder.set_label(str(tmp_path))
        yield window, dialog
        assert {p: p.read_bytes() for p in folder.iterdir()} == before
    finally:
        window._stop_background_work()
        window.destroy()
        settle()


def review(dialog):
    dialog.inspect.emit('clicked')
    until(lambda: dialog.event is None)
    assert dialog.plan is not None, dialog.note.get_text()
    assert dialog.create.get_visible() and not dialog.plan.destination.exists()
    return dialog.plan


def test_join_creates_an_excluded_take_and_undo_preserves_copies(takes, tmp_path):
    w, dialog = takes
    before, revision = w.history.current, w.history.revision
    dialog.method.set_selected(3)
    snapshot(w, tmp_path / 'join-setup.png')
    plan = review(dialog)
    assert plan.method == 'blend' and plan.frames == 5
    settle()
    snapshot(w, tmp_path / 'join-review.png')
    dialog.create.emit('clicked')
    wait_io(w)
    assert plan.destination.is_dir(), dialog.note.get_text()
    until(lambda: w._bridge_dialog is None)
    assert w.history.revision == revision + 1 and w.tabs['Import'].get_active()
    ref = SequenceRef.of(w.sequences[-1])
    assert w.history.current.excluded_sequences == (ref,)
    assert w.history.current.selected_sequences == before.selected_sequences
    assert w.history.current.settings_for(ref).gap_repairs == ((2, 'blend', 1, 3),)
    assert not w.import_selection.is_selected(w._sequence_indices[ref])
    mapping = json.loads((plan.destination / 'bridge.json').read_text())
    assert mapping['mapping'][2]['decision'] == 'blend'
    w._undo_project()
    wait_io(w)
    assert w.history.current == before and len(w.sequences) == 2 and plan.destination.is_dir()
    w._redo_project()
    wait_io(w)
    w.import_selection.select_item(w._sequence_indices[ref], False)
    confirm_import(w)
    assert ref in w.history.current.selected_sequences
    path = tmp_path / 'joined.tlmaker'
    w._write_project(path)
    wait_io(w)
    w._request_scan(_ScanRequest('open', path=path))
    wait_preview(w)
    assert w.history.current == load_project(path)
    assert ref in w.history.current.selected_sequences and w.history.current.settings_for(ref).gap_repairs


def test_join_review_rejects_stale_requests_and_stops_before_publication(takes, tmp_path, monkeypatch):
    from timelapse_maker import gap_bridge
    w, dialog = takes
    dialog.name.set_text('..')
    dialog.inspect.emit('clicked')
    assert dialog.note.get_visible() and dialog.event is None
    dialog.name.set_text('New take')
    dialog.inspect.emit('clicked')
    dialog.stop.emit('clicked')
    settle()
    assert dialog.plan is dialog.event is None
    plan = review(dialog)
    w.history.commit(w.history.current.with_markers(w.active_ref, (0,)))
    dialog.create.emit('clicked')
    assert not plan.destination.exists() and 'changed' in dialog.note.get_text()
    original = w.history.current
    plan = review(dialog)
    entered, finish = threading.Event(), threading.Event()
    copy = gap_bridge._copy_verified
    def pause(*args, **kwargs):
        entered.set()
        assert finish.wait(5)
        return copy(*args, **kwargs)
    monkeypatch.setattr(gap_bridge, '_copy_verified', pause)
    dialog.create.emit('clicked')
    try:
        until(lambda: entered.is_set() or not dialog.writing)
        assert entered.is_set(), dialog.note.get_text()
        dialog.stop.emit('clicked')
    finally:
        finish.set()
    wait_io(w)
    assert not plan.destination.exists() and w.history.current == original
    assert dialog.plan is None and not dialog.writing and dialog.note.get_visible()
    assert not list(tmp_path.glob('.timelapse-bridge-*'))
