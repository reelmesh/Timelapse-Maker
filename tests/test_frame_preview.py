from dataclasses import replace
from pathlib import Path
import struct
import threading
import zlib

import pytest

from timelapse_maker import preview
from timelapse_maker.engine import RenderSettings, Sequence, TimingMap
from timelapse_maker.project import Crop, Project, SequenceRef, Timing
from test_native import native_binary, rgb16_sequence


def png(width=8, height=6, depth=16):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\0" + b"\0" * width * 6) * height)) + chunk(b"IEND", b""))


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    binary = tmp_path / "native"
    binary.write_text("")
    binary.chmod(0o700)
    monkeypatch.setenv("TIMELAPSE_RENDERER", str(binary))
    frames = tuple(tmp_path / f"A{index:03}.png" for index in range(5))
    for frame in frames:
        frame.write_bytes(png())
    sequence = Sequence(tmp_path, "A", ".png", 0, 3, frames)
    ref = SequenceRef.of(sequence)
    project = Project(settings=RenderSettings(codec_id="ffv1_mkv"), selected_sequences=(ref,),
        crops=((ref, Crop(True, 2, 0, 4, 4)),),
        timings=((ref, Timing(trim_start=1, trim_end=3, retime_enabled=True,
                              retime_speed=.5, hold_seconds=2 / 24)),))
    return project, sequence


class Runner:
    def __init__(self, payload=None, code=0, dimensions=True, canvas=(8, 6)):
        self._cancelled = threading.Event()
        self.commands = []
        self.payload = png() if payload is None else payload
        self.code, self.dimensions = code, dimensions
        self.canvas = canvas

    def run(self, command, total=None, progress=None, log=None):
        self.commands.append(command)
        destination = Path(command[command.index("--output") + 1])
        destination.write_bytes(self.payload)
        if progress:
            progress(1, 1)
        if log:
            width, height = self.canvas
            log(f"processing_backend=cpu output={width}x{height} source_size=8x6" if self.dimensions else "worker error")
        return self.code


@pytest.mark.parametrize("view", ["source", "output"])
def test_preview_uses_common_time_map_and_source_coordinate_crop(snapshot, tmp_path, view):
    project, sequence = snapshot
    timing = TimingMap(project.settings_for(SequenceRef.of(sequence)), sequence.frame_count)
    runner = Runner()
    events = []
    metadata, image = preview.frame_preview(project, sequence, tmp_path / "cache", runner,
        output_frame=timing.output_frames - 1, view=view, status=lambda *args: events.append(args))
    assert metadata["source_index"] == 3
    assert metadata["source_path"] == str(sequence.frames[3])
    assert metadata["output_frame"] == timing.output_frames - 1
    assert metadata["pixel_format"] == "rgb48be" and metadata["bit_depth"] == 16
    assert (metadata["source_width"], metadata["source_height"], metadata["width"], metadata["height"]) == (8, 6, 8, 6)
    assert metadata["bytes"] == len(image) and image == png()
    command, = runner.commands
    assert command[command.index("--input") + 1] == str(sequence.frames[3])
    assert command[command.index("--frames") + 1] == "1"
    assert command[command.index("--backend") + 1] == "cpu"
    filters = command[command.index("--filter") + 1]
    assert ("crop=4:4:2:0:exact=1" in filters) == (view == "output")
    assert command[command.index("--crop-width") + 1] == ("4" if view == "output" else "0")
    assert "1152" in filters and "setpts" not in filters
    assert events[-1][-2:] == (1, 1)
    assert not list((tmp_path / "cache").iterdir())


def test_output_preview_applies_delivery_scale_before_transport_bound(snapshot, tmp_path):
    project, sequence = snapshot
    project = replace(project, settings=replace(project.settings, scale="custom", custom_width=10, custom_height=6))
    runner = Runner()
    preview.frame_preview(project, sequence, tmp_path / "cache", runner)
    filters = runner.commands[0][runner.commands[0].index("--filter") + 1]
    assert filters.startswith("crop=4:4:2:0:exact=1,scale=10:6:flags=lanczos,scale=")


