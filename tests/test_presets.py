import json

import pytest

from timelapse_maker import _storage
from timelapse_maker import presets
from timelapse_maker.engine import RenderSettings


def test_find_preset_finds_saved_and_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(presets, "preset_dir", lambda: tmp_path)
    presets.save_preset("MyRender", RenderSettings())

    found = presets.find_preset("MyRender")
    assert found is not None and found.is_file()
    assert presets.find_preset("nonexistent") is None


def test_save_preset_preserves_existing_file_when_write_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(presets, "preset_dir", lambda: tmp_path)
    path = tmp_path / "MyRender.json"
    original = '{"codec_id": "h264_mp4"}'
    path.write_text(original, encoding="utf-8")

    def fail_fsync(_fd):
        raise OSError("write failed")

    monkeypatch.setattr(_storage.os, "fsync", fail_fsync)

    with pytest.raises(OSError, match="write failed"):
        presets.save_preset("MyRender", RenderSettings(codec_id="h265_mp4"))

    assert path.read_text(encoding="utf-8") == original
    assert list(tmp_path.iterdir()) == [path]


def test_save_preset_rejects_settings_it_cannot_reload(tmp_path, monkeypatch):
    monkeypatch.setattr(presets, "preset_dir", lambda: tmp_path)

    with pytest.raises(ValueError, match="custom_width"):
        presets.save_preset("Invalid", RenderSettings(custom_width=1))

    assert list(tmp_path.iterdir()) == []


def test_import_legacy_presets_uses_complete_copy(tmp_path, monkeypatch):
    legacy = tmp_path / "old" / "timelapse_presets"
    legacy.mkdir(parents=True)
    source = legacy / "Favorite.json"
    source.write_text('{"codec_id": "h265_mp4"}', encoding="utf-8")
    target = tmp_path / "new"
    target.mkdir()
    monkeypatch.setattr(presets, "preset_dir", lambda: target)

    presets.import_legacy_presets(tmp_path / "old")

    assert (target / source.name).read_text(encoding="utf-8") == source.read_text(encoding="utf-8")
    assert not list(target.glob("*.tmp"))


def test_load_preset_rejects_non_object_json(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("[]", encoding="utf-8")

    with pytest.raises(ValueError, match="JSON object"):
        presets.load_preset(path)


def test_load_preset_rejects_wrong_setting_types(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"input_fps": "fast"}', encoding="utf-8")

    with pytest.raises(ValueError, match="FPS"):
        presets.load_preset(path)

    path.write_text('{"crop_x": null}', encoding="utf-8")
    with pytest.raises(ValueError, match="crop_x"):
        presets.load_preset(path)


@pytest.mark.parametrize(
    ("legacy_index", "codec_id"),
    [
        (0, "h264_mp4"),
        (1, "h265_mp4"),
        (2, "h265_mp4"),
        (3, "vp9_webm"),
        (4, "vp9_webm"),
        (5, "prores_mov"),
        (6, "prores_mov"),
        (7, "dnxhr_mov"),
        (8, "dnxhr_mov"),
    ],
)
def test_load_preset_maps_legacy_codec_families(tmp_path, legacy_index, codec_id):
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps({"codec_choice_idx": legacy_index}), encoding="utf-8")

    assert presets.load_preset(path).codec_id == codec_id


def test_load_preset_migrates_portable_legacy_settings(tmp_path):
    path = tmp_path / "legacy.json"
    path.write_text(
        json.dumps(
            {
                "input_fps": 12.0,
                "output_fps": 30.0,
                "hwaccel_choice_idx": 0,
                "codec_choice_idx": 3,
                "quality_spin_value": 31,
                "scale_type_combo_idx": 6,
                "scale_custom_width_text": "2048",
                "scale_custom_height_text": "1152",
            }
        ),
        encoding="utf-8",
    )

    settings = presets.load_preset(path)

    assert settings.input_fps == 12
    assert settings.output_fps == 30
    assert settings.codec_id == "vp9_webm"
    assert settings.crf == 31
    assert (settings.scale, settings.custom_width, settings.custom_height) == ("custom", 2048, 1152)


def test_load_preset_uses_defaults_for_unsupported_legacy_choices(tmp_path):
    path = tmp_path / "legacy.json"
    path.write_text(
        json.dumps(
            {
                "hwaccel_choice_idx": 1,
                "codec_choice_idx": 1,
                "quality_spin_value": 7,
                "preset_combo_text": "p7",
                "scale_type_combo_idx": 1,
                "scale_percentage_value": 25,
            }
        ),
        encoding="utf-8",
    )

    settings = presets.load_preset(path)

    assert settings.codec_id == "h265_mp4"
    assert settings.crf == RenderSettings().crf
    assert settings.scale == "original"


def test_load_preset_current_keys_win_over_legacy_values(tmp_path):
    path = tmp_path / "mixed.json"
    path.write_text(
        json.dumps(
            {
                "codec_choice_idx": 1,
                "codec_id": "vp9_webm",
                "quality_spin_value": 18,
                "crf": 42,
                "scale_type_combo_idx": 2,
                "scale": "720p",
            }
        ),
        encoding="utf-8",
    )

    settings = presets.load_preset(path)

    assert (settings.codec_id, settings.crf, settings.scale) == ("vp9_webm", 42, "720p")
