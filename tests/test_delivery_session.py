"""Scheduling changes admission and feedback while keeping the export recipe unchanged."""
import io
import os
from unittest.mock import MagicMock

import pytest

from timelapse_maker import delivery_session as scheduling
from timelapse_maker.engine import RenderSettings, TimingMap
from timelapse_maker.project import Project, SequenceRef
from timelapse_maker.rendering import render_project
from timelapse_maker.resources import profile
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary, pixels, rgb16_sequence
from test_source_change_ui import studio


def test_resource_feedback_and_closed_descriptor(monkeypatch):
    clock = [0.]
    monkeypatch.setattr(scheduling.time, 'monotonic', lambda: clock[0])
    pressure = [False]
    monkeypatch.setattr(scheduling, 'under_pressure', lambda _: pressure[0])
    session = scheduling.DeliverySession('adaptive')
    active = profile({'resource-profile': 'max'}, cpus=16)
    assert session.budget(active).threads == 4 and session.budget(active).lower_priority
    assert session.budget(profile({'resource-profile': 'low-power'})).threads <= 2
    assert scheduling.DeliverySession('background').budget(active).threads == 2
    assert scheduling.DeliverySession('exclusive').budget(active) == active
    fd = session.duplicate()
    try:
        assert os.pread(fd, 1, 0) == b'\x00'
        session.interact()
        assert os.pread(fd, 1, 0) == b'\x01'
        clock[0] += .8
        assert session.update() and os.pread(fd, 1, 0) == b'\x00'
        clock[0] += 1
        pressure[0] = True
        assert session.update() and os.pread(fd, 1, 0) == b'\x02'
        session.close()
        assert session.duplicate() is None
        assert os.pread(fd, 1, 0) == b'\x02'
    finally:
        session.close()
        os.close(fd)


def test_failed_feedback_restores_exclusive(monkeypatch):
    def failed(*args):
        raise OSError('Unavailable')
    monkeypatch.setattr(os, 'memfd_create', failed)
    session = scheduling.DeliverySession('adaptive')
    assert session.fd is None and session.mode == 'exclusive' and 'exclusive' in session.status
    assert not session.update()


