from pathlib import Path

import timelapse_maker.proxy as proxy
from timelapse_maker.engine import RenderSettings, find_sequences
from timelapse_maker.proxy import build_preview, preview_frames, preview_ready, preview_spec


def touch(path: Path) -> None:
    path.write_bytes(b"x")


def test_preview_spec_bakes_retime_and_outputs_png_sequence(tmp_path: Path) -> None:
    for name in ["A0001.jpg", "A0002.jpg"]:
        touch(tmp_path / name)
    sequence = find_sequences(tmp_path)[0]

    spec = preview_spec(sequence, RenderSettings(retime_enabled=True, retime_preset="ease_in_out"), tmp_path / "cache")

    vf = spec.command[spec.command.index("-vf") + 1]
    assert "setpts=" in vf  # retime is baked into the transcoded preview
    assert spec.command[-1].endswith(".png")  # outputs a PNG image sequence
    assert str(tmp_path / "A%04d.jpg") in spec.command
    assert preview_frames(spec) == []  # nothing built yet


def test_preview_ready_requires_built_frames_and_matching_meta(tmp_path: Path) -> None:
    touch(tmp_path / "A0001.jpg")
    sequence = find_sequences(tmp_path)[0]
    settings = RenderSettings()
    spec = preview_spec(sequence, settings, tmp_path / "cache")

    assert not preview_ready(spec, sequence, settings)


def test_build_preview_reports_progress(tmp_path: Path, monkeypatch) -> None:
    touch(tmp_path / "A0001.jpg")
    touch(tmp_path / "A0002.jpg")
    sequence = find_sequences(tmp_path)[0]
    settings = RenderSettings()
    spec = preview_spec(sequence, settings, tmp_path / "cache")
    updates: list[tuple[int, int | None]] = []

    class FakeRunner:
        def run(self, command, total_frames=None, on_progress=None, on_log=None):
            if on_progress and total_frames is not None:
                on_progress(1, total_frames)
                on_progress(total_frames, total_frames)
            return 0

    monkeypatch.setattr(proxy, "FFmpegRunner", FakeRunner)

    build_preview(spec, sequence, settings, lambda value, total: updates.append((value, total)))

    assert updates[-1] == (sequence.frame_count, sequence.frame_count)
    assert spec.meta_path.is_file()
