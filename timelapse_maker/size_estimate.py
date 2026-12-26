"""Nominal output file-size estimates for the render queue (display only)."""
from __future__ import annotations

import shutil

from ._storage import OUTPUT_RESERVE_BYTES
from .engine import CODECS, RenderSettings
from .delivery_options import target_kbps

# Fixed-rate intermediates: Mb/s at 1920x1080, 29.97 fps, scaled by pixel count and fps.
# Source: Apple ProRes White Paper (2022) target data rates, no alpha.
_FIXED_MBPS_1080P30 = {
    "prores_mov": 220, "prores_422_mov": 147, "prores_lt_mov": 102, "prores_proxy_mov": 45,
    "prores_4444_mov": 330, "prores_4444_xq_mov": 500,
}

# FFmpeg 8.1.3 libavcodec/dnxhddata.c, CIDs 1270–1274. The packet size uses
# whole 16×16 blocks, then rounds to 4 KiB. Container overhead is excluded.
_DNXHR_SCALE = {
    "dnxhr_444_mov": 57344, "dnxhr_hqx_mov": 28672, "dnxhr_mov": 28672,
    "dnxhr_sq_mov": 18944, "dnxhr_lb_mov": 5888,
}

RAW_BYTES = {"raw_rgb_mov": 6, "raw_yuv_mov": 2}


def dpx_bytes(width, height, frames):
    """Pinned FFmpeg dpxenc.c writes a 1664-byte header and four-byte aligned RGB48 rows."""
    return frames * (1664 + height * ((width * 6 + 3) // 4 * 4))


def check_dpx_space(directory, size, frames, log=None):
    if frames <= 0:
        return
    note = f"DPX needs {format_estimate(size)} for {frames:,} images before filesystem overhead."
    if log:
        log(note)
    if shutil.disk_usage(directory).free < size + (frames * 4096) + OUTPUT_RESERVE_BYTES:
        raise ValueError(note + " Keep another 5 GiB free or choose a compressed format.")


def uncompressed_demand(settings, width, height, frames):
    """Data bytes and real-time playback rate, excluding MOV header and indexes."""
    if settings.codec_id not in RAW_BYTES:
        return None
    if not 1 <= frames <= 10_000_000 or min(width, height) <= 0:
        raise ValueError("Uncompressed output needs known dimensions and 1–10,000,000 frames.")
    one = width * height * RAW_BYTES[settings.codec_id]
    return one * frames, round(one * settings.output_fps)


def check_uncompressed_space(directory, demands, log=None):
    if not demands:
        return
    # Allow for MOV headers and per-sample tables, plus the same free-space
    # reserve the worker checks before writing each raw packet.
    size = sum(payload + (1 << 20) + frames * 128 for (payload, _), frames in demands)
    peak = max(rate for (_, rate), _ in demands)
    note = f"Uncompressed output needs about {size / 1e9:.2f} GB and up to {peak / 1e6:.1f} MB/s for real-time playback."
    if log:
        log(note)
    if shutil.disk_usage(directory).free < size + OUTPUT_RESERVE_BYTES:
        raise ValueError(note + " Keep another 5 GiB free or choose a compressed format.")


def estimate_bytes(settings: RenderSettings, width: int, height: int, frames: int, fps: float) -> int | None:
    codec = CODECS.get(getattr(settings, "codec_id", None))
    if codec is None or min(width, height, frames) <= 0 or not fps > 0:
        return None
    pixels = width * height * frames
    if codec.id in RAW_BYTES:
        return pixels * RAW_BYTES[codec.id]
    try:
        if getattr(settings, 'rate_control', 'quality') != 'quality':
            return round(target_kbps(settings, frames) * 1000 / 8 * frames / fps)
    except ValueError:
        return None
    if codec.id in _DNXHR_SCALE:
        if width < 256 or height < 120:
            return None
        blocks = ((width + 15) // 16) * ((height + 15) // 16)
        size = blocks * _DNXHR_SCALE[codec.id] // 255
        return frames * max(8192, ((size + 2048) // 4096) * 4096)
    if codec.id in _FIXED_MBPS_1080P30:
        bits_per_pixel = _FIXED_MBPS_1080P30[codec.id] * 1e6 / (1920 * 1080 * 29.97)
        return round(pixels * bits_per_pixel / 8)
    # Constant quality and lossless compression both depend on scene content.
    # Their settings alone do not predict the output size.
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
