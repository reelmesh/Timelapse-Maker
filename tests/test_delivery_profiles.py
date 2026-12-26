from dataclasses import asdict, replace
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
    ("h265_10bit_mp4", "libx265", "yuv420p10le", "main10", ".mp4"),
    ("vp9_10bit_webm", "libvpx-vp9", "yuv420p10le", "2", ".webm"),
    ("prores_422_mov", "prores_ks", "yuv422p10le", "2", ".mov"),
    ("prores_lt_mov", "prores_ks", "yuv422p10le", "1", ".mov"),
    ("prores_proxy_mov", "prores_ks", "yuv422p10le", "0", ".mov"),
    ("dnxhr_hqx_mov", "dnxhd", "yuv422p10le", "dnxhr_hqx", ".mov"),
    ("prores_4444_mov", "prores_ks", "yuv444p10le", "4", ".mov"),
    ("prores_4444_xq_mov", "prores_ks", "yuv444p10le", "5", ".mov"),
    ("dnxhr_lb_mov", "dnxhd", "yuv422p", "dnxhr_lb", ".mov"),
    ("dnxhr_sq_mov", "dnxhd", "yuv422p", "dnxhr_sq", ".mov"),
    ("dnxhr_444_mov", "dnxhd", "yuv444p10le", "dnxhr_444", ".mov"),
    ("h264_lossless_mp4", "libx264", "yuv444p10le", "high444", ".mp4"),
    ("h265_lossless_mp4", "libx265", "yuv444p10le", "main444-10", ".mp4"),
]


@pytest.mark.parametrize("codec_id,encoder,pixel_format,profile,extension", PROFILES)
def test_profile_commands_match_native_and_ffmpeg(tmp_path, monkeypatch, codec_id, encoder, pixel_format, profile, extension):
    monkeypatch.setattr(native, "native_executable", lambda: Path("/mock/bin/timelapse-render"))
    monkeypatch.setenv("TIMELAPSE_BACKEND", "cpu")
    sequence = Sequence(tmp_path, "frame", ".tif", 1, 4, (tmp_path / "frame0001.tif",))
    settings = RenderSettings(codec_id=codec_id, crf=17)
    fallback, destination = ffmpeg_command(sequence, tmp_path, settings)
    command = native.native_command(sequence, settings, destination, fallback)
    options = {command[i + 1]: command[i + 2] for i, value in enumerate(command) if value == "--option"}
    assert destination.suffix == extension
    assert fallback[fallback.index("-c:v") + 1] == command[command.index("--encoder") + 1] == encoder
    assert fallback[fallback.index("-pix_fmt") + 1] == command[command.index("--pixel-format") + 1] == pixel_format
    assert f"format={pixel_format}" in fallback[fallback.index("-vf") + 1]
    assert f"format={pixel_format}" in command[command.index("--filter") + 1]
    assert fallback[fallback.index("-profile:v") + 1] == options["profile"] == profile
    if CODECS[codec_id].crf is not None:
        assert fallback[fallback.index("-crf") + 1] == options["crf"] == "17"
    else:
        assert "-crf" not in fallback and "crf" not in options
    if encoder == "libvpx-vp9":
        assert options == {"crf": "17", "deadline": "good", "b": "0", "cpu-used": "1", "profile": "2"}
    if codec_id.startswith("prores_4444"):
        assert options == {"profile": profile, "alpha_bits": "0"}
        assert fallback[fallback.index("-alpha_bits") + 1] == "0"
        assert "no alpha" in CODEC_PROFILES[codec_id]
    if "lossless" in codec_id:
        control = {"qp": "0"} if encoder == "libx264" else {"x265-params": "lossless=1:pools=none"}
        assert options == {"preset": "medium", "profile": profile, "tune": "zerolatency", **control}
        assert all(fallback[fallback.index("-" + k) + 1] == v for k, v in control.items())
        assert "10-bit YUV 4:4:4" in CODEC_PROFILES[codec_id]


@pytest.mark.parametrize("codec_id", ["h264_mp4", "h265_mp4", "h265_10bit_mp4"])
def test_legacy_out_of_range_software_quality_can_be_edited_but_never_encoded(tmp_path, codec_id):
    settings = render_settings_from_dict({"codec_id": codec_id, "crf": 52})
    sequence = Sequence(tmp_path, "frame", ".tif", 1, 4, (tmp_path / "frame0001.tif",))
    with pytest.raises(ValueError, match="CRF must be an integer from 0 to 51"):
        ffmpeg_command(sequence, tmp_path, settings)
    with pytest.raises(ValueError, match="CRF must be an integer from 0 to 51"):
        native.native_command(sequence, settings, tmp_path / "test.mp4", [])
    for selected, quality in ((codec_id, 51), ("vp9_webm", 63)):
        command, _ = ffmpeg_command(sequence, tmp_path, replace(settings, codec_id=selected, crf=quality))
        assert command[command.index("-crf") + 1] == str(quality)


