"""Trim endpoints use shared output rendering without retime dropping their source frames."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from timelapse_maker import preview, timing_ui
from timelapse_maker.engine import TimingMap
from timelapse_maker.project import SequenceRef
from test_frame_preview import Runner, snapshot


def test_trim_worker_uses_exact_endpoints_and_correct_motion_clock(snapshot, tmp_path, monkeypatch, image_loader):
    project, sequence = snapshot
    settings = replace(project.settings_for(SequenceRef.of(sequence)), retime_speed=2, trim_end=4,
                       crop_width=4, crop_height=4, straighten_enabled=True, straighten_angle=2,
                       pan_zoom_enabled=True, pan_zoom_start=(2, 0, 4, 4), pan_zoom_end=(3, 1, 2, 2),
                       lens_manual_enabled=True, lens_manual_amount=.02,
                       warp_enabled=True, warp_points=((.5, .5, .01, 0),))
    clock = TimingMap(settings, sequence.frame_count)
    assert clock.source_index(clock.moving_frames - 1) != clock.last_source
    runner = Runner()
    completions = []
    monkeypatch.setattr(timing_ui.GLib, 'idle_add', lambda callback, *args: completions.append(args))
    editor = SimpleNamespace(_generation=5, _done=lambda *_: None)
    timing_ui.TrimEditor._worker(editor, 5, sequence, settings, tmp_path / 'cache', runner)
    generation, results = completions[0]
    assert generation == 5 and len(results) == 2
    assert all(error is None and pixbuf is not None for pixbuf, _, error in results), [error for _, _, error in results]
    assert [command[command.index('--input') + 1] for command in runner.commands] == [
        str(sequence.frames[settings.trim_start]), str(sequence.frames[clock.last_source])]
    for command, tick in zip(runner.commands, (0, clock.moving_frames - 1)):
        assert command[command.index('--pan-frame') + 1] == str(tick)
        assert command[command.index('--pan-moving') + 1] == str(clock.moving_frames)
        assert command[command.index('--crop-width') + 1] == '4'
        assert '--geometry-inverse' in command and '--lens-stages' in command and '--warp-grid' in command


@pytest.mark.parametrize('override', [-1, 0, 4, 1.5, True])
def test_source_override_cannot_escape_trim(snapshot, tmp_path, override):
    project, sequence = snapshot
    with pytest.raises(ValueError, match='included source frame'):
        preview.frame_preview(project, sequence, tmp_path / 'cache', Runner(), source_index=override)


def test_trim_stale_completion_does_not_replace_current_pictures():
    restarted = []
    editor = SimpleNamespace(_generation=8, _runner=object(), _start=lambda: restarted.append(True))
    assert timing_ui.TrimEditor._done(editor, 7, [(object(), None, None)]) is False
    assert editor._runner is None and restarted == [True]


def test_trim_cancel_discards_settings_key_and_pending_work():
    cancelled = []
    editor = SimpleNamespace(_generation=1, _paths=('old',), _preview_key=('old settings',), _pending=object(),
                             _runner=SimpleNamespace(cancel=lambda: cancelled.append(True)))
    timing_ui.TrimEditor.cancel(editor)
    assert editor._generation == 2 and editor._preview_key is None and editor._pending is None
    assert editor._paths is None and cancelled == [True]
