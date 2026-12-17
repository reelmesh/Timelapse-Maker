"""Actual GTK relink review; primary runs these in the guarded UI environment."""
from copy import deepcopy
import time
from uuid import uuid4

import pytest

from timelapse_maker.app import Adw, Gdk, Gio, GLib, Gtk
from timelapse_maker.relink_ui import present_relink_review

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires a GTK display')


def report():
    def candidate(directory, status='complete', matched=3):
        return {'directory': directory, 'status': status, 'matched': matched, 'expected': 3,
                'missing': ['A003.png'] if status == 'partial' else [], 'mismatched': [], 'sample_mismatch': []}
    def clip(identifier, status, candidates):
        return {'clip_id': identifier, 'reference': {'directory': '/old/studio', 'prefix': identifier,
                'suffix': '.png', 'first_number': 1, 'digits': 3}, 'status': status, 'candidates': candidates}
    return {'old_path': '/old/studio', 'new_path': '/archive/studio', 'token': 'fixture', 'clips': [
        clip('A', 'complete', [candidate('/archive/studio/day-one')]),
        clip('B', 'partial', [candidate('/archive/studio/day-two', 'partial', 2)]),
        clip('C', 'ambiguous', [candidate('/archive/studio/copy-one'), candidate('/archive/studio/copy-two')]),
        clip('D', 'unverified', [candidate('/archive/studio/legacy', 'unverified', 0)]),
        clip('E', 'missing', []),
    ]}


def settle():
    deadline = time.monotonic() + .25
    while time.monotonic() < deadline:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(.005)


def window_drawn(window, seconds=.5):
    """Frames GTK painted for `window` in `seconds` while a redraw is always pending."""
    clock = window.get_frame_clock() if window.get_mapped() else None
    if clock is None:
        return 0
    painted = [0]
    handler = clock.connect('after-paint', lambda *_: painted.__setitem__(0, painted[0] + 1))
    try:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            window.queue_draw()
            while GLib.MainContext.default().pending():
                GLib.MainContext.default().iteration(False)
            time.sleep(.005)
    finally:
        clock.disconnect(handler)
    return painted[0]


def require_drawn(window, seconds=.5, minimum=5):
    """Fail clearly when the compositor is not drawing the test window: Wayland stops frame callbacks for hidden
    or occluded windows, which otherwise shows up as stalled playback or "did not finish allocating" much later."""
    painted = window_drawn(window, seconds)
    if painted < minimum:
        pytest.fail(f'Test window is not being drawn: {painted} frames in {seconds:g} s (mapped={window.get_mapped()}, '
                    f'active={window.is_active()}). Wayland pauses hidden or covered windows; keep the test window '
                    'visible on the current workspace and rerun. This is the test environment, not an app failure.',
                    pytrace=False)
    return painted


def window_for_test(full=False):
    if Gdk.Display.get_default() is None:
        pytest.skip('requires a GTK display')
    application = Adw.Application(application_id='org.example.RelinkReview.t' + uuid4().hex, flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    if full:
        from timelapse_maker.app import MainWindow
        window = MainWindow(application)
        window.unmaximize()  # layout tests size windows themselves, whatever the monitor or the last session
        window.set_default_size(1440, 960)
    else:
        window = Adw.ApplicationWindow(application=application, default_width=1440, default_height=960)
        window.set_content(Gtk.Label(label='Studio drawing · Saved edits are retained'))
    window.present(); settle()
    return window


def test_relink_review_requires_explicit_ambiguous_choice_and_blocks_partial():
    window = window_for_test()
    review = report(); original = deepcopy(review)
    applied, chosen = [], []
    dialog = present_relink_review(window, review, applied.append, lambda: chosen.append(True)); settle()
    try:
        assert dialog.choices == {'A': '/archive/studio/day-one'}
        assert dialog.get_default_response() == dialog.get_close_response() == 'cancel'
        assert dialog.get_response_enabled('apply')
        items = {item.row_index: item for item in dialog.bound}
        assert {0, 1, 2, 3} <= items.keys()
        assert not items[1].check.get_sensitive()
        items[2].check.set_active(True)
        assert dialog.choices['C'] == '/archive/studio/copy-one'
        items[3].check.set_active(True)
        assert dialog.choices['C'] == '/archive/studio/copy-two' and not items[2].check.get_active()
        items[0].check.set_active(False); items[3].check.set_active(False)
        assert not dialog.choices and not dialog.get_response_enabled('apply')
        dialog.emit('response', 'apply')
        assert not applied
        items[2].check.set_active(True)
        dialog.emit('response', 'apply')
        assert applied == [{'C': '/archive/studio/copy-one'}]
        assert review == original and not chosen
    finally:
        dialog.close(); window.destroy(); settle()


def test_relink_review_cancel_choose_and_virtualized_rows():
    window = window_for_test()
    review = report()
    # All rows remain inspectable while widget count follows the viewport.
    review['clips'] = [dict(deepcopy(review['clips'][0]), clip_id=str(i)) for i in range(1000)]
    applied, chosen = [], []
    dialog = present_relink_review(window, review, applied.append, lambda: chosen.append(True)); settle()
    try:
        assert dialog.model.get_n_items() == 1000
        assert len(dialog.bound) < 400
        dialog.emit('response', 'cancel')
        assert not applied and not chosen
        dialog.emit('response', 'choose')
        assert chosen == [True] and not applied
    finally:
        dialog.close(); window.destroy(); settle()


def test_relink_review_layout_normal_compact_maximized(tmp_path):
    window = window_for_test(full=True)
    try:
        for label, width, height in [('normal', 1440, 960), ('compact', 1180, 760), ('maximized', 1440, 960)]:
            window.set_default_size(width, height)
            if label == 'maximized':
                window.maximize()
            settle()
            dialog = present_relink_review(window, report(), lambda _: None, lambda: None); settle()
            assert dialog.get_heading() == 'Review folder matches'
            assert dialog.get_response_enabled('apply')
            snapshot = Gtk.Snapshot()
            Gtk.WidgetPaintable.new(window).snapshot(snapshot, window.get_width(), window.get_height())
            node = snapshot.to_node()
            assert node is not None
            texture = window.get_renderer().render_texture(node, None)
            assert texture.save_to_png(str(tmp_path / f'relink-{label}.png'))
            dialog.close(); settle()
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_require_drawn_tells_a_hidden_window_apart():
    window = window_for_test()
    try:
        assert require_drawn(window) >= 5
        window.set_visible(False); settle()
        with pytest.raises(pytest.fail.Exception, match='not being drawn'):
            require_drawn(window)
    finally:
        window.destroy()
