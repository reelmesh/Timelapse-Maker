"""Nominal output file-size estimates for the render queue (display only)."""
from __future__ import annotations

from .engine import CODECS, RenderSettings

# Fixed-rate intermediates: Mb/s at 1920x1080, 29.97 fps, scaled by pixel count and fps.
# Source: Apple ProRes White Paper (2022) target data rates; Avid DNxHR codec bandwidth specifications.
_FIXED_MBPS_1080P30 = {
    "prores_mov": 220, "prores_422_mov": 147, "prores_lt_mov": 102, "prores_proxy_mov": 45,
    "dnxhr_mov": 145, "dnxhr_hqx_mov": 220,
}

# Quality-based encoders: bits per pixel at the codec's default CRF/CQ; each +6 halves the rate.
# Source: x264/x265 CRF rule of thumb (6 steps ~ 2x bitrate), deliberately high for detailed timelapse photos.
_BPP_AT_DEFAULT = {"libx264": 0.12, "h264_nvenc": 0.14, "libx265": 0.07, "hevc_nvenc": 0.09, "libvpx-vp9": 0.07}

# Lossless outputs: bytes per pixel.
# Source: FFV1 on noisy 16-bit RGB photographs compresses ~2:1 from 6 bytes/pixel (assumed, unmeasured).
_LOSSLESS_BYTES_PER_PIXEL = {"ffv1": 3.0}

_RAW_BPP_CAP = 30.0  # 10-bit 4:4:4: an encoder estimate above uncompressed size is meaningless


def estimate_bytes(settings: RenderSettings, width: int, height: int, frames: int, fps: float) -> int | None:
    codec = CODECS.get(getattr(settings, "codec_id", None))
    if codec is None or min(width, height, frames) <= 0 or not fps > 0:
        return None
    pixels = width * height * frames
    if codec.id in _FIXED_MBPS_1080P30:
        bits_per_pixel = _FIXED_MBPS_1080P30[codec.id] * 1e6 / (1920 * 1080 * 29.97)
        return round(pixels * bits_per_pixel / 8)
    if codec.codec in _LOSSLESS_BYTES_PER_PIXEL:
        return round(pixels * _LOSSLESS_BYTES_PER_PIXEL[codec.codec])
    if codec.codec in _BPP_AT_DEFAULT and codec.crf is not None and isinstance(settings.crf, int):
        bits_per_pixel = min(_BPP_AT_DEFAULT[codec.codec] * 2 ** ((codec.crf - settings.crf) / 6), _RAW_BPP_CAP)
        return round(pixels * bits_per_pixel / 8)
    return None


def format_estimate(size: int | None) -> str:
    if size is None:
        return ""
    value = float(size)
    for unit in ("B", "kB", "MB", "GB"):
        if value < 1000:
            break
        value /= 1000
    else:
        unit = "TB"
    return f"~{value:.1f} {unit}" if value < 10 and unit != "B" else f"~{value:.0f} {unit}"