@pytest.mark.parametrize("view", ["source", "output"])
def test_deflicker_uses_trimmed_curve_offset_and_always_closes(snapshot, tmp_path, monkeypatch, view):
    project, sequence = snapshot
    ref = SequenceRef.of(sequence)
    project = replace(project, timings=((ref, replace(project.timings[0][1], deflicker_enabled=True)),))
    events = []
    class Exposure:
        curve = "curve"
        def prepare(self, seq, settings, root, runner, progress):
            assert seq == sequence and settings.trim_start == 1
            assert root.is_relative_to(tmp_path / "cache")
            events.append("prepare")
            progress(3, 3)
        def verify(self, runner): events.append("verify")
        def index_of(self, path):
            assert path == sequence.frames[3]
            return 2
        def close(self): events.append("close")
    def attach(command, curve, *, start):
        assert start == 2 and curve == "curve"
        events.append("attach")
        return command + ["--exposure-file", curve, "--exposure-start", str(start)]
    monkeypatch.setattr(preview, "ExposureSession", Exposure)
    monkeypatch.setattr(preview, "with_exposure", attach)
    runner = Runner()
    preview.frame_preview(project, sequence, tmp_path / "cache", runner, output_frame=7, view=view)
    assert events == (["prepare", "verify", "attach", "close"] if view == "output" else ["close"])
    assert ("--exposure-file" in runner.commands[0]) == (view == "output")


@pytest.mark.parametrize("failure", ["worker", "header", "truncated", "size", "depth", "bytes", "dimensions"])
def test_preview_rejects_failed_or_unbounded_native_result_and_cleans(snapshot, tmp_path, monkeypatch, failure):
    project, sequence = snapshot
    payload = {"header": b"bad PNG", "truncated": png()[:-7], "size": png(1153, 2),
               "depth": png(depth=8)}.get(failure, png())
    if failure == "bytes":
        monkeypatch.setattr(preview, "MAX_IMAGE_BYTES", 10)
    runner = Runner(payload, code=1 if failure == "worker" else 0, dimensions=failure != "dimensions")
    with pytest.raises(ValueError):
        preview.frame_preview(project, sequence, tmp_path / "cache", runner)
    assert not list((tmp_path / "cache").iterdir())


@pytest.mark.parametrize("frame", [-1, 8, True, .5])
def test_invalid_frame_rejected_before_native_work(snapshot, tmp_path, frame):
    project, sequence = snapshot
    runner = Runner()
    with pytest.raises(ValueError, match="outside"):
        preview.frame_preview(project, sequence, tmp_path / "cache", runner, output_frame=frame)
    assert not runner.commands and not (tmp_path / "cache").exists()


def test_source_missing_queued_cancel_and_invalid_view_are_safe(snapshot, tmp_path):
    project, sequence = snapshot
    runner = Runner()
    with pytest.raises(ValueError, match="view"):
        preview.frame_preview(project, sequence, tmp_path / "cache", runner, view="invalid")
    runner._cancelled.set()
    with pytest.raises(ValueError, match="cancelled"):
        preview.frame_preview(project, sequence, tmp_path / "cache", runner)
    sequence.frames[1].unlink()
    with pytest.raises(ValueError, match="missing"):
        preview.frame_preview(project, sequence, tmp_path / "cache", Runner())
    assert not runner.commands


def test_region_inspection_uses_source_pixels_without_project_edits(snapshot, tmp_path):
    project, sequence = snapshot
    runner = Runner(png(4, 2))
    metadata, image = preview.frame_preview(project, sequence, tmp_path / "cache", runner,
        view="source", region=[1, 2, 4, 2])
    command, = runner.commands
    assert command[command.index("--filter") + 1] == "crop=4:2:1:2:exact=1,format=rgb48be"
    assert command[command.index("--crop-x") + 1] == "1"
    assert command[command.index("--crop-y") + 1] == "2"
    assert command[command.index("--crop-width") + 1] == "4"
    assert command[command.index("--crop-height") + 1] == "2"
    assert metadata["region"] == [1, 2, 4, 2] and metadata["sampling"] == "source-pixels"
    assert (metadata["width"], metadata["height"]) == (4, 2) and image == png(4, 2)
    assert project.crops[0][1] == Crop(True, 2, 0, 4, 4)
    assert not list((tmp_path / "cache").iterdir())


