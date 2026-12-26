"""A sequence can have more than one independent, addressable edit in a window."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from timelapse_maker.app import Adw, Gdk, Gio, _ScanRequest
from timelapse_maker.project import load_project
from timelapse_maker.source_changes import review_sources
from test_source_change_ui import studio
from test_workspace import wait_io

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires GTK')


def test_duplicate_uses_own_id_in_order_list_and_undo(studio):
    window, _, path = studio
    original = window.history.current
    first = original.active_sequence
    window._preview_index = 1
    window.lookup_action('duplicate-edit').activate(None)
    duplicate = window.active_ref
    assert duplicate != first and duplicate.source_ref == first
    assert window._preview_index == 1
    assert window._preview_sequence().frames is window.sequences[window._sequence_indices[first]].frames
    assert 'Edit 2' in window.clip_label.get_label()
    changed = window.history.current.with_markers(duplicate, (2,))
    window.history.commit(changed)
    window._apply_project(changed)
    target = SimpleNamespace(get_item=lambda: SimpleNamespace(ref=first))
    assert not window._drop_order(str(window._preview_sequence().frames[0]), target)
    assert window._drop_order(window.history.clip_id(duplicate), target)
    assert window.history.current.selected_sequences.index(duplicate) < window.history.current.selected_sequences.index(first)
    window._write_project(path)
    wait_io(window)
    reopened = load_project(path)
    assert dict(reopened.markers)[first] == (1,)
    assert dict(reopened.markers)[duplicate] == (2,)
    for _ in range(3):
        window._undo_project()
    assert window.history.current == original
    assert len(window.sequences) == 2 and not window._scan_busy
    window._redo_project()
    assert window.active_ref == duplicate and len(window.sequences) == 3


def test_add_then_extend_and_undo_without_rescanning_away_older_edits(studio, tmp_path, monkeypatch):
    window, folder, path = studio
    original = window.history.current
    extra = tmp_path / 'more'
    extra.mkdir()
    for frame in sorted((folder / 'day-one').glob('*.png')):
        (extra / frame.name).write_bytes(frame.read_bytes())
    dialog = Mock()
    monkeypatch.setattr(Adw, 'AlertDialog', Mock(return_value=dialog))
    window._drop_folder(None, Gio.File.new_for_path(str(extra)), 0, 0)
    dialog.connect.call_args.args[1](dialog, 'add')
    wait_io(window)
    added = window.history.current
    assert added.selected_sequences[:-1] == original.selected_sequences
    assert len(window.sequences) == 3 and added.markers == original.markers
    (extra / 'A003.png').write_bytes((extra / 'A002.png').read_bytes())
    report = review_sources(added)
    clip = next(clip for clip in added.clips if Path(clip.reference.directory) == extra)
    window._extend_sources(report, [clip.id])
    wait_io(window)
    def count():
        return window.sequences[window._sequence_indices[clip.reference]].frame_count
    assert count() == 4
    window._undo_project()
    wait_io(window)
    assert count() == 3 and window.history.current == added
    window._redo_project()
    wait_io(window)
    assert count() == 4 and load_project(path) == original


def test_opened_legacy_file_requires_explicit_upgrade_and_keeps_copy(studio, monkeypatch):
    window, _, path = studio
    def legacy(data):
        data.pop('instance_id', None)
        return data
    data = json.loads(path.read_text(), object_hook=legacy)
    data['version'] = 24
    original = json.dumps(data).encode()
    path.write_bytes(original)
    window._request_scan(_ScanRequest('open', path=path))
    wait_io(window)
    dialog = Mock()
    monkeypatch.setattr(Adw, 'AlertDialog', Mock(return_value=dialog))
    window._write_project(path)
    wait_io(window)
    assert path.read_bytes() == original
    dialog.connect.call_args.args[1](dialog, 'upgrade')
    wait_io(window)
    assert window._project_file.backup_path.read_bytes() == original
    assert load_project(path) == window.history.current
