"""Small native parity check; run only inside the documented resource guards."""
from dataclasses import replace
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from timelapse_maker import cli
from timelapse_maker.engine import TimingMap, output_path
from timelapse_maker.project import SequenceRef, load_project
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary, pixels, rgb16_sequence


@pytest.mark.skipif(not os.environ.get("PTM_TEST_RENDERER"), reason="requires an explicitly guarded native test environment")
def test_saved_edits_and_native_pixels_match_cli_and_gui(rgb16_sequence, tmp_path, monkeypatch, capsys):
    pytest.importorskip("gi")
    import timelapse_maker.app as app

    np = pytest.importorskip("numpy")
    sequence, original = rgb16_sequence
    ref = SequenceRef.of(sequence)
    path = tmp_path / "project.tlmaker"
    cli_output, gui_output = tmp_path / "cli-output", tmp_path / "gui-output"
    assert cli.main(["create", str(path), "--input", str(sequence.directory), "--output", str(cli_output), "--json"]) == 0
    base = load_project(path)
    edit = {
        "clip": 1, "view": 1, "settings": {"codec_id": "ffv1_mkv"},
        "crop": {"crop_enabled": True, "crop_x": 5, "crop_y": 3, "crop_width": 72, "crop_height": 54},
        "timing": {"input_fps": 12, "trim_start": 1, "trim_end": 3,
                   "retime_enabled": True, "retime_speed": 2, "hold_seconds": 1 / 24},
    }
    patch = tmp_path / "edit.json"
    patch.write_text(json.dumps(edit))
    assert cli.main(["edit", str(path), "--patch", str(patch), "--json"]) == 0
    saved = load_project(path)
    effective = replace(base.settings, **edit["settings"], **edit["crop"], **edit["timing"])
    editor = SimpleNamespace(
        history=SimpleNamespace(current=base), _settings=lambda: effective,
        _sequence_indices={ref: 0}, _catalog=SimpleNamespace(get_item=lambda index: SimpleNamespace(ref=ref)),
        _included_indices=lambda: [0], active_ref=ref, _scanned_root=str(sequence.directory),
        output_entry=SimpleNamespace(get_text=lambda: str(cli_output)),
    )
    assert app.MainWindow._project_from_ui(editor) == saved
    capsys.readouterr()

    assert cli.main(["render", str(path), "--cache-dir", str(tmp_path / "cli-cache"), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["success"] and not report["cancelled"]
    cli_file = Path(report["completed"][0])
    previous = cli_file.read_bytes()
    assert cli.main(["render", str(path), "--cache-dir", str(tmp_path / "cli-cache"), "--json"]) == 1
    blocked = json.loads(capsys.readouterr().out)
    assert not blocked["success"] and not blocked["completed"]
    assert "overwrite" in blocked["message"]
    assert cli_file.read_bytes() == previous

    messages, logs, progress = [], [], []
    window = SimpleNamespace(
        runner=FFmpegRunner(), _cancel_requested=False,
        _preview_cache_root=lambda: tmp_path / "gui-cache",
        _export_status=lambda *args: progress.append(args), _append_log=logs.append,
        _render_finished=lambda message, result=None: messages.append(message),
    )
    monkeypatch.setattr(app.GLib, "idle_add", lambda callback, *args: callback(*args))
    app.MainWindow._render_worker(window, [sequence], gui_output, saved)
    assert messages == ["Render queue finished."], logs
    assert any(event[0] == "Rendering" for event in progress)
    gui_file = output_path(sequence, gui_output, saved.settings_for(ref))
    cli_frames, gui_frames = pixels(cli_file, 72, 54), pixels(gui_file, 72, 54)
    timing = TimingMap(saved.settings_for(ref), sequence.frame_count)
    expected = np.stack([original[timing.source_index(i), 3:57, 5:77] for i in range(timing.output_frames)])
    assert len(cli_frames) == len(gui_frames) == timing.output_frames
    assert np.array_equal(cli_frames, gui_frames)
    assert np.array_equal(cli_frames, expected)
    assert not list(cli_output.glob(".ptm-job-*"))
    assert not list(gui_output.glob(".ptm-job-*"))