def test_local_memory_events_trigger_yield_without_pressure_on_the_host(tmp_path, monkeypatch):
    proc = tmp_path / 'proc'
    (proc / 'self').mkdir(parents=True)
    membership = proc / 'self' / 'cgroup'
    membership.write_text('0::/editing\n')
    root = tmp_path / 'cgroup'
    group = root / 'editing'
    group.mkdir(parents=True)
    events = group / 'memory.events'
    events.write_text('low 0\nhigh 7\nmax 0\noom 0\n')
    read = scheduling._local_events
    clock = [0.]
    monkeypatch.setattr(scheduling.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(scheduling, '_local_events', lambda: read(proc, root))
    monkeypatch.setattr(scheduling, 'read_memory', lambda: None)
    monkeypatch.setattr(scheduling, 'under_pressure', lambda _: False)
    session = scheduling.DeliverySession('adaptive')
    try:
        assert session.state == 0  # historical high events are not current pressure
        events.write_text('low 0\nhigh 8\nmax 0\noom 0\n')
        clock[0] += 1
        session.interact()
        assert session.state == 2 and os.pread(session.fd, 1, 0) == b'\x02'
        clock[0] += 1
        assert session.update() and session.state == 0
        events.write_text('high 0\nmax 0\noom unknown\n')
        clock[0] += 1
        assert session.update() and session.state == 0
        events.write_text('high 0\nmax 1\n')
        clock[0] += 1
        assert session.update() and session.state == 2
        membership.write_text('0::/../../outside\n')
        clock[0] += 1
        assert session.update() and not session.events and session.state == 0
    finally:
        session.close()


@pytest.mark.parametrize(('payload', 'supported'), [
    (b'{"adaptive_delivery":true}', True), (b'{"adaptive_delivery":1}', False),
    (b'{}', False), (b'bad worker output', False), (b' ' * 524288 + b'{"adaptive_delivery":true}', False),
], ids=['current', 'wrong-type', 'missing', 'invalid-json', 'oversized'])
def test_adaptive_checks_worker_report_once_and_rejects_malformed_capabilities(
        tmp_path, monkeypatch, payload, supported):
    worker = tmp_path / 'renderer'
    worker.write_bytes(b'old')
    child = MagicMock(stdout=io.BytesIO(payload))
    child.wait.return_value = child.poll.return_value = 0
    launch = MagicMock()
    launch.return_value.__enter__.return_value = child
    monkeypatch.setattr(scheduling.subprocess, 'Popen', launch)
    monkeypatch.setattr(scheduling.select, 'select', lambda streams, *_: (streams, [], []))
    session = scheduling.DeliverySession('adaptive')
    try:
        for _ in range(2):
            session.check_worker([str(worker), '--ptm-native=1'], lambda: False)
        assert launch.call_count == 1 and launch.call_args.args[0] == [worker, '--capabilities']
        if supported:
            assert session.mode == 'adaptive'
            worker.write_bytes(b'new renderer')
            child.stdout = io.BytesIO(b'{}')
            session.check_worker([str(worker), '--ptm-native=1'], lambda: False)
            assert launch.call_count == 2
        assert session.mode == 'exclusive' and 'exclusive' in session.status and session.duplicate() is None
    finally:
        session.close()


def test_adaptive_capability_check_cancels_and_legacy_renderers_use_exclusive(tmp_path, monkeypatch):
    worker = tmp_path / 'renderer'
    worker.touch()
    child = MagicMock()
    child.poll.return_value = None
    launch = MagicMock()
    launch.return_value.__enter__.return_value = child
    monkeypatch.setattr(scheduling.subprocess, 'Popen', launch)
    session = scheduling.DeliverySession('adaptive')
    try:
        with pytest.raises(ValueError, match='cancelled'):
            session.check_worker([str(worker), '--ptm-native=1'], lambda: bool(launch.call_count))
        child.kill.assert_called_once()
    finally:
        session.close()
    legacy = scheduling.DeliverySession('adaptive')
    try:
        legacy.check_worker(['ffmpeg', '-i', 'input'], lambda: False)
        assert legacy.mode == 'exclusive' and legacy.duplicate() is None and launch.call_count == 1
    finally:
        legacy.close()


def test_adaptive_matches_exclusive_on_repeated_ticks_and_held_final_frame(tmp_path, rgb16_sequence):
    sequence, samples = rgb16_sequence
    settings = RenderSettings(codec_id='ffv1_mkv', input_fps=6., output_fps=24., hold_seconds=.25)
    project = Project(settings=settings, selected_sequences=(SequenceRef.of(sequence),))
    timing = TimingMap(settings, sequence.frame_count)
    assert timing.moving_frames == 4 * sequence.frame_count and timing.hold_frames == 6
    outputs = {}
    for mode in ('exclusive', 'adaptive'):
        runner = FFmpegRunner()
        session = runner.delivery = scheduling.DeliverySession(mode)
        try:
            session.interact()
            result = render_project(project, [sequence], tmp_path / mode, runner, tmp_path / 'cache',
                                    full_verification=True)
            assert result.success, result.message
            assert session.mode == mode and bool(session.worker) == (mode == 'adaptive')
            outputs[mode] = pixels(result.completed[0], 96, 64)
        finally:
            session.close()
    assert len(outputs['adaptive']) == timing.output_frames
    assert (outputs['adaptive'] == outputs['exclusive']).all()
    assert (outputs['adaptive'][timing.moving_frames:] == samples[-1]).all()


def test_modes_render_identical_lossless_samples(tmp_path, rgb16_sequence):
    sequence, samples = rgb16_sequence
    project = Project(settings=RenderSettings(codec_id='ffv1_mkv'), selected_sequences=(SequenceRef.of(sequence),))
    for mode in ('exclusive', 'background', 'adaptive'):
        runner = FFmpegRunner()
        session = runner.delivery = scheduling.DeliverySession(mode)
        try:
            session.interact()
            result = render_project(project, [sequence], tmp_path / mode, runner, tmp_path / 'cache',
                                    full_verification=True)
            assert result.success, result.message
            assert (pixels(result.completed[0], 96, 64) == samples).all()
        finally:
            session.close()


@pytest.mark.parametrize('mode', ['adaptive', 'background', 'exclusive'])
def test_gui_releases_workers_and_does_not_restart(studio, monkeypatch, mode):
    from timelapse_maker import app
    window, _, _ = studio
    original = window.history.current
    monkeypatch.setattr(app, 'runtime_values', lambda: {'delivery-mode': mode})
    runner = FFmpegRunner()
    assert window._begin_queue_delivery(runner)
    session = runner.delivery
    assert session.mode == mode
    assert not window.play_button.get_sensitive() and not window.play_button.get_active()
    assert not window._begin_queue_delivery(FFmpegRunner())
    window._interactive_motion()
    if mode == 'adaptive':
        assert session.state in (1, 2)
    if mode == 'exclusive':
        assert not window._toggle_marker()
    else:
        assert window._toggle_marker()
        assert original != window.history.current
    window._finish_queue_delivery('Finished', True)
    assert session.fd is None and session.timer is None
    assert not window._rendering and window.play_button.get_sensitive() and not window.play_button.get_active()


@pytest.mark.parametrize('mode', ['adaptive', 'background', 'exclusive'])
def test_delivery_keeps_only_cached_photo_navigation_and_never_resumes_play(studio, monkeypatch, mode):
    from timelapse_maker import app
    from test_m3_viewer import until
    from test_workspace import wait_preview

    w, _, _ = studio
    w.tabs['Framing'].set_active(True)
    w._open_in_framing()
    wait_preview(w)
    w._scrub_fill()
    until(lambda: w._scrub_cache and w._scrub_cache.ready(w.active_ref, 0, 2))
    editor = w.timeline_editor
    assert editor.seek(0)
    until(lambda: w._shown_path == w._preview_frames[0])
    monkeypatch.setattr(app, 'runtime_values', lambda: {'delivery-mode': mode})
    w.play_button.set_active(True)
    assert w._playing
    runner = FFmpegRunner()
    assert w._begin_queue_delivery(runner)
    until(w._delivery_released)
    assert not w._playing and not w.play_button.is_sensitive()
    first = w._preview_index
    if mode == 'exclusive':
        assert not editor.seek(1) and w._preview_index == first
        assert w._scrub_cache is None
    else:
        cache = w._scrub_cache
        assert cache.paused and not cache.busy and cache._worker is None
        assert editor.seek(1)
        until(lambda: w._shown_path == w._preview_frames[1])
        assert w._preview_index == 1 and not w._still_runner
        assert not editor.seek(editor.timeline.spans[1].start_frame)
        assert w._preview_index == 1
        assert cache.paused and not cache.busy
    w._finish_queue_delivery('Finished', True)
    assert not w._playing and w.play_button.is_sensitive()
    until(lambda: w._scrub_cache and not w._scrub_cache.paused)


@pytest.mark.parametrize('success,open_folder', [(True, True), (True, False), (False, True)])
def test_queue_receipt_drives_folder_and_diagnostics(studio, tmp_path, monkeypatch, success, open_folder):
    from timelapse_maker import app
    from timelapse_maker.rendering import RenderResult
    window, _, _ = studio
    assert window._begin_queue_delivery(FFmpegRunner())
    shown = []
    preferences = app.read_preferences
    def enabled(*args, **kwargs):
        result = preferences(*args, **kwargs)
        return {**result, 'values': {**result['values'], 'open-folder-after-export': True}}
    monkeypatch.setattr(app, 'read_preferences', enabled)
    monkeypatch.setattr(window, '_open_folder', shown.append)
    window.log_details.set_expanded(False)
    receipt = RenderResult((tmp_path / 'ready.mov',), success=success, message='Queue result')
    window._finish_queue_delivery(receipt.message, success, receipt, open_folder=open_folder)
    assert shown == ([tmp_path] if open_folder and success else [])
    assert window.log_details.get_expanded() is (not success)
    assert window.play_button.get_sensitive() and not window.play_button.get_active()


def test_folder_action_declines_replaced_output(tmp_path):
    from timelapse_maker import app
    window = MagicMock()
    folder = tmp_path / 'redirected'
    folder.symlink_to(tmp_path)
    app.MainWindow._open_folder(window, folder)
    window._toast.assert_called_once()
