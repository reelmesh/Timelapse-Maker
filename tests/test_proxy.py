from pathlib import Path

from timelapse_maker.engine import find_sequences
from timelapse_maker.proxy import proxy_ready, proxy_spec


def touch(path: Path) -> None:
    path.write_bytes(b"x")


def test_proxy_spec_uses_sequence_pattern_and_cache(tmp_path: Path) -> None:
    for name in ["A0001.jpg", "A0002.jpg"]:
        touch(tmp_path / name)
    sequence = find_sequences(tmp_path)[0]

    spec = proxy_spec(sequence, tmp_path / "cache", 24)

    assert spec.video_path.suffix == ".mp4"
    assert spec.meta_path.suffix == ".json"
    assert str(tmp_path / "A%04d.jpg") in spec.command
    assert "-g" in spec.command
    assert "1" in spec.command


def test_proxy_ready_requires_video_and_matching_metadata(tmp_path: Path) -> None:
    touch(tmp_path / "A0001.jpg")
    sequence = find_sequences(tmp_path)[0]
    spec = proxy_spec(sequence, tmp_path / "cache", 24)

    assert not proxy_ready(spec, sequence, 24)
