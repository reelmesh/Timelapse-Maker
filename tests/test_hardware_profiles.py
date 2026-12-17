from dataclasses import asdict
import json
from pathlib import Path

import pytest

from timelapse_maker import native, presets
from timelapse_maker.engine import (
    CODECS, CODEC_FAMILIES, CODEC_PROFILES, RenderSettings, Sequence,
    delivery_profiles, ffmpeg_command, render_settings_from_dict,
)
from timelapse_maker.project import Project, load_project, save_project
from timelapse_maker.project import PROJECT_VERSION


PROFILES = [
    ("h264_nvenc_mp4", "h264_nvenc", "yuv420p", "high", "h264_mp4"),
    ("h265_nvenc_mp4", "hevc_nvenc", "yuv420p", "main", "h265_mp4"),
    ("h265_nvenc_10bit_mp4", "hevc_nvenc", "p010le", "main10", "h265_mp4"),
]


@pytest.mark.parametrize("codec_id,encoder,pixel_format,profile,family", PROFILES)
def test_nvenc_catalog_and_commands(tmp_path, monkeypatch, codec_id, encoder, pixel_format, profile, family):
    monkeypatch.setattr(native, "native_executable", lambda: Path("/mock/bin/timelapse-render"))
    monkeypatch.setenv("TIMELAPSE_BACKEND", "cpu")
    settings = RenderSettings(codec_id=codec_id, crf=17)
    sequence = Sequence(tmp_path, "frame", ".tif", 1, 4, (tmp_path / "frame0001.tif",))
    fallback, destination = ffmpeg_command(sequence, tmp_path, settings)
    command = native.native_command(sequence, settings, destination, fallback)
    options = {command[i + 1]: command[i + 2] for i, value in enumerate(command) if value == "--option"}
    assert options == {"cq": "17", "preset": "p5", "rc": "vbr", "b": "0", "surfaces": "8", "rc-lookahead": "0", "bf": "0", "gpu": "0", "profile": profile}
    assert "-crf" not in fallback
    for key, value in (("-cq", "17"), ("-c:v", encoder), ("-pix_fmt", pixel_format),
                       ("-preset", "p5"), ("-rc", "vbr"), ("-b:v", "0"), ("-surfaces", "8"),
                       ("-rc-lookahead", "0"), ("-bf", "0"), ("-gpu", "0"), ("-profile:v", profile)):
        assert fallback[fallback.index(key) + 1] == value
    assert command[command.index("--encoder") + 1] == encoder
    assert command[command.index("--pixel-format") + 1] == pixel_format
    assert command[command.index("--backend") + 1] == "cpu"
    assert destination.suffix == ".mp4"
    row = next(row for row in delivery_profiles() if row["id"] == codec_id)
    assert row["hardware"] is True and row["quality"] == "cq"
    assert row["family"] == CODEC_FAMILIES[codec_id] == family
    assert "NVIDIA" in row["label"] and "NVIDIA NVENC" in CODEC_PROFILES[codec_id]


@pytest.mark.parametrize("codec_id", [profile[0] for profile in PROFILES])
def test_nvenc_schema14_and_delivery_preset_roundtrip(tmp_path, codec_id):
    settings = RenderSettings(codec_id=codec_id, crf=19)
    project = Project(settings=settings)
    path = tmp_path / "hardware.tlmaker"
    save_project(project, path)
    assert load_project(path) == project
    assert json.loads(path.read_text())["version"] == PROJECT_VERSION
    assert "cq" not in asdict(settings)
    preset_path = presets.save_export_preset("NVIDIA", settings, directory=tmp_path / "presets")
    preset = presets.load_export_preset(preset_path.stem, preset_path.parent)
    assert presets.apply_export_preset(RenderSettings(), preset) == settings


@pytest.mark.parametrize("quality", [-1, 52, 63, True, 17.5])
def test_nvenc_rejects_invalid_cq(quality):
    with pytest.raises(ValueError, match="CQ must be an integer from 0 to 51"):
        render_settings_from_dict({"codec_id": "h264_nvenc_mp4", "crf": quality})


@pytest.mark.parametrize("quality", [0, 1, 51])
def test_nvenc_accepts_cq_boundaries(quality):
    assert render_settings_from_dict({"codec_id": "h264_nvenc_mp4", "crf": quality}).crf == quality


def test_hardware_profiles_leave_software_defaults_unchanged():
    assert RenderSettings().codec_id == "h264_mp4"
    assert CODECS["h264_mp4"].preset == CODECS["h265_mp4"].preset == "medium"
    assert CODECS["h264_mp4"].quality == "crf"
    assert CODECS["ffv1_mkv"].quality == "fixed"
    assert [row["id"] for row in delivery_profiles() if row["hardware"]] == [row[0] for row in PROFILES]


def test_gui_nvenc_quality_label_save_reopen_and_undo(tmp_path, monkeypatch):
    from timelapse_maker import app
    from test_relink_ui import window_for_test, settle
    from test_m3_viewer import snapshot
    if app.Gdk.Display.get_default() is None:
        pytest.skip("requires guarded Wayland")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    window = window_for_test(full=True)
    try:
        window.tabs["Export"].set_active(True); settle()
        original = window.history.current
        window.export_profile.set_active_id("h264_nvenc_mp4"); settle()
        assert window._settings().codec_id == "h264_nvenc_mp4"
        assert window.quality_label.get_label() == "Quality (CQ)"
        assert "NVIDIA NVENC" in window.encoding_note.get_label()
        assert window.history.undo() == original
        window._apply_project(window.history.redo()); settle()
        window.crf.set_value(19); settle()
        path = tmp_path / "hardware.tlmaker"
        save_project(window._project_from_ui(), path)
        window._apply_project(load_project(path)); settle()
        assert window._settings().codec_id == "h264_nvenc_mp4"
        assert window._settings().crf == 19
        assert window.quality_label.get_label() == "Quality (CQ)"
        window.advanced_encoding.set_expanded(True); settle()
        snapshot(window, tmp_path / "nvenc-quality.png")
        window.export_profile.set_active_id("h264_mp4"); settle()
        assert window.quality_label.get_label() == "Quality (CRF)"
    finally:
        window._stop_background_work(); window.destroy(); settle()
