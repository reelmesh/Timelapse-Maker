"""Installed Wayland workflow checks on synthetic photos. Human review remains separate.

Run this file alone with the guarded installed CPU harness. Each case opens a real GTK
window, uses the review dialog and delivers an FFV1 movie after reopening the project.
"""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import zlib

import pytest

if not os.environ.get('PTM_INSTALLED_CHECK'):
    pytest.skip('installed workflow qualification only', allow_module_level=True)

from timelapse_maker import app, frame_review, review_ui
from timelapse_maker.engine import TimingMap
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import load_project
from timelapse_maker.runner import FFmpegRunner

# Resolve the installed application before admitting the benchmark and fixture helpers.
assert all(Path(module.__file__).resolve().is_relative_to('/app') for module in (app, frame_review, review_ui))
sys.path.append(str(Path(__file__).resolve().parents[2]))
from benchmarks.engine.edit_workflow import DEFAULTS, Gio, pump, settle, update_preferences, wait_preview, window_for_test
from benchmarks.engine.profile_workflow import _guard
from benchmarks.engine.real_detail import _ffmpeg, _png_rgb
from test_metadata import chunk, tiff


WIDTH, HEIGHT, COUNT = 160, 96, 9
CASES = {
    'artwork': ((2, 'shadow'), 'exclude', ('progress', 'reference')),
    'landscape': ((4, 'exposure'), 'keep', ('light', 'smooth')),
    'construction': ((5, 'interval'), 'mark', ('lock', 'interval')),
}