@pytest.mark.parametrize("region", [[], [0, 0, 2], [0, 0, 2, 2, 2], [-1, 0, 2, 2],
                                    [0, 0, 1, 2], [0, 0, 1153, 2], [True, 0, 2, 2], [0, 0, 2.0, 2]])
def test_invalid_region_rejected_before_work(snapshot, tmp_path, region):
    project, sequence = snapshot
    runner = Runner()
    with pytest.raises(ValueError, match="region"):
        preview.frame_preview(project, sequence, tmp_path / "cache", runner, view="source", region=region)
    assert not runner.commands and not (tmp_path / "cache").exists()


def test_source_region_rejects_wrong_worker_geometry(snapshot, tmp_path):
    project, sequence = snapshot
    runner = Runner()
    with pytest.raises(ValueError, match="invalid inspection region"):
        preview.frame_preview(project, sequence, tmp_path / "cache", runner, view="source", region=[0, 0, 4, 2])
    with pytest.raises(ValueError, match="invalid inspection region"):
        preview.frame_preview(project, sequence, tmp_path / "cache", Runner(png(4, 2)), view="source", region=[7, 0, 4, 2])
    assert not list((tmp_path / "cache").iterdir())


@pytest.mark.parametrize("scale, expected", [
    ("original", (320, 201)), ("custom", (511, 313)), ("4k", (3840, 2412)), ("720p", (1280, 804)),
])
def test_output_size_is_the_uncapped_processed_canvas(scale, expected):
    settings = RenderSettings(crop_enabled=True, crop_x=1, crop_y=3, crop_width=320, crop_height=201,
                              scale=scale, custom_width=511, custom_height=313)
    assert preview.output_size(settings, (4592, 2584)) == expected
    with pytest.raises(ValueError, match="Crop extends"):
        preview.output_size(settings, (320, 201))


@pytest.mark.parametrize("size", [(0, 100), (256, 1), (50000, 12), (True, 20)])
def test_output_size_rejects_source_geometry_before_scaling(size):
    with pytest.raises(ValueError, match="Source dimensions"):
        preview.output_size(RenderSettings(scale="4k"), size)


def test_output_region_uses_delivery_pixels_and_keeps_source_crop_and_output_tick(snapshot, tmp_path):
    project, sequence = snapshot
    project = replace(project, settings=replace(project.settings, scale="custom", custom_width=2048, custom_height=2048))
    runner = Runner(png(4, 2), canvas=(2048, 2048))
    region = [2044, 2046, 4, 2]
    metadata, image = preview.frame_preview(project, sequence, tmp_path / "cache", runner,
                                            output_frame=7, region=region)
    command, = runner.commands
    assert command[command.index("--filter") + 1] == (
        "crop=4:4:2:0:exact=1,scale=2048:2048:flags=lanczos,format=gbrp16le,format=rgb48be")
    assert command[command.index("--output-region") + 1] == "2044,2046,4,2"
    assert command[command.index("--crop-x") + 1] == "2"
    assert command[command.index("--crop-width") + 1] == "4"
    assert "--decode-scale" not in command and image == png(4, 2)
    assert metadata["source_index"] == 3 and metadata["output_frame"] == 7
    assert metadata["sampling"] == "output-pixels" and metadata["region"] == region
    assert (metadata["source_width"], metadata["source_height"]) == (8, 6)
    assert (metadata["output_width"], metadata["output_height"]) == (2048, 2048)
    assert (metadata["width"], metadata["height"]) == (4, 2)
    assert not list((tmp_path / "cache").iterdir())


def test_output_region_validates_before_work_and_rejects_inconsistent_results(snapshot, tmp_path):
    project, sequence = snapshot
    runner = Runner()
    with pytest.raises(ValueError, match="region is outside"):
        preview.frame_preview(project, sequence, tmp_path / "cache", runner, region=(1, 0, 4, 2))
    assert not runner.commands
    with pytest.raises(ValueError, match="inconsistent output"):
        preview.frame_preview(project, sequence, tmp_path / "cache", Runner(png(4, 2)), region=(0, 0, 4, 2))
    with pytest.raises(ValueError, match="invalid inspection region"):
        preview.frame_preview(project, sequence, tmp_path / "cache", Runner(canvas=(4, 4)), region=(0, 0, 4, 2))
    assert not list((tmp_path / "cache").iterdir())


