from pathlib import Path
from unittest.mock import Mock

import pytest

from timelapse_maker import queue_ui, variants
from timelapse_maker.app import Gdk
from timelapse_maker.engine import BROADCAST_RATES
from timelapse_maker.project import load_project
from test_proof_gui import editor
from test_m3_viewer import snapshot, until
from test_relink_ui import settle
from test_workspace import wait_io, wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')


def test_incomplete_size_cannot_switch_or_queue_a_previous_output(editor, tmp_path, monkeypatch):
    w = editor
    w.tabs['Export'].set_active(True)
    w.output_entry.set_text(str(tmp_path / 'master'))
    w.scale_combo.set_active_id('custom')
    w.custom_height.set_text('')
    w.custom_width.set_text('640')
    before = w.history.current
    monkeypatch.setattr(queue_ui, 'enqueue', Mock())
    assert not w.outputs.change('duplicate', name='Portrait')
    w.enqueue_button.emit('clicked')
    queue_ui.enqueue.assert_not_called()
    assert w.history.current == before and w.custom_width.get_text() == '640'
    w.custom_height.set_text('360')
    w.enqueue_button.emit('clicked')
    queue_ui.enqueue.assert_called_once()
    reviewed = queue_ui.enqueue.call_args.args[1][0].settings
    assert (reviewed.custom_width, reviewed.custom_height) == (640, 360)
    w.custom_width.set_text('invalid')
    w.custom_height.set_text('invalid')
    w.enqueue_button.emit('clicked')
    queue_ui.enqueue.assert_called_once()


def test_pending_timecode_blocks_save_and_restore(editor, tmp_path, monkeypatch):
    w = editor
    w.tabs['Export'].set_active(True)
    w.delivery_clock.code.set_text('01:02:')
    saved = Mock()
    monkeypatch.setattr(w, '_request_scan', Mock())
    w._write_project(tmp_path / 'take.tlmaker', completion=saved)
    w._restore_project_version(w.history.current)
    saved.assert_called_once()
    assert 'timecode' in str(saved.call_args.args[1])
    w._request_scan.assert_not_called()
    assert not w._saving and not (tmp_path / 'take.tlmaker').exists()


def test_deliver_enqueues_reviewed_master_and_proxy_without_starting(editor, tmp_path, monkeypatch):
    w = editor
    store = queue_ui.QueueStore(tmp_path / 'queue')
    monkeypatch.setattr(queue_ui, 'QueueStore', lambda: store)
    monkeypatch.setattr(queue_ui, '_power_support', lambda: [])
    monkeypatch.setattr(w, '_begin_queue_delivery', Mock())
    w.tabs['Export'].set_active(True)
    w.output_entry.set_text(str(tmp_path / 'master'))
    assert w.outputs.change('proxy', name='Proxy')
    proxy = w.history.current.active_variant
    w.enqueue_button.emit('clicked')
    dialog = w._queue_dialog
    until(lambda: getattr(dialog, 'confirmation', None) or dialog._event is None, 10)
    alert = getattr(dialog, 'confirmation', None)
    assert alert, dialog.status.get_label()
    assert not store.inspect()['jobs']
    alert.emit('response', 'add')
    alert.force_close()
    until(lambda: dialog._event is None, 10)
    rows = store.inspect()['jobs']
    assert len(rows) == 2, dialog.status.get_label()
    master, linked = rows
    assert (master['variant_id'], linked['variant_id']) == ('master', proxy)
    assert linked['dependencies'] == [master['id']]
    assert Path(master['paths'][0]).parent == tmp_path / 'master'
    assert Path(linked['paths'][0]).parent == tmp_path / 'master' / 'Proxy'
    assert not any(Path(path).exists() for row in rows for path in row['paths'])
    w._begin_queue_delivery.assert_not_called()
    queue_ui.close_queue(w)


