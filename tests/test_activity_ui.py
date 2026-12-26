"""Paused preview diagnostics, cancellation and action routing in the task list."""
from dataclasses import replace
from threading import Event

import pytest

from timelapse_maker.app import Gdk, Gtk
from timelapse_maker.activity_ui import Activity, details
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.scrub_cache import Clip, ScrubManager
from test_m3_viewer import until
from test_proof_gui import editor, ready
from test_relink_ui import settle
from test_workspace import wait_preview


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')


def test_job_descriptions_use_requested_photo_and_actual_preview_stage(editor):
    w, p = editor, editor.proof
    ready(w)
    activity = Activity(w)
    activity.present(w)
    try:
        info, action = activity.rows['proof']
        assert 'Ready · Through Crop' in info.get_text()
        assert w._preview_path.name in info.get_text() and 'Applied · Crop' in info.get_text()
        assert action.get_tooltip_text() == 'Retry preview'
        assert all(w._preview_path.name in detail.get_text() for _, detail, _, _ in p.buttons)
        assert all('Ready · Through Crop' in button.get_tooltip_text() for button, _ in p.controls)
        p.select('Interactive')
        until(lambda: p.status == 'Interactive · Through Crop')
        activity.update()
        assert not action.get_sensitive() and 'Choose Auto' in action.get_tooltip_text()
        assert all(not retry.get_sensitive() for _, retry in p.controls)
        assert not activity.rows['delivery'][1].get_sensitive()
        assert 'delivery' in activity.rows['delivery'][1].get_tooltip_text()
    finally:
        activity.force_close()
        settle()
    assert activity.timer is None


def test_comparison_detail_reports_its_own_mapped_photo(editor):
    w, p, controls = editor, editor.proof, editor.tool_settings
    w.timeline_editor.seek(1)
    settle()
    wait_preview(w)
    snapshot = controls.capture()
    modified = replace(snapshot.settings, trim_start=1)
    controls.slots[controls._slot('A')] = replace(snapshot, settings=modified)
    controls.command('settings-preview-a')
    ready(w)
    assert p.key[5] == 'Settings A · Photo 3'
    assert p.photo == w._preview_sequence().frames[2].name
    assert p.photo in details(p) and w._preview_path.name not in details(p)
    controls.stop()


def test_old_cancel_button_cannot_retry_or_cancel_a_new_target(editor, monkeypatch):
    w, p = editor, editor.proof
    ready(w)
    activity = Activity(w)
    activity.present(w)
    try:
        p.select('Accurate')
        p.request(w.output_area, w._settings(), 'Final result', (0, 0, .5), 600, 350)
        activity.update()
        assert activity.rows['proof'][1].get_label() == 'Cancel'
        p.invalidate()
        monkeypatch.setattr(p, 'cancel', lambda: pytest.fail('A newer frame was cancelled'))
        monkeypatch.setattr(p, 'retry', lambda: pytest.fail('An old Cancel action retried a finished preview'))
        activity.activate_job('proof')
        assert activity.rows['proof'][1].get_label() == 'Retry'
    finally:
        activity.force_close()


def test_stale_analysis_and_delivery_actions_wait_for_the_displayed_job(editor, monkeypatch):
    w = editor
    ready(w)
    activity = Activity(w)
    activity.present(w)
    try:
        with monkeypatch.context() as patch:
            for key, owner, attr in (('exposure', w.deflicker_editor, '_runner'),
                                     ('motion', w, '_stabilize_runner'), ('delivery', w, 'runner')):
                patch.setattr(w, '_rendering', key == 'delivery')
                patch.setattr(w, '_cancel_requested', False)
                patch.setattr(owner, attr, FFmpegRunner(), raising=False)
                activity.update()
                info, action = activity.rows[key]
                assert action.get_sensitive() and action.get_label() == 'Cancel'
                newer = FFmpegRunner()
                action.set_state_flags(Gtk.StateFlags.ACTIVE, False)
                patch.setattr(owner, attr, newer)
                activity.update()
                action.unset_state_flags(Gtk.StateFlags.ACTIVE)
                action.emit('clicked')
                assert not newer._cancelled.is_set()
                action.emit('clicked')
                assert newer._cancelled.is_set() and not action.get_sensitive()
                assert 'Cancelling' in info.get_text()
                assert 'Cancellation requested' in action.get_tooltip_text()
    finally:
        activity.force_close()