def test_processed_region_keeps_clipped_temporal_neighbours_and_animation_position(snapshot, tmp_path):
    project, sequence = snapshot
    ref = SequenceRef.of(sequence)
    project = replace(project, settings=replace(project.settings, pan_zoom_enabled=True,
                      pan_zoom_start=(2, 0, 4, 4), pan_zoom_end=(3, 1, 2, 2)),
                      timings=((ref, Timing(trim_cuts=((1, 2),), retime_enabled=True, retime_speed=.5,
                                            denoise_enabled=True, denoise_frames=5)),))
    runner = Runner(png(2, 2), canvas=(4, 4))
    metadata, _ = preview.frame_preview(project, sequence, tmp_path / "cache", runner,
                                        output_frame=2, region=(1, 1, 2, 2))
    command, = runner.commands
    assert metadata["source_index"] == 2
    assert command[command.index("--start") + 1] == "2"
    assert command[command.index("--frames") + 1] == "3"
    assert command[command.index("--denoise-centre") + 1] == "0"
    assert command[command.index("--pan-frame") + 1] == "2"
    assert command[command.index("--gpu-filter") + 1] == "format=rgb48be"


def test_native_region_is_exact_source_pixel_subset(native_binary, tmp_path):
    """Media integration: only the primary's guarded media queue may run this."""
    np = pytest.importorskip("numpy")
    from test_native import _matrix_icc, _profiled_png, pixels
    from timelapse_maker.runner import FFmpegRunner
    path = tmp_path / "A000.png"
    y, x = np.mgrid[:64, :96]
    values = np.stack((x * 400 + y * 50, x * 120 + y * 500, x * 200 + y * 100), axis=-1).astype("uint16")
    _profiled_png(path, values, _matrix_icc(False))
    sequence = Sequence(tmp_path, "A", ".png", 0, 3, (path,))
    project = Project().with_clips((SequenceRef.of(sequence),))
    _, full = preview.frame_preview(project, sequence, tmp_path / "cache", FFmpegRunner(), view="source")
    metadata, tile = preview.frame_preview(project, sequence, tmp_path / "cache", FFmpegRunner(),
                                         view="source", region=[11, 7, 32, 24])
    full_path, tile_path = tmp_path / "full.png", tmp_path / "tile.png"
    full_path.write_bytes(full); tile_path.write_bytes(tile)
    assert metadata["region"] == [11, 7, 32, 24]
    assert np.array_equal(pixels(full_path, 96, 64)[0][7:31, 11:43], pixels(tile_path, 32, 24)[0])
    assert not list((tmp_path / "cache").iterdir())


