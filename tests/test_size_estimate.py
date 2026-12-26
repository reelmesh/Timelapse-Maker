import pytest

from timelapse_maker.engine import CODECS, RenderSettings
from timelapse_maker.size_estimate import estimate_bytes, format_estimate


def test_unmeasured_compression_is_unknown():
    for codec_id in CODECS:
        size = estimate_bytes(RenderSettings(codec_id=codec_id), 1920, 1080, 240, 24.0)
        if codec_id.startswith(("prores_", "dnxhr_", "raw_")):
            assert size > 0, codec_id
        else:
            assert size is None, codec_id


def test_dnxhr_packet_sizes_use_blocks_and_minimum_packet_size():
    def size(codec, w=1920, h=1080):
        return estimate_bytes(RenderSettings(codec_id=f"dnxhr_{codec}mov"), w, h, 1, 24)

    assert size("lb_", 256, 120) == 8192
    assert size("lb_", 255, 120) is None
    assert size("lb_") < size("sq_") < size("") == size("hqx_") < size("444_")
    assert size("") == 917504


def test_prores_hq_matches_apple_target_rate():
    # 100 s of 1080p29.97 ProRes 422 HQ at 220 Mb/s is 2.75 GB.
    size = estimate_bytes(RenderSettings(codec_id="prores_mov"), 1920, 1080, 2997, 29.97)
    assert size == pytest.approx(2.75e9, rel=1e-3)
    uhd = estimate_bytes(RenderSettings(codec_id="prores_mov"), 3840, 2160, 2997, 29.97)
    assert uhd == pytest.approx(4 * size, rel=1e-6)


def test_prores_profiles_are_ordered():
    sizes = [estimate_bytes(RenderSettings(codec_id=c), 3840, 2160, 240, 24.0)
             for c in ("prores_proxy_mov", "prores_lt_mov", "prores_422_mov", "prores_mov",
                       "prores_4444_mov", "prores_4444_xq_mov")]
    assert sizes == sorted(sizes)


def test_target_bitrate_and_size_are_estimable_but_crf_alone_is_not():
    bitrate = estimate_bytes(RenderSettings(rate_control="bitrate", bitrate_kbps=4000), 1920, 1080, 240, 24)
    target = estimate_bytes(RenderSettings(rate_control="size", target_mib=50), 1920, 1080, 240, 24)
    assert bitrate == 5_000_000 and target == pytest.approx(50 * 1024**2, abs=625)
    assert estimate_bytes(RenderSettings(crf=0), 1920, 1080, 240, 24.0) is None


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
