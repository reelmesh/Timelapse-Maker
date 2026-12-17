import pytest

from timelapse_maker.engine import CODECS, RenderSettings
from timelapse_maker.size_estimate import estimate_bytes, format_estimate


def test_every_codec_has_an_estimate():
    for codec_id in CODECS:
        assert estimate_bytes(RenderSettings(codec_id=codec_id), 1920, 1080, 240, 24.0) > 0, codec_id


def test_prores_hq_matches_apple_target_rate():
    # 100 s of 1080p29.97 ProRes 422 HQ at 220 Mb/s is 2.75 GB.
    size = estimate_bytes(RenderSettings(codec_id="prores_mov"), 1920, 1080, 2997, 29.97)
    assert size == pytest.approx(2.75e9, rel=1e-3)
    uhd = estimate_bytes(RenderSettings(codec_id="prores_mov"), 3840, 2160, 2997, 29.97)
    assert uhd == pytest.approx(4 * size, rel=1e-6)


def test_prores_profiles_are_ordered():
    sizes = [estimate_bytes(RenderSettings(codec_id=c), 3840, 2160, 240, 24.0)
             for c in ("prores_proxy_mov", "prores_lt_mov", "prores_422_mov", "prores_mov")]
    assert sizes == sorted(sizes)


def test_crf_lowers_size_as_value_rises():
    low = estimate_bytes(RenderSettings(codec_id="h264_mp4", crf=17), 1920, 1080, 240, 24.0)
    default = estimate_bytes(RenderSettings(codec_id="h264_mp4", crf=23), 1920, 1080, 240, 24.0)
    assert low == pytest.approx(2 * default, rel=1e-6)
    lossless = estimate_bytes(RenderSettings(codec_id="h264_mp4", crf=0), 1920, 1080, 240, 24.0)
    assert lossless < 1920 * 1080 * 240 * 4


@pytest.mark.parametrize("args", [(0, 1080, 240, 24.0), (1920, 1080, 0, 24.0), (1920, 1080, 240, 0.0)])
def test_invalid_inputs_return_none(args):
    assert estimate_bytes(RenderSettings(), *args) is None


def test_unknown_codec_returns_none():
    assert estimate_bytes(RenderSettings(codec_id="nope"), 1920, 1080, 240, 24.0) is None


@pytest.mark.parametrize("size,text", [
    (None, ""), (512, "~512 B"), (1_234, "~1.2 kB"), (850_000_000, "~850 MB"),
    (1_200_000_000, "~1.2 GB"), (12_400_000_000, "~12 GB"), (3_000_000_000_000, "~3.0 TB"),
])
def test_format_estimate(size, text):
    assert format_estimate(size) == text
