"""Trim editor cut list, restore and In/Out normalization; a real TrimEditor with stand-in owner."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from timelapse_maker import cuts as cut_ops
from timelapse_maker.engine import RenderSettings, TimingMap
from timelapse_maker.timing_ui import Gdk, TrimEditor

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK runtime')

COUNT = 40


def editor_with(settings, tmp_path):
    sequence = SimpleNamespace(frame_count=COUNT, frames=[Path(f'/missing/A{i:03}.png') for i in range(COUNT)])
    owner = SimpleNamespace(play_button=SimpleNamespace(set_active=lambda _: None), commits=[],
                            _preview_cache_root=lambda: tmp_path, _submit_image_work=lambda *a: None,
                            _get_thumbnail=lambda *a: None)
    editor = TrimEditor(owner)
    owner._set_timing_settings = lambda s, commit: (owner.commits.append(commit), editor.set_context(sequence, s))
    owner._commit_project_from_ui = lambda: owner.commits.append(True)
    editor.set_context(sequence, settings)
    return editor


def rows(editor):
    labels, row = [], editor.cut_rows.get_first_child()
    while row:
        labels.append(row.get_first_child().get_label()); row = row.get_next_sibling()
    return labels


def test_cut_rows_detail_and_restore(tmp_path):
    settings = RenderSettings(trim_cuts=((11, 19), (29, 30)), trim_splits=(25,))
    editor = editor_with(settings, tmp_path)
    assert editor.cuts_box.get_visible()
    assert rows(editor) == ['Cut 12–19 · 8 frames', 'Cut 30 · 1 frame']
    kept = TimingMap(editor.settings, COUNT).trimmed_count
    assert kept == COUNT - 9
    assert editor.detail.get_label().startswith(f'{kept:,} of {COUNT:,} source frames kept   ·   2 cuts   ·   ')
    editor._restore_cut(11)
    assert editor.settings.trim_cuts == ((29, 30),) and rows(editor) == ['Cut 30 · 1 frame']
    assert '1 cut   ·' in editor.detail.get_label()
    editor._apply_cuts(cut_ops.clear_cuts(editor.settings))
    assert editor.settings.trim_cuts == () and not editor.cuts_box.get_visible()
    assert 'cut' not in editor.detail.get_label()


@pytest.mark.parametrize('which,value', [('in', 15), ('out', 14)])
def test_in_out_drag_over_cut_normalizes(tmp_path, which, value):
    editor = editor_with(RenderSettings(trim_cuts=((11, 19),), trim_splits=(25,)), tmp_path)
    editor.timeline.get_width = lambda: COUNT * 10
    x = value * 10 if which == 'in' else (value + 1) * 10
    start = 0 if which == 'in' else COUNT * 10
    editor._begin(None, start, 0)
    editor._move(None, x - start, 0)
    settings = editor.settings
    timing = TimingMap(settings, COUNT)  # must still validate
    assert (settings.trim_start == value) if which == 'in' else (timing.last_source == value)
    for start, end in settings.trim_cuts:
        assert settings.trim_start <= start < end <= timing.last_source + 1
    assert settings == cut_ops.normalize(settings, COUNT)


def test_dragging_back_before_release_restores_splits_and_framing(tmp_path):
    settings = RenderSettings(trim_cuts=((10, 12),), trim_splits=(25,), transform_enabled=True,
                              transform_pieces=((2, .5, 0., 1., 1., 0., False, False, False),))
    editor = editor_with(settings, tmp_path)
    editor.timeline.get_width = lambda: COUNT * 10
    editor._begin(None, 0, 0)
    editor._move(None, 300, 0)
    assert not editor.settings.trim_cuts and not editor.settings.trim_splits
    editor._end(None, 0, 0)
    assert editor.settings == settings
    assert editor.owner.commits.count(True) == 1


def test_reset_trim_clears_cuts(tmp_path):
    editor = editor_with(RenderSettings(trim_start=2, trim_cuts=((11, 19),), trim_splits=(25,)), tmp_path)
    editor._reset_trim()
    settings = editor.settings
    assert (settings.trim_start, settings.trim_end, settings.trim_cuts, settings.trim_splits) == (0, None, (), ())
    assert not editor.cuts_box.get_visible()
