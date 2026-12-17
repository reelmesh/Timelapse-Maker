from pathlib import Path
import shutil
import subprocess

import pytest

from timelapse_maker.naming import LEGACY_TEMPLATE
from timelapse_maker.engine import RenderSettings, crop_filter, ffmpeg_command, find_sequences, output_path, render_settings_from_dict, retime_filter, retime_source_position, scale_filter, video_filters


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

    path = output_path(sequence, tmp_path / "out", RenderSettings(codec_id=codec_id), LEGACY_TEMPLATE)

    assert path.name.endswith(suffix)
    assert codec_id in path.name


def test_output_paths_distinguish_source_directories_with_a_shared_basename(tmp_path: Path) -> None:
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first_dir.mkdir()
    second_dir.mkdir()
    touch(first_dir / "P0001.JPG")
    touch(second_dir / "P0001.JPG")
    settings = RenderSettings(output_basename="batch")

    first = output_path(find_sequences(first_dir)[0], tmp_path / "out", settings, LEGACY_TEMPLATE)
    second = output_path(find_sequences(second_dir)[0], tmp_path / "out", settings, LEGACY_TEMPLATE)

    assert first != second


def test_output_paths_distinguish_prefixes_with_the_same_start_frame(tmp_path: Path) -> None:
    touch(tmp_path / "A0001.JPG")
    touch(tmp_path / "B0001.JPG")
    sequences = find_sequences(tmp_path)

    paths = {output_path(sequence, tmp_path / "out", RenderSettings(output_basename="batch"), LEGACY_TEMPLATE) for sequence in sequences}

    assert len(paths) == 2


def test_scaling_filter_custom_validation() -> None:
    assert scale_filter(RenderSettings(scale="1080p")) == "scale=1920:-2:flags=lanczos"
    assert scale_filter(RenderSettings(scale="custom")) == ""
    with pytest.raises(ValueError):
        scale_filter(RenderSettings(scale="custom", custom_width=1, custom_height=1080))


def test_crop_filter_is_default_off_and_validated() -> None:
    assert crop_filter(RenderSettings()) == ""
    assert crop_filter(RenderSettings(crop_enabled=True, crop_x=10, crop_y=20, crop_width=100, crop_height=200)) == "crop=100:200:10:20:exact=1"
    with pytest.raises(ValueError):
        crop_filter(RenderSettings(crop_enabled=True, crop_width=1, crop_height=200))


def test_video_filters_order_crop_before_scale_and_format() -> None:
    settings = RenderSettings(crop_enabled=True, crop_width=100, crop_height=200, scale="1080p")

    assert video_filters(settings, "yuv420p") == ["fps=24", "crop=100:200:0:0:exact=1", "scale=1920:-2:flags=lanczos", "format=yuv420p"]


def test_ffmpeg_command_limits_input_without_capping_retimed_output(tmp_path: Path) -> None:
    for name in ["P0001.JPG", "P0002.JPG"]:
        touch(tmp_path / name)
    sequence = find_sequences(tmp_path)[0]

    settings = RenderSettings(codec_id="h264_mp4", retime_enabled=True, retime_speed=0.5)
    command, destination = ffmpeg_command(sequence, tmp_path / "out", settings)

    assert "-start_number" in command
    assert "1" in command
    assert "-vframes" not in command
    assert command.index("-t") < command.index("-i")
    assert float(command[command.index("-t") + 1]) == pytest.approx(sequence.frame_count / settings.input_fps)
    assert "fps=24" in command[command.index("-vf") + 1]
    assert "-r" not in command
    assert str(tmp_path / "P%04d.JPG") in command
    assert destination.suffix == ".mp4"


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg tools are unavailable")
def test_slow_retime_keeps_every_source_frame(tmp_path: Path) -> None:
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=16x16:rate=24",
            "-frames:v", "10", str(tmp_path / "P%04d.png"),
        ],
        check=True,
    )
    sequence = find_sequences(tmp_path)[0]
    command, destination = ffmpeg_command(
        sequence,
        tmp_path,
        RenderSettings(input_fps=24, output_fps=24, retime_enabled=True, retime_speed=0.5),
    )

    subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    frames = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=nb_frames",
            "-of", "default=nokey=1:noprint_wrappers=1", str(destination),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    assert frames.stdout.strip() == "20"


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg tools are unavailable")
def test_curved_retimes_keep_the_requested_duration(tmp_path: Path) -> None:
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=16x16:rate=24",
            "-frames:v", "10", str(tmp_path / "P%04d.png"),
        ],
        check=True,
    )
    sequence = find_sequences(tmp_path)[0]

    for preset in ("ease_in", "ease_out", "ease_in_out", "bullet_time"):
        for speed, expected_frames in ((1.0, "10"), (0.5, "20")):
            command, destination = ffmpeg_command(
                sequence,
                tmp_path,
                RenderSettings(retime_enabled=True, retime_preset=preset, retime_speed=speed),
            )
            subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            frames = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=nb_frames",
                    "-of", "default=nokey=1:noprint_wrappers=1", str(destination),
                ],
                check=True,
                capture_output=True,
                text=True,
            )

            assert frames.stdout.strip() == expected_frames, (preset, speed)


