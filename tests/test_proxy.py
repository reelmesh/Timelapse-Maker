from pathlib import Path
import subprocess

import pytest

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
            Path(command[-1].replace("%05d", "00001")).write_bytes(b"preview")
            if on_progress and total_frames is not None:
                on_progress(1, total_frames)
                on_progress(total_frames, total_frames)
            return 0

    monkeypatch.setattr(proxy, "FFmpegRunner", FakeRunner)

    build_preview(spec, sequence, settings, lambda value, total: updates.append((value, total)))

    assert updates[-1] == (sequence.frame_count, sequence.frame_count)
    assert spec.meta_path.is_file()


def test_successful_build_removes_only_same_sequence_variants(tmp_path: Path, monkeypatch) -> None:
    first_source = tmp_path / "first"
    second_source = tmp_path / "second"
    first_source.mkdir()
    second_source.mkdir()
    touch(first_source / "A0001.jpg")
    touch(second_source / "B0001.jpg")
    first = find_sequences(first_source)[0]
    second = find_sequences(second_source)[0]
    cache = tmp_path / "cache"
    old_settings = RenderSettings()
    new_settings = RenderSettings(output_fps=30)
    old_spec = preview_spec(first, old_settings, cache)
    new_spec = preview_spec(first, new_settings, cache)
    other_spec = preview_spec(second, old_settings, cache)
    _install_success_runner(monkeypatch)

    build_preview(old_spec, first, old_settings)
    build_preview(other_spec, second, old_settings)
    build_preview(new_spec, first, new_settings)

    assert preview_ready(new_spec, first, new_settings)
    assert not old_spec.meta_path.exists()
    assert preview_frames(old_spec) == []
    assert preview_ready(other_spec, second, old_settings)


def test_failed_rebuild_preserves_current_preview(tmp_path: Path, monkeypatch) -> None:
    touch(tmp_path / "A0001.jpg")
    sequence = find_sequences(tmp_path)[0]
    settings = RenderSettings()
    spec = preview_spec(sequence, settings, tmp_path / "cache")
    _install_success_runner(monkeypatch, b"good")
    build_preview(spec, sequence, settings)
    original_frames = [(path.name, path.read_bytes()) for path in preview_frames(spec)]
    original_meta = spec.meta_path.read_bytes()

    class FailingRunner:
        def run(self, command, total_frames=None, on_progress=None, on_log=None):
            Path(command[-1].replace("%05d", "00001")).write_bytes(b"partial")
            return 1

    monkeypatch.setattr(proxy, "FFmpegRunner", FailingRunner)

    with pytest.raises(subprocess.CalledProcessError):
        build_preview(spec, sequence, settings)

    assert [(path.name, path.read_bytes()) for path in preview_frames(spec)] == original_frames
    assert spec.meta_path.read_bytes() == original_meta
    assert preview_ready(spec, sequence, settings)


def test_mid_commit_failure_restores_current_preview(tmp_path: Path, monkeypatch) -> None:
    touch(tmp_path / "A0001.jpg")
    touch(tmp_path / "A0002.jpg")
    sequence = find_sequences(tmp_path)[0]
    settings = RenderSettings()
    spec = preview_spec(sequence, settings, tmp_path / "cache")
    _install_success_runner(monkeypatch, b"old")
    build_preview(spec, sequence, settings)
    original_frames = [(path.name, path.read_bytes()) for path in preview_frames(spec)]
    original_meta = spec.meta_path.read_bytes()

    class ReplacementRunner:
        def run(self, command, total_frames=None, on_progress=None, on_log=None):
            pattern = command[-1]
            Path(pattern.replace("%05d", "00001")).write_bytes(b"new one")
            Path(pattern.replace("%05d", "00002")).write_bytes(b"new two")
            return 0

    original_replace = Path.replace
    replacements = 0

    def fail_second_frame(source: Path, target: Path) -> Path:
        nonlocal replacements
        if source.name.startswith(f".{spec.meta_path.stem}.tmp_") and source.suffix == ".png":
            replacements += 1
            if replacements == 2:
                raise OSError("replace failed")
        return original_replace(source, target)

    monkeypatch.setattr(proxy, "FFmpegRunner", ReplacementRunner)
    monkeypatch.setattr(Path, "replace", fail_second_frame)

    with pytest.raises(OSError, match="replace failed"):
        build_preview(spec, sequence, settings)

    assert [(path.name, path.read_bytes()) for path in preview_frames(spec)] == original_frames
    assert spec.meta_path.read_bytes() == original_meta
    assert preview_ready(spec, sequence, settings)
    expected_files = [spec.meta_path.name, *(name for name, _ in original_frames)]
    assert sorted(path.name for path in spec.directory.iterdir()) == sorted(expected_files)


