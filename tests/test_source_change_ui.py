"""Media folder changes through the real review, history and relink paths."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from timelapse_maker.app import Adw, Gdk, GdkPixbuf, Gio, _ScanRequest
from timelapse_maker.project import load_project
from test_relink_ui import window_for_test, settle
from test_workspace import wait_io, wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires GTK')


@pytest.fixture
def studio(tmp_path, monkeypatch):
    folder = tmp_path / 'original'
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for name in ('day-one', 'day-two'):
        sub = folder / name
        sub.mkdir(parents=True)
        for i in range(3):
            image.fill(0x003080ff + i * 0x30000000)
            image.savev(str(sub / f'A{i:03d}.png'), 'png', [], [])
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    monkeypatch.setattr(window, '_show_missing_paths', lambda paths: setattr(window, '_missing_paths', paths))
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0)
        wait_preview(window)
        window._confirm_import()
        project = window.history.current
        assert len(project.clips) == 2
        for ref in project.selected_sequences:
            project = project.with_markers(ref, (1,))
        window.history.commit(project)
        window._apply_project(project)
        path = tmp_path / 'session.tlmaker'
        window._write_project(path)
        wait_io(window)
        assert load_project(path) == window.history.current
        yield window, folder, path
    finally:
        window._stop_background_work()
        window.destroy()
        settle()


def test_saved_project_link_redirection_cannot_replace_another_file(studio, tmp_path):
    window, _, path = studio
    binding = window._project_file
    previous = tmp_path / 'previous.tlmaker'
    path.rename(previous)
    other = tmp_path / 'other.tlmaker'
    other.write_bytes(b'other contents')
    path.symlink_to(other)
    window._write_project(path, overwrite=True)
    wait_io(window)
    assert window._project_file is binding
    assert path.is_symlink() and other.read_bytes() == b'other contents'
    assert load_project(previous) == window.history.current


def test_folder_prompt_cancel_empty_then_undo(studio, tmp_path, monkeypatch):
    window, folder, path = studio
    project, binding = window.history.current, window._project_file
    before = path.read_bytes()
    empty = tmp_path / 'empty'
    empty.mkdir()
    dialog = Mock()
    monkeypatch.setattr(Adw, 'AlertDialog', Mock(return_value=dialog))
    def respond(answer):
        dialog.set_default_response.assert_called_with('cancel')
        dialog.connect.call_args.args[1](dialog, answer)
        wait_io(window)
    window._open_tree_folder(str(empty))
    respond('cancel')
    assert window.input_entry.get_text() == str(folder)
    window._drop_folder(None, Gio.File.new_for_path(str(empty)), 0, 0)
    respond('replace')
    assert window.history.current == project and window._project_file is binding
    assert window.input_entry.get_text() == str(folder)
    window._open_tree_folder(str(folder / 'day-two'))
    respond('replace')
    assert len(window.sequences) == 1
    window._undo_project()
    wait_preview(window)
    assert window.history.current == project and len(window.sequences) == 2
    assert window._project_file is binding and path.read_bytes() == before


def test_offline_media_recover_in_reverse_order_and_reopen(studio, tmp_path):
    window, folder, path = studio
    before = window.history.current
    refs = before.display_order
    moved = {}
    for ref in refs:
        location = Path(ref.directory)
        moved[ref] = location.rename(tmp_path / location.name)
    window._request_scan(_ScanRequest('open', path=path))
    wait_io(window)
    offline = window.offline_clips
    assert offline.get_visible() and offline.rows == tuple((ref, True) for ref in refs)
    assert window._set_sequence_included(refs[0], False)
    assert offline.rows[0] == (refs[0], False)
    saved = tmp_path / 'partial.tlmaker'
    window._write_project(saved)
    wait_io(window)
    window._request_scan(_ScanRequest('open', path=saved))
    wait_io(window)
    assert offline.rows == ((refs[0], False), (refs[1], True))
    for ref in reversed(refs):
        file = Gio.File.new_for_path(str(moved[ref]))
        window._replacement_folder_chosen(SimpleNamespace(select_folder_finish=lambda _: file), None, ref.directory)
        wait_io(window)
        assert window._relink_dialog.choices
        window._relink_dialog.emit('response', 'apply')
        window._relink_dialog.close()
        wait_io(window)
    assert not offline.get_visible()
    project = window.history.current
    assert [clip.id for clip in project.clips] == [clip.id for clip in before.clips]
    assert [ref.directory for ref in project.display_order] == [str(moved[r]) for r in refs]
    assert project.selected_sequences == project.display_order[1:]
    assert all(project.markers_for(ref) == (1,) for ref in project.display_order)
    assert window._set_sequence_included(project.display_order[0], True)
    assert window.history.current.selected_sequences == project.display_order
