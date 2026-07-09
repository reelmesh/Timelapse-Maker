from pathlib import Path

import pytest

from timelapse_maker.engine import RenderSettings, crop_filter, ffmpeg_command, find_sequences, output_path, retime_filter, retime_source_position, scale_filter, video_filters


def touch(path: Path) -> None:
    path.write_bytes(b"x")


def test_numeric_filename_matching_with_prefix_suffix(tmp_path: Path) -> None:
    touch(tmp_path / "P0001.JPG")
    touch(tmp_path / "notes.txt")

    sequences = find_sequences(tmp_path)

    assert len(sequences) == 1
    assert sequences[0].prefix == "P"
    assert sequences[0].suffix == ".JPG"
    assert sequences[0].frame_count == 1


def test_multiple_contiguous_sequences_in_one_directory(tmp_path: Path) -> None:
    for name in ["IMG_0001.jpg", "IMG_0002.jpg", "IMG_0010.jpg", "IMG_0011.jpg"]:
        touch(tmp_path / name)

    sequences = find_sequences(tmp_path)

    assert [seq.frame_count for seq in sequences] == [2, 2]
    assert [seq.first_number for seq in sequences] == [1, 10]


def test_gap_splits_sequence(tmp_path: Path) -> None:
    for name in ["A001.png", "A002.png", "A004.png"]:
        touch(tmp_path / name)

    assert [seq.first_number for seq in find_sequences(tmp_path)] == [1, 4]


@pytest.mark.parametrize(
    ("codec_id", "suffix"),
    [("h264_mp4", ".mp4"), ("h265_mp4", ".mp4"), ("vp9_webm", ".webm"), ("prores_mov", ".mov"), ("dnxhr_mov", ".mov")],
)
def test_output_filename_generation(tmp_path: Path, codec_id: str, suffix: str) -> None:
    touch(tmp_path / "P0001.JPG")
    sequence = find_sequences(tmp_path)[0]

    path = output_path(sequence, tmp_path / "out", RenderSettings(codec_id=codec_id))

    assert path.name.endswith(suffix)
    assert codec_id in path.name


def test_scaling_filter_custom_validation() -> None:
    assert scale_filter(RenderSettings(scale="1080p")) == "scale=1920:-2:flags=lanczos"
    assert scale_filter(RenderSettings(scale="custom")) == ""
    with pytest.raises(ValueError):
        scale_filter(RenderSettings(scale="custom", custom_width=1, custom_height=1080))


def test_crop_filter_is_default_off_and_validated() -> None:
    assert crop_filter(RenderSettings()) == ""
    assert crop_filter(RenderSettings(crop_enabled=True, crop_x=10, crop_y=20, crop_width=100, crop_height=200)) == "crop=100:200:10:20"
    with pytest.raises(ValueError):
        crop_filter(RenderSettings(crop_enabled=True, crop_width=1, crop_height=200))


def test_video_filters_order_crop_before_scale_and_format() -> None:
    settings = RenderSettings(crop_enabled=True, crop_width=100, crop_height=200, scale="1080p")

    assert video_filters(settings, "yuv420p") == ["crop=100:200:0:0", "scale=1920:-2:flags=lanczos", "format=yuv420p"]


def test_ffmpeg_command_uses_pattern_and_frame_count(tmp_path: Path) -> None:
    for name in ["P0001.JPG", "P0002.JPG"]:
        touch(tmp_path / name)
    sequence = find_sequences(tmp_path)[0]

    command, destination = ffmpeg_command(sequence, tmp_path / "out", RenderSettings(codec_id="h264_mp4"))

    assert "-start_number" in command
    assert "1" in command
    assert "-vframes" in command
    assert "2" in command
    assert str(tmp_path / "P%04d.JPG") in command
    assert destination.suffix == ".mp4"


def test_retime_filter_off_by_default_and_at_unity() -> None:
    assert retime_filter(RenderSettings(), 100, 24.0) == ""
    assert retime_filter(RenderSettings(retime_enabled=True, retime_speed=1.0), 100, 24.0) == ""


def test_retime_filter_emits_setpts_when_enabled() -> None:
    settings = RenderSettings(retime_enabled=True, retime_speed=2.0)
    assert retime_filter(settings, 100, 24.0) == "setpts=PTS/2"
    assert video_filters(settings, "yuv420p", retime="setpts=PTS/2")[0] == "setpts=PTS/2"


def test_retime_curve_preset_builds_variable_setpts() -> None:
    settings = RenderSettings(retime_enabled=True, retime_preset="ease_in_out")
    expr = retime_filter(settings, 100, 24.0)
    assert expr.startswith("setpts=")
    body = expr[len("setpts="):]
    assert "if(lt(T/" in body and "*TB)" in body  # piecewise-linear time map
    assert "\\," in body  # commas escaped so they don't split the filtergraph
    # linear preset short-circuits to the constant form even when enabled
    assert retime_filter(RenderSettings(retime_enabled=True, retime_preset="linear", retime_speed=2.0), 100, 24.0) == "setpts=PTS/2"


def test_retime_presets_are_valid_time_maps() -> None:
    from timelapse_maker.engine import RETIME_PRESETS

    for pid, (_label, f) in RETIME_PRESETS.items():
        assert f(0) == pytest.approx(0.0, abs=1e-9), f"{pid} must start at 0"
        assert f(1) == pytest.approx(1.0, abs=1e-9), f"{pid} must end at 1"
        ys = [f(i / 32) for i in range(33)]
        assert all(b >= a - 1e-9 for a, b in zip(ys, ys[1:])), f"{pid} must be monotonic non-decreasing"


def test_retime_preview_map_matches_viewer_experience() -> None:
    # the slider scrubs the OUTPUT timeline; linear maps straight to the source frame
    for q in (0.0, 0.25, 0.5, 0.75, 1.0):
        assert retime_source_position("linear", q) == pytest.approx(q)
    # bullet time holds the source near the output midpoint (the freeze)
    hold = [retime_source_position("bullet_time", q) for q in (0.45, 0.5, 0.55)]
    assert max(hold) - min(hold) < 0.02  # source barely moves across the middle = freeze
    # ease in: source lags early (slow start -> accelerate)
    assert retime_source_position("ease_in", 0.25) < 0.25
    assert retime_source_position("ease_in", 0.75) < 0.75


def test_output_path_adds_retime_tag(tmp_path: Path) -> None:
    touch(tmp_path / "P0001.JPG")
    sequence = find_sequences(tmp_path)[0]

    plain = output_path(sequence, tmp_path / "out", RenderSettings())
    retimed = output_path(sequence, tmp_path / "out", RenderSettings(retime_enabled=True, retime_speed=3.0))
    curved = output_path(sequence, tmp_path / "out", RenderSettings(retime_enabled=True, retime_preset="bullet_time"))

    assert "_rt3" in retimed.name
    assert "_rtbullet_time" in curved.name
    assert "_rt" not in plain.name