@pytest.mark.parametrize("stage", ["scale", "pan", "spatial", "neutral-piece"])
def test_native_output_regions_stitch_to_the_lossless_export(rgb16_sequence, tmp_path, stage):
    """CPU reference. Odd boundaries cross the centre of both the warp field and the spot repair."""
    np = pytest.importorskip("numpy")
    from test_native import pixels
    from timelapse_maker.native import native_command
    from timelapse_maker.runner import FFmpegRunner

    sequence, _ = rgb16_sequence
    spatial = stage == "spatial"
    settings = RenderSettings(
        codec_id="ffv1_mkv", crop_enabled=True, crop_x=8, crop_y=8, crop_width=80, crop_height=48,
        scale="custom", custom_width=64, custom_height=38, trim_cuts=((1, 2),), retime_enabled=True,
        retime_speed=.5, hold_seconds=2 / 24, pan_zoom_enabled=stage in {"pan", "spatial"},
        pan_zoom_start=(8, 8, 80, 48), pan_zoom_end=(28, 20, 40, 24),
        denoise_enabled=spatial, denoise_frames=3, spots_enabled=spatial, spots=((48., 32., 4.),),
        lens_manual_enabled=spatial, lens_manual_amount=.04, straighten_enabled=spatial, straighten_angle=2.,
        warp_enabled=spatial, warp_points=((.5, .5, .04, -.03),),
        transform_enabled=spatial or stage == "neutral-piece",
        transform_pieces=((1, 0., 0., 1.05, 1.05, 2., False, False, True),),
    )
    tick = 0 if stage == "neutral-piece" else 3
    project = Project(settings=settings, selected_sequences=(SequenceRef.of(sequence),))
    reference = tmp_path / "result.mkv"
    logs = []
    assert FFmpegRunner().run(native_command(sequence, settings, reference, []), on_log=logs.append) == 0, logs
    full = pixels(reference, 64, 38)[tick]
    assert np.any(full % 257)    # the test image carries actual 16-bit detail
    stitched = np.empty_like(full)
    for x, w in ((0, 31), (31, 33)):
        for y, h in ((0, 17), (17, 21)):
            metadata, data = preview.frame_preview(project, sequence, tmp_path / "cache", FFmpegRunner(),
                                                   output_frame=tick, region=(x, y, w, h))
            assert metadata["source_index"] == (0 if tick == 0 else 2) and metadata["output_frame"] == tick
            assert metadata["sampling"] == "output-pixels"
            assert metadata["bytes"] <= preview.MAX_IMAGE_BYTES
            tile = tmp_path / f"tile-{x}-{y}.png"
            tile.write_bytes(data)
            stitched[y:y+h, x:x+w] = pixels(tile, w, h)[0]
    assert np.array_equal(stitched, full), np.abs(stitched.astype(int) - full).max()


def test_native_output_region_matches_jpeg_crop_and_scale(native_binary, tmp_path):
    """Without an ICC profile the source reaches the scaler in subsampled YUV."""
    image = pytest.importorskip("PIL.Image")
    np = pytest.importorskip("numpy")
    from test_native import pixels, render
    from timelapse_maker.engine import find_sequences
    from timelapse_maker.runner import FFmpegRunner

    y, x = np.mgrid[:64, :96]
    samples = np.stack((x * 19 + y * 5, y * 41, x * 7), axis=-1).astype("uint8")
    image.fromarray(samples).save(tmp_path / "A000.jpg", quality=94, subsampling=2)
    sequence, = find_sequences(tmp_path)
    settings = RenderSettings(codec_id="ffv1_mkv", crop_enabled=True, crop_x=5, crop_y=3,
                              crop_width=80, crop_height=56, scale="custom", custom_width=66, custom_height=48)
    project = Project(settings=settings, selected_sequences=(SequenceRef.of(sequence),))
    code, reference, logs, _ = render(sequence, tmp_path, settings)
    assert code == 0, logs
    _, data = preview.frame_preview(project, sequence, tmp_path / "cache", FFmpegRunner(),
                                    region=(13, 9, 53, 39))
    tile = tmp_path / "tile.png"
    tile.write_bytes(data)
    assert np.array_equal(pixels(tile, 53, 39)[0], pixels(reference, 66, 48)[0, 9:, 13:])


def test_native_output_region_at_transport_limit(rgb16_sequence, native_binary, tmp_path):
    import json
    import subprocess
    from timelapse_maker.runner import FFmpegRunner

    capabilities = json.loads(subprocess.check_output([native_binary, "--capabilities"], timeout=5))
    side = preview.MAX_PREVIEW_SIZE
    assert capabilities["output_region_max"] == side
    assert capabilities["output_region_bytes"] == preview.MAX_IMAGE_BYTES
    assert capabilities["output_region_backend"] == "cpu"
    sequence, _ = rgb16_sequence
    settings = RenderSettings(scale="custom", custom_width=side + 4, custom_height=side + 4)
    project = Project(settings=settings, selected_sequences=(SequenceRef.of(sequence),))
    metadata, data = preview.frame_preview(project, sequence, tmp_path / "cache", FFmpegRunner(),
                                            region=(4, 4, side, side))
    assert (metadata["width"], metadata["height"]) == (side, side)
    assert metadata["bytes"] == len(data) <= preview.MAX_IMAGE_BYTES
    assert not list((tmp_path / "cache").iterdir())


