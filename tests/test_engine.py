from pathlib import Path

import pytest

from timelapse_maker.engine import RenderSettings, crop_filter, ffmpeg_command, find_sequences, output_path, scale_filter, video_filters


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
