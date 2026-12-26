"""The optional Studio UI never contacts Resolve without a separate, local action."""
import pytest

from timelapse_maker.app import Gdk
from timelapse_maker.resolve_import_ui import present_import
from test_relink_ui import window_for_test, settle
from test_resolve_scripting import local_studio


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires GTK')


@pytest.fixture
def desktop():
    window = window_for_test()
    try:
        yield window
    finally:
        if getattr(window, '_resolve_import', None):
            window._resolve_import.force_close()
        window.destroy()
        settle()


def test_free_keeps_manual_handoff_without_loading_an_api(desktop, local_studio):
    folder, contact, *_ = local_studio
    dialog = present_import(desktop, folder)
    settle()
    assert not hasattr(dialog, 'confirm')
    contact.assert_not_called()


def test_permission_review_and_confirm_are_independent(desktop, local_studio):
    folder, contact, _, _, pool, _ = local_studio
    dialog = present_import(desktop, folder, edition='studio')
    settle()
    assert not dialog.review.get_sensitive() and not dialog.confirm.get_visible()
    dialog.permission.set_active(True)
    contact.assert_not_called()
    dialog.review.emit('clicked')
    settle()
    assert dialog.confirm.get_visible() and dialog.paths.get_n_items() == 1
    assert 'Empty bin' in dialog.status.get_label()
    pool.ImportMedia.assert_not_called()
    dialog.permission.set_active(False)
    assert not dialog.confirm.get_visible() and dialog.plan is None
    dialog.permission.set_active(True)
    dialog.review.emit('clicked')
    settle()
    dialog.confirm.emit('clicked')
    settle()
    assert pool.ImportMedia.call_count == 1 and not dialog.confirm.get_visible()
    assert 'Imported' in dialog.status.get_label()