def test_unknown_explicit_encoder_never_falls_back_to_h264(tmp_path):
    sequence = Sequence(tmp_path, "frame", ".tif", 1, 4, (tmp_path / "frame0001.tif",))
    settings = RenderSettings(codec_id="no_such_delivery_mode")
    with pytest.raises(ValueError, match="Unknown codec"):
        ffmpeg_command(sequence, tmp_path, settings)
    with pytest.raises(ValueError, match="Unknown codec"):
        native.native_command(sequence, settings, tmp_path / "test.mp4", [])


@pytest.mark.parametrize("codec_id", CODECS)
def test_profile_project_and_delivery_preset_roundtrip(tmp_path, codec_id):
    settings = RenderSettings(codec_id=codec_id, crf=19, output_fps=30,
                              crop_enabled=True, crop_x=4, crop_y=2, crop_width=100, crop_height=50,
                              trim_start=3, hold_seconds=.5, output_basename="retained",
                              retime_enabled=True, retime_speed=2,
                              transform_flip_horizontal=True, lens_manual_amount=.1)
    project = Project(input_folder="offline-input", output_folder="offline-output", settings=settings)
    path = tmp_path / "project.tlmaker"
    save_project(project, path)
    assert load_project(path) == project
    assert json.loads(path.read_text())["version"] == PROJECT_VERSION
    preset_path = presets.save_export_preset("Profile", settings, directory=tmp_path / "presets")
    preset = presets.load_export_preset(preset_path.stem, preset_path.parent)
    assert presets.export_values(preset) == presets.export_values(settings)
    assert set(json.loads(preset_path.read_text())) == set(presets.EXPORT_FIELDS)
    current = replace(settings, codec_id="h264_mp4", crf=23, output_fps=24)
    assert presets.apply_export_preset(current, preset) == settings


def test_catalog_metadata_covers_profiles_and_retains_defaults():
    assert CODECS.keys() == CODEC_FAMILIES.keys() == CODEC_PROFILES.keys()
    assert list(CODECS)[:6] == ["h264_mp4", "h265_mp4", "vp9_webm", "ffv1_mkv", "prores_mov", "dnxhr_mov"]
    assert RenderSettings().codec_id == "h264_mp4"
    assert CODECS["h265_mp4"].pix_fmt == "yuv420p"
    assert CODECS["h265_10bit_mp4"].crf == CODECS["h265_mp4"].crf == 28
    assert CODEC_FAMILIES["h265_10bit_mp4"] == "h265_mp4"
    assert CODECS["prores_mov"].extra == ("-profile:v", "3")
    assert CODECS["dnxhr_mov"].pix_fmt == "yuv422p"
    assert all(base in CODECS and CODEC_FAMILIES[base] == base for base in CODEC_FAMILIES.values())
    assert all(CODEC_PROFILES.values())
    catalog = delivery_profiles()
    assert [row["id"] for row in catalog] == list(CODECS)
    assert catalog[6] == {
        "id": "vp9_10bit_webm", "label": "VP9 Profile 2 WebM", "container": "webm",
        "encoder": "libvpx-vp9", "pixel_format": "yuv420p10le", "family": "vp9_webm",
        "profile": "Profile 2 · 10-bit 4:2:0", "quality": "crf", "hardware": False,
    }
    assert all(row["hardware"] == (row["encoder"] in {"h264_nvenc", "hevc_nvenc"}) for row in catalog)
    assert next(row for row in catalog if row["id"] == "prores_lt_mov")["quality"] == "fixed"


@pytest.mark.parametrize("codec_id", [row[0] for row in PROFILES])
def test_new_profiles_use_existing_settings_validation(codec_id):
    settings = RenderSettings(codec_id=codec_id, crf=17)
    assert render_settings_from_dict(asdict(settings)) == settings
    with pytest.raises(ValueError, match="CRF"):
        render_settings_from_dict({"codec_id": codec_id, "crf": -1})


def test_unknown_profile_rejected_before_overwriting_project(tmp_path):
    path = tmp_path / "project.tlmaker"
    save_project(Project(), path)
    original = path.read_bytes()
    with pytest.raises(ValueError, match="Unknown codec"):
        save_project(Project(settings=RenderSettings(codec_id="h265_unknown_mp4")), path)
    assert path.read_bytes() == original
