"""Exercise file handoff on Deliver, without launching or scripting Resolve."""
import json

import pytest

from timelapse_maker.app import Gdk
from test_m3_viewer import labels, snapshot, until
from test_relink_ui import settle
from test_source_change_ui import studio

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires GTK')


def show(window, parent):
    window.tabs['Export'].set_active(True)
    settle()
    assert window.resolve_button.get_mapped() and window.resolve_button.is_sensitive()
    window.resolve_button.emit('clicked')
    settle()
    dialog = window._resolve_dialog
    assert dialog and dialog.edition.get_selected() == 0
    dialog.parent = parent
    dialog.folder.set_label(str(parent))
    return dialog


def check(dialog):
    dialog.inspect.emit('clicked')
    until(lambda: dialog.event is None, seconds=15)
    assert dialog.plan is not None, dialog.note.get_label()
    assert dialog.pages.get_visible_child_name() == 'report'
    return dialog.plan


def test_handoff_checks_options_stale_edits_and_releases_playback(studio, tmp_path):
    window, _, path = studio
    dialog = show(window, tmp_path)
    dialog.name.set_text('..')
    dialog.inspect.emit('clicked')
    assert dialog.plan is None and dialog.note.get_visible()
    dialog.name.set_text('collected')
    dialog.profile.set_selected(1)
    dialog.edition.set_selected(1)
    dialog.proxies.set_active(False)
    dialog.formats['edl'].set_active(False)
    dialog.inspect.emit('clicked')
    dialog.stop.emit('clicked')
    settle()
    assert dialog.event is dialog.plan is None
    plan = check(dialog)
    assert plan.edition == 'studio' and not plan.proxies and plan.profile == 'dnxhr'
    assert plan.formats == ('fcpxml', 'otio') and not plan.destination.exists()
    report = list(labels(dialog.report))
    assert '2 masters · DNxHR HQX · 320 × 200' in report
    assert not any('DNxHR LB' in line for line in report)
    window.history.commit(window.history.current.with_markers(window.active_ref, (0, 1)))
    dialog.create.emit('clicked')
    assert not window._rendering and dialog.plan is None and 'changed' in dialog.note.get_label()
    check(dialog)
    dialog.create.emit('clicked')
    assert window._rendering and not window.play_button.is_sensitive()
    window._cancel()
    until(lambda: not window._rendering)
    assert not plan.destination.exists() and not window._playing and window.play_button.is_sensitive()


def test_create_verified_folder_without_changing_the_project(studio, tmp_path):
    window, original, path = studio
    window.set_default_size(1024, 720)
    dialog = show(window, tmp_path)
    project, revision = window.history.current, window.history.revision
    saved = path.read_bytes()
    dialog.photos.set_active(True)
    dialog.full.set_active(True)
    settle()
    snapshot(window, tmp_path / 'resolve-setup.png')
    plan = check(dialog)
    assert plan.profile == 'prores' and plan.proxies and plan.photos and plan.full_verification
    assert plan.summary()['markers'] == 2 and not plan.destination.exists()
    settle()
    report = list(labels(dialog.report))
    assert '2 masters · ProRes 422 HQ · 320 × 200' in report
    asset = json.loads(plan.document)['assets'][0]
    width, height = asset['proxy_size']
    assert f'2 proxies · ProRes 422 Proxy · {width} × {height}' in report
    assert str(plan.destination) in report
    assert not any(str(original) in line or str(path) in line for line in report)
    assert dialog.report_scroll.get_hadjustment().get_upper() <= dialog.report_scroll.get_width() + 1
    snapshot(window, tmp_path / 'resolve-review.png')
    dialog.create.emit('clicked')
    assert window._rendering and not window.play_button.is_sensitive()
    until(lambda: not window._rendering, seconds=40)
    assert plan.destination.is_dir(), window.progress.get_text()
    assert window.progress.get_text() == 'Handoff verified and published.'
    assert not window.log_details.get_expanded()
    assert len(list((plan.destination / 'Masters').glob('*.mov'))) == 2
    assert len(list((plan.destination / 'Proxies').glob('*.mov'))) == 2
    assert json.loads((plan.destination / 'manifest.json').read_text())['frames'] == 6
    assert path.read_bytes() == saved and window.history.current == project and window.history.revision == revision
    assert not window._playing and window.play_button.is_sensitive()
    assert getattr(window, '_resolve_import', None) is None
    settle()
    snapshot(window, tmp_path / 'resolve-delivered.png')
    dialog = show(window, tmp_path)
    dialog.inspect.emit('clicked')
    until(lambda: dialog.event is None)
    assert dialog.plan is None and 'exists' in dialog.note.get_label()
    dialog.close()