def test_analysis_retry_requires_the_same_failed_request_and_idle_playback(editor, monkeypatch):
    w = editor
    ready(w)
    activity = Activity(w)
    activity.present(w)
    retries = []
    try:
        with monkeypatch.context() as patch:
            seq = w._preview_sequence()
            exposure = w.deflicker_editor
            patch.setattr(exposure, 'sequence', seq)
            patch.setattr(exposure, '_wanted', ('light',))
            patch.setattr(exposure, '_failed_key', exposure._wanted)
            patch.setattr(exposure, '_schedule', lambda force: retries.append(('light', force)))
            patch.setattr(w, '_stabilize_key', ('motion', id(seq)), raising=False)
            patch.setattr(w, '_restart_stabilize', lambda: retries.append(('motion', True)))
            activity.update()
            light = activity.rows['exposure'][1]
            motion = activity.rows['motion'][1]
            assert light.get_label() == motion.get_label() == 'Retry'
            patch.setattr(w, '_playing', True)
            light.emit('clicked')
            assert not light.get_sensitive() and 'playback' in light.get_tooltip_text()
            patch.setattr(w, '_playing', False)
            activity.update()
            patch.setattr(w, '_stabilize_key', ('new motion', id(seq)))
            motion.emit('clicked')
            assert not retries
            light.emit('clicked')
            motion.emit('clicked')
            assert retries == [('light', True), ('motion', True)]
    finally:
        activity.force_close()


def test_cache_retry_preserves_other_clips_and_respects_pause_and_delivery(editor, monkeypatch, tmp_path):
    w = editor
    ready(w)
    activity = Activity(w)
    activity.present(w)
    try:
        for key in ('scrub', 'finished'):
            with monkeypatch.context() as patch:
                # Exercise the real status and retry logic without starting another decoder.
                manager = object.__new__(ScrubManager)
                manager._closed = Event()
                manager._future = manager._runner = manager._pending = None
                manager._rates = []
                manager.version = 0
                manager.paused = False
                manager.complete = True
                manager.active = w.active_ref
                manager.order = [w.active_ref]
                old = Clip(w._preview_sequence())
                old.directory = tmp_path
                old.failed.add(0)
                manager.clips = {w.active_ref: old}
                fills = []
                patch.setattr(w, '_' + key + '_cache', manager, raising=False)
                patch.setattr(w, '_' + key + '_fill', lambda: fills.append(key))
                if key == 'finished':
                    patch.setattr(w, '_finished_pending', None, raising=False)
                    patch.setattr(w, '_finished_error', None, raising=False)
                activity.update()
                info, action = activity.rows[key]
                assert action.get_label() == 'Retry' and action.get_sensitive()
                assert w._edit_name(old.sequence) in info.get_text()
                new = Clip(old.sequence)
                new.directory = tmp_path
                new.failed.add(0)
                manager.clips[w.active_ref] = new
                action.emit('clicked')
                assert new.failed == old.failed == {0} and not fills
                manager.pause()
                action.emit('clicked')
                assert not action.get_sensitive() and new.failed == {0}
                manager.resume()
                activity.update()
                patch.setattr(w, '_rendering', True)
                action.emit('clicked')
                assert not action.get_sensitive() and 'delivery' in action.get_tooltip_text()
                patch.setattr(w, '_rendering', False)
                activity.update()
                action.emit('clicked')
                assert old.failed == {0} and not new.failed and fills == [key]
                assert action.get_label() == 'Pause'
                new.directory, new.error = None, True
                activity.update()
                assert not action.get_sensitive() and 'source files' in info.get_text()
    finally:
        activity.force_close()


def test_failed_recipe_retries_the_current_preview_instead_of_an_old_cache(editor, monkeypatch):
    w = editor
    ready(w)
    activity = Activity(w)
    activity.present(w)
    retries = []
    try:
        with monkeypatch.context() as patch:
            patch.setattr(w, '_finished_pending', object(), raising=False)
            activity.update()
            info, action = activity.rows['finished']
            assert 'Preparing' in info.get_text() and not action.get_sensitive()
            patch.setattr(w, '_finished_pending', None)
            patch.setattr(w, '_finished_error', 'Drive unavailable', raising=False)
            patch.setattr(w.proof, 'retry', lambda: retries.append(w._preview_index))
            activity.update()
            assert 'Drive unavailable' in info.get_text() and action.get_label() == 'Retry'
            action.emit('clicked')
            assert retries == [w._preview_index]
            patch.setattr(w, '_finished_pending', object())
            action.emit('clicked')
            assert retries == [w._preview_index] and not action.get_sensitive()
    finally:
        activity.force_close()