@pytest.mark.parametrize("region, reduced", [
    ("0,0,1153,2", False), ("95,63,2,2", False), ("0,0,8,2", True),
])
def test_native_output_regions_refuse_invalid_requests_before_publication(rgb16_sequence, tmp_path, region, reduced):
    from timelapse_maker.native import still_preview_command
    from timelapse_maker.runner import FFmpegRunner

    sequence, _ = rgb16_sequence
    destination = tmp_path / "existing.png"
    destination.write_bytes(b"untouched")
    command = still_preview_command(sequence.frames[0], destination, decode_scale=2 if reduced else 1)
    logs = []
    assert FFmpegRunner().run([*command, "--output-region", region], on_log=logs.append) != 0
    assert "output region" in "\n".join(logs)
    assert destination.read_bytes() == b"untouched" and not list(tmp_path.glob(".ptm-job-*"))


@pytest.mark.parametrize("corrected", [False, True])
def test_native_frame_preview_matches_export_and_source_reference(native_binary, tmp_path, corrected):
    """Media integration: run only in the primary agent's guarded native queue."""
    np = pytest.importorskip("numpy")
    from test_native import _matrix_icc, _profiled_png, pixels
    from timelapse_maker.engine import find_sequences
    from timelapse_maker.rendering import render_project
    from timelapse_maker.runner import FFmpegRunner
    root = tmp_path / "photos"
    root.mkdir()
    y, x = np.mgrid[:64, :96]
    for index in range(5):
        values = np.stack((x * 300 + y * 50 + 5000 + index * 2500,
                           x * 100 + y * 300 + 5000 + index * 1700,
                           x * 130 + y * 90 + 10000 + index * 1200), axis=-1).astype("uint16")
        _profiled_png(root / f"A{index:03}.png", values, _matrix_icc(False))
    sequence, = find_sequences(root)
    ref = SequenceRef.of(sequence)
    project = Project(input_folder=str(root), settings=RenderSettings(codec_id="ffv1_mkv"),
        selected_sequences=(ref,), crops=((ref, Crop(True, 8, 4, 80, 48)),),
        timings=((ref, Timing(trim_start=1, trim_end=3, retime_enabled=True, retime_speed=.5,
                              hold_seconds=2 / 24, deflicker_enabled=corrected, deflicker_window=3)),))
    result = render_project(project, [sequence], tmp_path / "out", FFmpegRunner(), tmp_path / "cache")
    assert result.success, result.message
    metadata, data = preview.frame_preview(project, sequence, tmp_path / "cache", FFmpegRunner(), output_frame=7)
    output = tmp_path / "preview.png"
    output.write_bytes(data)
    assert (metadata["width"], metadata["height"]) == (80, 48)
    last = pixels(result.completed[0], 80, 48)[-1]
    assert np.array_equal(pixels(output, 80, 48)[0], last)
    edge_meta, edge = preview.frame_preview(project, sequence, tmp_path / "cache", FFmpegRunner(),
                                            output_frame=7, region=(51, 35, 29, 13))
    output.write_bytes(edge)
    assert edge_meta["source_index"] == 3
    assert np.array_equal(pixels(output, 29, 13)[0], last[35:, 51:])
    source_meta, source_data = preview.frame_preview(project, sequence, tmp_path / "cache", FFmpegRunner(),
                                                    output_frame=7, view="source")
    source_output = tmp_path / "source.png"
    source_output.write_bytes(source_data)
    assert source_meta["source_index"] == metadata["source_index"] == 3
    neutral = Project(settings=RenderSettings(codec_id="ffv1_mkv", trim_start=3, trim_end=3), selected_sequences=(ref,))
    reference = render_project(neutral, [sequence], tmp_path / "source-reference", FFmpegRunner(), tmp_path / "cache")
    assert reference.success, reference.message
    assert np.array_equal(pixels(source_output, 96, 64)[0], pixels(reference.completed[0], 96, 64)[0])
    assert not list((tmp_path / "cache").iterdir())