@pytest.mark.parametrize(
    ("codec_id", "option", "preset"),
    [("h264_mp4", "-preset", "medium"), ("h265_mp4", "-preset", "medium"), ("vp9_webm", "-deadline", "good")],
)
def test_ffmpeg_command_uses_codec_encoder_preset(tmp_path: Path, codec_id: str, option: str, preset: str) -> None:
    touch(tmp_path / "P0001.JPG")
    sequence = find_sequences(tmp_path)[0]

    command, _ = ffmpeg_command(sequence, tmp_path / "out", RenderSettings(codec_id=codec_id))

    assert command[command.index(option) + 1] == preset


def test_old_encoder_preset_setting_is_ignored() -> None:
    assert render_settings_from_dict({"preset": "slow"}) == RenderSettings()


@pytest.mark.parametrize(
    "data",
    [
        {"codec_id": []},
        {"retime_preset": {}},
        {"custom_width": -1},
        {"crop_height": 1},
    ],
)
def test_render_settings_rejects_invalid_stored_values(data: dict) -> None:
    with pytest.raises(ValueError):
        render_settings_from_dict(data)


def test_default_and_unity_use_the_same_explicit_output_clock() -> None:
    default = retime_filter(RenderSettings(), 100, 24.0)
    assert default == retime_filter(RenderSettings(retime_enabled=True), 100, 24.0)
    assert default.endswith("trim=end_frame=100")


def test_retime_filter_emits_output_tick_timestamps() -> None:
    settings = RenderSettings(retime_enabled=True, retime_speed=2.0)
    graph = retime_filter(settings, 100, 24.0)
    assert "setpts=floor(N*24.0/24.0/2.0+0.5)" in graph
    assert graph.endswith("trim=end_frame=50")
    assert video_filters(settings, "yuv420p", retime=graph) == [graph, "format=yuv420p"]


def test_retime_curve_preset_builds_variable_setpts() -> None:
    settings = RenderSettings(retime_enabled=True, retime_preset="ease_in_out")
    expr = retime_filter(settings, 100, 24.0)
    assert expr.startswith("settb=expr=1/24.0,setpts=floor(")
    assert "if(lt(N/99" in expr
    assert "\\," in expr
    assert "tpad=stop_mode=clone" in expr
    assert "fps=24.0,trim=end_frame=100" in expr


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

    plain = output_path(sequence, tmp_path / "out", RenderSettings(), LEGACY_TEMPLATE)
    retimed = output_path(sequence, tmp_path / "out", RenderSettings(retime_enabled=True, retime_speed=3.0), LEGACY_TEMPLATE)
    curved = output_path(sequence, tmp_path / "out", RenderSettings(retime_enabled=True, retime_preset="bullet_time"), LEGACY_TEMPLATE)

    assert "_rt3" in retimed.name
    assert "_rtbullet_time" in curved.name
    assert "_rt" not in plain.name


def test_scan_tree_is_cancellable_and_keeps_one_level_order(tmp_path):
    from concurrent.futures import CancelledError
    from timelapse_maker.engine import scan_tree
    import pytest
    for folder in (tmp_path, tmp_path / 'b', tmp_path / 'a', tmp_path / 'a' / 'deeper'):
        folder.mkdir(exist_ok=True)
        for name in ('A003.jpg', 'A001.jpg', 'A002.jpg', 'A005.jpg', 'A001.png', 'notes.txt'):
            (folder / name).touch()
    result = scan_tree(tmp_path)
    assert [seq.directory for seq in result] == [tmp_path] * 3 + [tmp_path / 'a'] * 3 + [tmp_path / 'b'] * 3
    assert [(seq.suffix, seq.first_number, seq.frame_count) for seq in result[:3]] == [('.jpg', 1, 3), ('.png', 1, 1), ('.jpg', 5, 1)]
    calls = 0
    def cancelled():
        nonlocal calls
        calls += 1
        return calls >= 7
    with pytest.raises(CancelledError):
        scan_tree(tmp_path, cancelled)
    assert calls == 7
    assert scan_tree(tmp_path / 'absent') == []


def test_fallback_preserves_stored_raster_before_crop_and_retime(tmp_path):
    from timelapse_maker.engine import STORED_RASTER_FILTER
    (tmp_path / 'A001.png').touch()
    sequence, = find_sequences(tmp_path)
    command, _ = ffmpeg_command(sequence, tmp_path / 'out', RenderSettings(
        crop_enabled=True, crop_x=2, crop_y=3, crop_width=8, crop_height=6))
    assert command.index('-noautorotate') < command.index('-i')
    assert command.index('-display_rotation:v:0') < command.index('-i')
    assert command[command.index('-display_rotation:v:0') + 1] == '0'
    filters = command[command.index('-vf') + 1]
    assert filters.startswith(STORED_RASTER_FILTER + ',')
    assert 'crop=8:6:2:3:exact=1' in filters
