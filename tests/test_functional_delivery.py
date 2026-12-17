"""Bounded real GUI export/preview checks, run only in the guarded queue."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess

import pytest
from timelapse_maker.app import Gdk, GdkPixbuf, Gio
from timelapse_maker.project import SequenceRef, load_project, save_project
from timelapse_maker.rendering import planned_outputs
from test_relink_ui import window_for_test, settle
from test_m3_viewer import until
from test_workspace import wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded GTK required')


def loaded(window, tmp_path):
    folder = tmp_path / 'photos'; folder.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 96, 64)
    for number, name in enumerate(('A', 'B', 'C')):
        for frame in range(4):
            image.fill((0x336060 + number * 0x221000 + frame * 0x030303) * 256 + 255)
            image.savev(str(folder / f'{name}{frame:03}.png'), 'png', [], [])
    window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0); wait_preview(window)
    window._inspect_sample(2); window._confirm_import(); settle()
    window._open_in_framing(); wait_preview(window)
    for ref in window.history.current.selected_sequences:
        window._pick_clip(window._sequence_indices[ref]); wait_preview(window)
        window._set_timing_settings(replace(window._settings(),
            crop_enabled=True, crop_x=8, crop_y=4, crop_width=64, crop_height=48,
            straighten_enabled=True, transform_enabled=True, transform_flip_horizontal=True, input_fps=4, output_fps=8))
        wait_preview(window)
    return folder


@pytest.mark.parametrize('combined', [False, True])
def test_gui_exports_selected_framing_and_metadata(tmp_path, combined):
    window = window_for_test(full=True)
    try:
        loaded(window, tmp_path)
        window.sequence_mode.set_active_id('combined' if combined else 'separate')
        window.output_entry.set_text(str(tmp_path / 'exports'))
        window.tabs['Export'].set_active(True); settle()
        project = window._project_from_ui()
        expected = planned_outputs(project, window.sequences, tmp_path / 'exports')
        window.render_button.emit('clicked')
        until(lambda: not window._rendering, seconds=45)
        logs = window.log.get_buffer().get_text(window.log.get_buffer().get_start_iter(), window.log.get_buffer().get_end_iter(), False)
        assert len(expected) == (1 if combined else 2)
        assert all(path.is_file() for path in expected), logs
        for path in expected:
            probe = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path)], text=True))
            stream = probe['streams'][0]
            assert (stream['width'], stream['height']) == (64, 48)
            assert int(stream['nb_frames']) == (16 if combined else 8)
            metadata = json.loads(probe['format']['tags']['comment'])
            assert metadata['mode'] == ('combined' if combined else 'separate')
            assert metadata['sequence_count'] == (2 if combined else 1)
            assert all('crop' in clip['effects'] and 'straighten' in clip['effects'] for clip in metadata['clips'])
            assert str(tmp_path) not in json.dumps(metadata)
            subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-f', 'null', '-'], check=True, timeout=15)
        assert not window._playing
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_trim_is_corrected_and_hold_value_survives_reopen(tmp_path):
    window = window_for_test(full=True)
    try:
        loaded(window, tmp_path)
        window.tabs['Timing'].set_active(True); window.trim_tool.set_active(True)
        until(lambda: window.trim_editor._runner is None and all(p.get_paintable() for p in window.trim_editor.pictures), seconds=30)
        assert [(p.get_paintable().get_intrinsic_width(), p.get_paintable().get_intrinsic_height()) for p in window.trim_editor.pictures] == [(64, 48)] * 2
        editor = window.trim_editor
        editor.hold_enabled.set_active(True); editor.hold.set_value(2.5); editor.hold_enabled.set_active(False)
        path = tmp_path / 'hold.ptm'; save_project(window._project_from_ui(), path)
        window._apply_project(load_project(path)); settle()
        assert window._settings().hold_seconds == 0
        editor.hold_enabled.set_active(True)
        assert window._settings().hold_seconds == 2.5
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_export_admission_reports_error_and_completes_callback(tmp_path):
    window = window_for_test(full=True)
    try:
        loaded(window, tmp_path); window.output_entry.set_text('')
        replies = []; window._render_selected(completion=lambda result, error: replies.append((result, error)))
        assert len(replies) == 1 and isinstance(replies[0][1], ValueError)
        assert 'output folder' in window.export_issue.get_text().lower()
        assert not window._rendering
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_oversized_export_comment_preserves_existing_file(tmp_path):
    from timelapse_maker.engine import RenderSettings, Sequence
    from timelapse_maker.native import native_command
    from test_frame_preview import png
    photo = tmp_path / 'A000.png'; photo.write_bytes(png())
    sequence = Sequence(tmp_path, 'A', '.png', 0, 3, (photo,))
    output = tmp_path / 'existing.mkv'; output.write_bytes(b'previous output')
    command = native_command(sequence, RenderSettings(codec_id='ffv1_mkv'), output, [])
    result = subprocess.run([*command, '--comment', 'x' * 65537, '--preflight', '1'], capture_output=True, timeout=5)
    assert result.returncode != 0 and b'64 KiB' in result.stderr
    assert output.read_bytes() == b'previous output'