def _pixel(workflow, index, x, y):
    if workflow == 'artwork':
        paper = 180 + (13 * x + 23 * y) % 17
        if index == 2 and 48 <= x < 104 and 24 <= y < 72:
            paper //= 2  # A passing shadow. Photos on either side are unchanged.
        progress = (0, 14, 14, 14, 32, 63, 74, 88, 106)[index]
        if 20 < x < 20 + progress and abs(y - 24 - x // 3) < 5:
            return 45, 54, 80
        return paper, paper, paper
    if workflow == 'landscape':
        light = 90 + index * 3 + (70 if index == 4 else 0)
        ripple = 15 if y < 44 else (x + y + index) % 10
        return light - 10, light + ripple, light + 20
    # A textured scaffold shifts five pixels when the camera is bumped.
    x += 5 if index >= 4 else 0
    wall = (60 if (x // 5 + y // 9) % 2 else 188) + (x * y + x + y) % 21
    return wall, wall - 12, wall - 18


def _photos(folder, workflow):
    folder.mkdir()
    header = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', WIDTH, HEIGHT, 8, 2, 0, 0, 0))
    for i in range(COUNT):
        second = i * 4 + (16 if workflow == 'construction' and i >= 5 else 0)
        metadata = tiff([(36867, 2, f'2026:04:18 09:00:{second:02d}')])
        rows = b''.join(b'\0' + bytes(c for x in range(WIDTH) for c in _pixel(workflow, i, x, y))
                        for y in range(HEIGHT))
        png = header + chunk(b'eXIf', metadata) + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b'')
        number = i + 6 if workflow == 'construction' else i
        (folder / f'Take{number:04}.png').write_bytes(png)
        if workflow == 'construction' and i < 3:  # Leave a gap between two distinct takes.
            (folder / f'Take{i:04}.png').write_bytes(png)


def _review(w, workflow):
    finding, action, selected = CASES[workflow]
    original, revision = w.history.current, w.history.revision
    w.lookup_action('review-frames').activate(None)
    dialog = w._review_dialog
    assert dialog and dialog.mode == 'suggest'
    index = tuple(frame_review.WORKFLOWS).index(workflow)
    dialog.workflow.set_selected((index + 1) % len(CASES))
    dialog.policy.set_selected(2)
    assert dialog.mode == 'automatic'
    dialog.workflow.set_selected(index)
    assert dialog.mode == 'suggest' and dialog.report is None and not dialog._runner
    if workflow == 'artwork':
        dialog.reference.set_value(8)
    dialog.start.emit('clicked')
    assert pump(lambda: dialog._runner is None, 30) and dialog.report, dialog.status.get_text()
    report = dialog.report
    assert report.options.workflow == workflow and report.options.policy == 'suggest'
    assert set(report.options.rules) == set(frame_review.DEFAULT_RULES[workflow])
    assert not dialog.apply.get_sensitive() and not any(check.get_active() for check in dialog.features.values())
    evidence = [(row.source_index, row.rule) for row in report.findings]
    assert finding in evidence
    if workflow == 'construction':
        assert (0, 'numbering') in evidence and (4, 'motion') in evidence
    if workflow == 'landscape':
        assert [i for i, rule in evidence if rule == 'exposure'] == [4]
    dialog.preset.set_expanded(True)
    assert set(dialog.features) == set(frame_review.WORKFLOWS[workflow][2])
    for check in dialog.features.values():
        assert check.is_sensitive()
        check.set_active(True)

    def confirm(response):
        dialog.apply.emit('clicked')
        assert pump(lambda: dialog._checking is None, 15) and dialog.confirmation, dialog.status.get_text()
        alert = dialog.confirmation
        assert alert.get_default_response() == 'back' and 'Output frames' in alert.get_body()
        for key, check in dialog.features.items():
            assert (frame_review.FEATURES[key][0] in alert.get_body()) == check.get_active()
        assert w.history.current == original and w.history.revision == revision
        alert.emit('response', response)
        alert.force_close()
        assert pump(lambda: dialog._checking is None, 15)

    confirm('back')
    assert w.history.current == original and not dialog._applied
    for key, check in dialog.features.items():
        check.set_active(key in selected)
    dialog.selection.set_selected(evidence.index(finding))
    assert dialog.photos.get_first_child() and dialog.reason.get_text()
    dialog.action.set_selected(dialog._actions.index(action))
    dialog.note.set_text('Inspected')
    confirm('apply')
    assert dialog._applied and w.history.revision == revision + 1, dialog.status.get_text()
    review_ui.close(w)
    edited = w.history.current
    decision, = edited.review_decisions
    assert (decision.source_index, decision.rules) == (finding[0], (finding[1],))
    assert (decision.action, decision.note) == (action, 'Inspected')
    w._undo_project()
    assert w.history.current == original
    w._redo_project()
    assert w.history.current == edited
    return len(evidence)


def _deliver(w, root, workflow):
    path, writes = root / 'edit.tlmaker', []
    w._write_project(path, completion=lambda _result, error: writes.append(error))
    assert pump(lambda: writes, 20) and writes == [None]
    project = load_project(path)
    w._reset_project()
    w._request_scan(app._ScanRequest('open', path=path))
    wait_preview(w)
    assert w.project_path == path and w.history.current == project
    sequence, ref = w._preview_sequence(), w.active_ref
    assert project.selected_sequences == (ref,) and sequence.frame_count == COUNT
    settings = project.settings_for(ref)
    assert w._settings() == settings
    if workflow == 'artwork':
        assert not settings.stabilize_enabled and settings.trim_cuts == ((2, 3),) and project.markers_for(ref) == (7,)
    elif workflow == 'landscape':
        assert settings.deflicker_enabled and settings.deflicker_reject_motion
        assert (settings.deflicker_window, settings.deflicker_strength) == (9, .45)
        assert settings.temporal_effects == (('average', 3, .35),) and not settings.trim_cuts
    else:
        assert settings.stabilize_enabled and settings.stabilize_smoothing == 0 and project.markers_for(ref) == (5,)
        assert not settings.trim_cuts and settings.retime_nodes[5].speed < settings.retime_nodes[4].speed
    if workflow != 'landscape':
        assert settings.retime_enabled and len({node.speed for node in settings.retime_nodes}) > 1
    clock = TimingMap(settings, COUNT)
    assert clock.hold_frames == 1 and 2 <= clock.output_frames <= 128
    w.tabs['Export'].set_active(True)
    settle()
    assert w.tabs['Export'].get_active() and w.timeline_editor.timeline.output_frames == clock.output_frames
    indices = [clock.source_index(i) for i in range(clock.output_frames)]
    assert [w.timeline_editor.timeline.locate(i).source_index for i in range(clock.output_frames)] == indices
    assert indices[0] == 0 and indices[-1] == COUNT - 1 and (workflow != 'artwork' or 2 not in indices)
    done = []
    w._render_selected(completion=lambda summary, error: done.append((summary, error)))
    assert pump(lambda: done, 50)
    (summary, error), = done
    assert error is None and summary['success'] and not w._rendering and not w._playing, done
    movie, = map(Path, summary['completed'])
    assert movie.parent == root / 'output' and movie.suffix == '.mkv'
    return project, sequence, movie, indices


@pytest.mark.parametrize('workflow', CASES)
def test_installed_workflow(tmp_path, monkeypatch, workflow):
    _guard(tmp_path)
    assert os.environ['PTM_TEST_RENDERER'] == '/app/bin/timelapse-render' and os.environ['GDK_BACKEND'] == 'wayland'
    with TemporaryDirectory(dir=tmp_path) as directory:
        root = Path(directory)
        monkeypatch.setenv('TIMELAPSE_HW_DECODE', '0')
        # GLib keeps the first keyfile directory for the lifetime of the test process.
        monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
        monkeypatch.setenv('XDG_STATE_HOME', str(root / 'state'))
        update_preferences({**DEFAULTS, 'review-automatic-rules': 'duplicate', 'delivery-mode': 'exclusive'})
        folder = root / 'photos'
        _photos(folder, workflow)
        inventory = {p: hashlib.sha256(p.read_bytes()).digest() for p in folder.iterdir()}
        w = window_for_test(full=True)
        monkeypatch.setattr(w, '_preview_cache_root', lambda: root / 'preview')
        monkeypatch.setattr(w, 'render_cache_folder', lambda: root / 'render')
        try:
            w._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0)
            wait_preview(w)
            target, = (i for i, take in enumerate(w.sequences) if take.frame_count == COUNT)
            w.import_selection.select_item(target, True)
            w._confirm_import()
            wait_preview(w)
            w._open_in_framing()
            wait_preview(w)
            (root / 'output').mkdir()
            w.output_entry.set_text(str(root / 'output'))
            w._set_timing_settings(replace(w._settings(), input_fps=12, output_fps=24, codec_id='ffv1_mkv',
                                           scale='original', hold_seconds=1 / 24))
            wait_preview(w)
            findings = _review(w, workflow)
            project, sequence, movie, indices = _deliver(w, root, workflow)
        finally:
            review_ui.close(w)
            w._stop_background_work()
            w.destroy()
            settle()
            update_preferences(DEFAULTS)

        rgb = _ffmpeg('-i', str(movie), '-frames:v', str(len(indices) + 1), '-fps_mode', 'passthrough',
                      '-threads', '1', '-pix_fmt', 'rgb48le', '-f', 'rawvideo', 'pipe:1')
        stride = WIDTH * HEIGHT * 6
        assert len(rgb) == stride * len(indices)
        held = rgb[-stride:] == rgb[-2 * stride:-stride]
        assert held and indices[-2:] == [COUNT - 1, COUNT - 1]
        ticks = (0, len(indices) // 2, len(indices) - 1)
        for tick in ticks:
            info, png = frame_preview(project, sequence, root / 'proof', FFmpegRunner(), output_frame=tick,
                                      region=(0, 0, WIDTH, HEIGHT))
            assert info['source_index'] == indices[tick] and info['output_frames'] == len(indices)
            same = _png_rgb(png) == rgb[tick * stride:(tick + 1) * stride]
            assert same, f'{workflow} RGB16 mismatch at output index {tick}'
        assert inventory == {p: hashlib.sha256(p.read_bytes()).digest() for p in folder.iterdir()}
        report = dict(synthetic=True, workflow=workflow, findings=findings, source_indices=indices,
                      rgb16_matches=ticks, preserved=len(inventory))
        (tmp_path / 'workflow.json').write_text(json.dumps(report, indent=2))