def test_failed_variant_keeps_last_good_preview(tmp_path: Path, monkeypatch) -> None:
    touch(tmp_path / "A0001.jpg")
    sequence = find_sequences(tmp_path)[0]
    old_settings = RenderSettings()
    new_settings = RenderSettings(output_fps=30)
    cache = tmp_path / "cache"
    old_spec = preview_spec(sequence, old_settings, cache)
    new_spec = preview_spec(sequence, new_settings, cache)
    _install_success_runner(monkeypatch)
    build_preview(old_spec, sequence, old_settings)

    class EmptyRunner:
        def run(self, command, total_frames=None, on_progress=None, on_log=None):
            return 0

    monkeypatch.setattr(proxy, "FFmpegRunner", EmptyRunner)

    with pytest.raises(OSError, match="no preview frames"):
        build_preview(new_spec, sequence, new_settings)

    assert preview_ready(old_spec, sequence, old_settings)
    assert not new_spec.meta_path.exists()


def test_cache_ceiling_removes_old_entries_but_keeps_new_preview(tmp_path: Path, monkeypatch) -> None:
    old_source = tmp_path / "old"
    current_source = tmp_path / "current"
    old_source.mkdir()
    current_source.mkdir()
    touch(old_source / "A0001.jpg")
    touch(current_source / "B0001.jpg")
    old_sequence = find_sequences(old_source)[0]
    current_sequence = find_sequences(current_source)[0]
    settings = RenderSettings()
    cache = tmp_path / "cache"
    old_spec = preview_spec(old_sequence, settings, cache)
    current_spec = preview_spec(current_sequence, settings, cache)
    _install_success_runner(monkeypatch)
    build_preview(old_spec, old_sequence, settings)
    monkeypatch.setattr(proxy, "PREVIEW_CACHE_MAX_BYTES", 1)
    active_still = cache / "stills" / "active" / "frame.png"
    active_still.parent.mkdir(parents=True)
    active_still.write_bytes(b"active native preview")

    build_preview(current_spec, current_sequence, settings)

    assert preview_ready(current_spec, current_sequence, settings)
    assert not old_spec.meta_path.exists()
    assert preview_frames(old_spec) == []
    assert active_still.read_bytes() == b"active native preview"


def _install_success_runner(monkeypatch, content: bytes = b"preview") -> None:
    class FakeRunner:
        def run(self, command, total_frames=None, on_progress=None, on_log=None):
            for index in range(1, (total_frames or 1) + 1):
                Path(command[-1].replace("%05d", f"{index:05d}")).write_bytes(content)
            return 0

    monkeypatch.setattr(proxy, "FFmpegRunner", FakeRunner)


def test_node_curve_metadata_survives_json_roundtrip(tmp_path, monkeypatch):
    from timelapse_maker.retime import RetimeNode
    touch(tmp_path / 'A0001.jpg')
    sequence = find_sequences(tmp_path)[0]
    settings = RenderSettings(retime_enabled=True, retime_nodes=(RetimeNode(0), RetimeNode(1, 2)))
    spec = preview_spec(sequence, settings, tmp_path/'cache')
    _install_success_runner(monkeypatch)
    build_preview(spec, sequence, settings)
    assert preview_ready(spec, sequence, settings)
