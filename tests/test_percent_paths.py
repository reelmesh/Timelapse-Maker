from pathlib import Path

import pytest

from timelapse_maker.engine import RenderSettings, Sequence, ffmpeg_command, find_sequences
from timelapse_maker.native import native_command, playback_cache_command, still_preview_command
from test_native import native_binary


@pytest.mark.parametrize("directory,prefix,suffix,expected", [
    ("photos", "IMG_", ".png", "photos/IMG_%04d.png"),
    ("Sunset 100%", "IMG_", ".png", "Sunset 100%%/IMG_%04d.png"),
    ("a%%b", "IMG%_%%", ".png", "a%%%%b/IMG%%_%%%%%04d.png"),
    ("photos", "", "%tail%%.png", "photos/%04d%%tail%%%%.png"),
    ("%04d/%%", "%d", ".png", "%%04d/%%%%/%%d%04d.png"),
])
def test_sequence_escapes_only_fixed_pattern_segments(directory, prefix, suffix, expected):
    sequence = Sequence(Path(directory), prefix, suffix, 1, 4, ())
    assert sequence.pattern == Path(expected)
    assert str(sequence.pattern) % 17 == str(Path(directory) / f"{prefix}0017{suffix}")


def test_percent_patterns_reach_export_and_cache_but_still_paths_stay_literal(tmp_path, monkeypatch):
    monkeypatch.setattr("timelapse_maker.native.native_executable", lambda: tmp_path / "renderer")
    monkeypatch.setenv("TIMELAPSE_BACKEND", "cpu")
    folder = tmp_path / "100%" / "a%%b"
    source = folder / "IMG%_%%0001.png"
    sequence = Sequence(folder, "IMG%_%%", ".png", 1, 4, (source,))
    settings = RenderSettings(codec_id="ffv1_mkv")
    fallback, destination = ffmpeg_command(sequence, tmp_path, settings)
    command = native_command(sequence, settings, destination, fallback)
    cache = playback_cache_command(sequence, tmp_path / "cache")
    assert fallback[fallback.index("-i") + 1] == str(sequence.pattern)
    assert command[command.index("--input") + 1] == str(sequence.pattern)
    assert cache[cache.index("--input") + 1] == str(sequence.pattern)
    still = still_preview_command(source, tmp_path / "still.png")
    assert still[still.index("--input") + 1] == str(source)
    assert "--still-preview" in still


def test_native_percent_paths_export_and_preview_preserve_sources(native_binary, tmp_path):
    """Media integration: run only in the primary's guarded native queue."""
    np = pytest.importorskip("numpy")
    from test_native import _profiled_png, pixels, render
    from timelapse_maker.runner import FFmpegRunner

    folder = tmp_path / "100%" / "a%%b"
    decoy = tmp_path / "100%" / "a%b"
    folder.mkdir(parents=True)
    decoy.mkdir()
    originals = {}
    expected = []
    for index in range(2):
        values = np.full((16, 16, 3), 12000 + index * 10000, dtype="uint16")
        expected.append(values)
        source = folder / f"IMG%_%%{index:04d}.png"
        _profiled_png(source, values, None)
        other = decoy / f"IMG%_%{index:04d}.png"
        _profiled_png(other, np.full_like(values, 50000), None)
        originals.update({source: source.read_bytes(), other: other.read_bytes()})
    sequence, = find_sequences(folder)
    code, output, logs, _ = render(sequence, tmp_path, RenderSettings(codec_id="ffv1_mkv"))
    assert code == 0, logs
    assert np.array_equal(pixels(output, 16, 16), np.stack(expected))
    preview = tmp_path / "preview.png"
    logs = []
    assert FFmpegRunner().run(still_preview_command(sequence.frames[1], preview), on_log=logs.append) == 0, logs
    assert np.array_equal(pixels(preview, 16, 16)[0], expected[1])
    from timelapse_maker.playback import prepare_playback
    cache = prepare_playback(sequence, tmp_path / "cache", FFmpegRunner())
    try:
        actual = np.frombuffer(cache.read(1), dtype='uint8').reshape(16, 16, 3)
        assert np.max(np.abs(actual.astype('int16') - (expected[1] >> 8).astype('int16'))) <= 1
    finally:
        cache.close()
    assert all(path.read_bytes() == contents for path, contents in originals.items())
    assert not list(tmp_path.glob(".ptm-job-*"))