def test_switch_framing_rate_proxy_and_undo(editor, tmp_path):
    w = editor
    outputs = w.outputs
    assert outputs.button.get_visible()
    master = w.history.current
    assert master.crops
    outputs.present()
    settle()
    assert outputs.change('duplicate', name='Portrait')
    assert outputs.change('reset')
    assert not w.history.current.crops
    w._set_crop((20, 20, 540, 960))
    w._commit_project_from_ui()
    portrait = w.history.current
    assert portrait.crops != master.crops
    outputs.dialog.close()
    settle()
    assert outputs.change('select', id='master')
    assert w.history.current.crops == master.crops
    w._undo_project()
    assert w.history.current == portrait
    w._redo_project()
    w.tabs['Export'].set_active(True)
    w.output_entry.set_text(str(tmp_path / 'Masters'))
    w.format_choice.set_active_id('mov')
    w.codec_combo.set_active_id('prores_mov')
    assert w.history.current.settings.codec_id == 'prores_mov'
    w.delivery_clock.rate.set_active_id('24000/1001')
    w.delivery_clock.code.set_text('01:00:00:00')
    w.delivery_clock.code.emit('activate')
    settings = w.history.current.settings
    assert settings.output_fps == BROADCAST_RATES['24000/1001']
    assert settings.timecode == '01:00:00:00'
    assert outputs.change('proxy', name='Resolve proxy')
    assert not w.output_fps.get_sensitive()
    assert w._project_from_ui().settings.rate == settings.rate
    assert variants.active(w.history.current).parent == 'master'
    assert w.history.current.crops == master.crops
    assert not outputs.change('reset')
    save = tmp_path / 'outputs.tlmaker'
    w._write_project(save)
    wait_io(w)
    assert load_project(save) == w.history.current
    w._apply_project(load_project(save))
    assert w._project_from_ui().settings.timecode == settings.timecode
    wait_preview(w)
    outputs.present()
    settle()
    snapshot(w, tmp_path / 'outputs.png')
    outputs.dialog.close()


def test_numbered_photos_reuses_frozen_project_and_keeps_play_stopped(editor, tmp_path):
    w = editor
    w.tabs['Export'].set_active(True)
    w.output_entry.set_text(str(tmp_path / 'unpublished'))
    assert w.outputs.change('configure', kind='photos', format='png', mode='ticks')
    settle()
    assert w.render_button.get_label() == 'Export photos'
    assert '5 files' in w.planned_files.check.status.get_label()
    response = []
    w._render_selected(completion=lambda result, error: response.append((result, error)))
    assert not w.play_button.get_sensitive()
    until(lambda: response, 45)
    result, error = response[0]
    assert error is None and result['success'], response
    folder = Path(result['completed'][0])
    assert len(list(folder.rglob('*.png'))) == 5 and (folder / 'manifest.json').exists()
    assert not w.play_button.get_active() and w.play_button.get_sensitive()
    assert not w.render_button.get_sensitive()


def test_delivery_controls_follow_movie_retained_and_animated_outputs(editor, tmp_path):
    w = editor
    w.tabs['Export'].set_active(True)
    w.output_entry.set_text(str(tmp_path / 'Masters'))
    w.format_choice.set_active_id('mov')
    w.codec_combo.set_active_id('prores_mov')
    w.advanced_encoding.set_expanded(True)
    w.delivery_clock.code.set_text('01:00:00:00')
    w.delivery_clock.code.emit('activate')
    assert w.outputs.change('duplicate', name='Pictures')
    assert w.outputs.change('configure', kind='photos', format='tiff', mode='retained')
    until(lambda: w.photo_settings.get_mapped())
    assert w.delivery_title.get_label() == 'Photo settings'
    assert not any(widget.get_visible() for widget in w.movie_controls)
    assert not w.advanced_encoding.get_visible() and not w.output_fps.get_visible()
    assert w.scale_combo.get_visible() and 'TIFF' in w.photo_caption.get_label()
    settle()
    snapshot(w, tmp_path / 'deliver-retained.png')

    assert w.outputs.change('configure', format='apng', mode='ticks')
    until(lambda: w.delivery_clock.code.get_mapped())
    assert w.delivery_title.get_label() == 'Animation settings'
    assert w.advanced_encoding.get_label() == 'Output timing' and w.output_fps.get_visible()
    assert w.delivery_clock.code_label.get_label() == 'Manifest start'
    assert not any(widget.get_visible() for widget in w.movie_controls)
    settle()
    snapshot(w, tmp_path / 'deliver-animation.png')
    w.delivery_clock.code.set_text('')
    w.delivery_clock.code.emit('activate')
    assert not w.delivery_clock.code_row.get_visible()
    assert w.outputs.change('select', id='master')
    assert w.delivery_title.get_label() == 'Video settings'
    assert all(widget.get_visible() for widget in w.movie_controls)
    assert w.advanced_encoding.get_label() == 'Advanced encoding'
    assert w.delivery_clock.code_row.get_visible()
    assert w.delivery_clock.code_label.get_label() == 'MOV start'
    assert w.delivery_clock.code.get_text() == '01:00:00:00'


def test_custom_scaling_switches_back_to_unscaled_without_stale_policy(editor):
    w = editor
    w.tabs['Export'].set_active(True)
    w.scale_combo.set_active_id('custom')
    w.custom_width.set_text('1080')
    w.custom_height.set_text('1920')
    w.scale_policy.set_active_id('pad')
    assert w.history.current.settings.scale_policy == 'pad'
    w.scale_combo.set_active_id('original')
    assert w.history.current.settings.scale_policy == 'legacy'
    assert w._settings().scale_policy == 'legacy'
