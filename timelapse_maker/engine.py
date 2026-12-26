from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable
from concurrent.futures import CancelledError
from dataclasses import dataclass, field, replace
from functools import cached_property, lru_cache
from itertools import accumulate
import hashlib
import math
import os
from pathlib import Path
import re

from .framing import validate_crop_ratio
from .delivery_options import encoder_options, output_filters, validate_options
from .pan_zoom import normalize_pan_zoom
from .straighten import normalize_straighten
from .transform import normalize_transform
from .warp import normalize_warp
from .lens import LensProfile, normalize_lens, validate_lens
from .retime import RetimeNode, compile_speed_map, nodes_from_data, validate_nodes


IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}
BROADCAST_RATES = {f"{n}/1001": n / 1001 for n in (24000, 30000, 60000)}
SCALE_POLICIES = ("legacy", "fit", "limit", "crop", "pad")


def _validate_delivery_clock(settings):
    """Keep legacy decimals distinct and refuse unsupported or impossible MOV timecodes."""
    rate, fps, value = settings.rate, settings.output_fps, settings.timecode
    if not isinstance(rate, str) or (rate and (rate not in BROADCAST_RATES or fps != BROADCAST_RATES[rate])):
        raise ValueError("Choose a supported broadcast rate and its matching output FPS.")
    if not isinstance(value, str):
        raise ValueError("Timecode must be text.")
    if not value:
        return
    if (not isinstance(settings.codec_id, str) or not settings.codec_id.endswith("_mov")
            or not rate and fps not in (24, 25, 30, 48, 50, 60)):
        raise ValueError("Timecode requires MOV at 24, 25, 30, 48, 50, 60 fps or an exact broadcast rate.")
    if not re.fullmatch(r"[0-9]{2}:[0-9]{2}:[0-9]{2}[:;][0-9]{2}", value):
        raise ValueError("Enter timecode as HH:MM:SS:FF or HH:MM:SS;FF.")
    hours, minutes, seconds, frames = (int(value[i:i+2]) for i in (0, 3, 6, 9))
    if hours > 23 or minutes > 59 or seconds > 59 or frames >= round(fps):
        raise ValueError("Timecode exceeds its hour, minute, second or frame limit.")
    if value[8] == ";":
        if rate not in ("30000/1001", "60000/1001"):
            raise ValueError("Drop-frame timecode requires 30000/1001 or 60000/1001 fps.")
        if minutes % 10 and not seconds and frames < round(fps) // 15:
            raise ValueError("This frame number is skipped in drop-frame timecode.")


@dataclass(frozen=True)
class Sequence:
    directory: Path
    prefix: str
    suffix: str
    first_number: int
    digits: int
    frames: tuple[Path, ...]
    instance_id: str = field(default="", repr=False)

    @property
    def frame_count(self) -> int:
        return len(self.frames)

    @property
    def pattern(self) -> Path:
        directory = Path(str(self.directory).replace("%", "%%"))
        return directory / f"{self.prefix.replace('%', '%%')}%0{self.digits}d{self.suffix.replace('%', '%%')}"

    @property
    def start_number(self) -> str:
        return str(self.first_number)


@dataclass(frozen=True)
class RenderSettings:
    input_fps: float = 24.0
    output_fps: float = 24.0
    codec_id: str = "h264_mp4"
    crf: int = 23
    scale: str = "original"
    custom_width: int | None = None
    custom_height: int | None = None
    output_basename: str = ""
    crop_enabled: bool = False
    crop_x: int = 0
    crop_y: int = 0
    crop_width: int | None = None
    crop_height: int | None = None
    crop_ratio: tuple[int, int] | None = None
    retime_enabled: bool = False
    retime_speed: float = 1.0
    retime_preset: str = "linear"
    retime_nodes: tuple[RetimeNode, ...] = ()
    temporal_effects: tuple[tuple[str, int, float], ...] = ()
    gap_repairs: tuple[tuple[int, str, int, int], ...] = ()
    trim_start: int = 0
    trim_end: int | None = None
    trim_cuts: tuple[tuple[int, int], ...] = ()
    trim_splits: tuple[int, ...] = ()
    hold_seconds: float = 0.0
    hold_saved_seconds: float = 1.0
    deflicker_enabled: bool = False
    deflicker_strength: float = .7
    deflicker_window: int = 25
    deflicker_region: tuple[int, int, int, int] | None = None

    pan_zoom_enabled: bool = False
    pan_zoom_start: tuple[int, int, int, int] | None = None
    pan_zoom_end: tuple[int, int, int, int] | None = None
    pan_zoom_motion: str = "ease_in_out"

    straighten_enabled: bool = False
    straighten_mode: str = "rotation"
    straighten_angle: float = 0.
    straighten_horizon: tuple[float, float, float, float] | None = None
    straighten_edge_a: tuple[float, float, float, float] | None = None
    straighten_edge_b: tuple[float, float, float, float] | None = None
    straighten_auto_fill: bool = True

    transform_enabled: bool = False
    transform_position: tuple[float, float] = (0., 0.)
    transform_zoom: tuple[float, float] = (1., 1.)
    transform_rotation: float = 0.
    transform_flip_horizontal: bool = False
    transform_flip_vertical: bool = False
    transform_fill: bool = False
    # (piece_index, x, y, zoom_x, zoom_y, rotation, flip_h, flip_v, fill), sorted by TimingMap.pieces index.
    transform_pieces: tuple[tuple[int, float, float, float, float, float, bool, bool, bool], ...] = ()

    warp_enabled: bool = False
    warp_columns: int = 4
    warp_rows: int = 4
    warp_influence: float = .3
    warp_diffusion: float = .65
    warp_points: tuple[tuple[float, float, float, float], ...] = ()

    lens_profile: LensProfile | None = None
    lens_manual_enabled: bool = False
    lens_manual_amount: float = 0.
    lens_distortion_strength: float = 1.
    lens_vignetting_enabled: bool = True
    lens_vignetting_strength: float = 1.
    lens_tca_enabled: bool = True
    lens_tca_strength: float = 1.
    lens_auto_scale: bool = False

    # Clean-up tools (docs/CLEANUP_TOOLS.md)
    ramp_enabled: bool = False
    ramp_window: int = 31
    ramp_nodes: tuple[tuple[int, float], ...] = ()  # (source frame, delta EV), sorted by frame
    color_drift_enabled: bool = False
    color_drift_strength: float = 1.
    color_drift_window: int = 25
    color_drift_nodes: tuple[tuple[int, float], ...] = ()  # (source frame, delta red/blue balance in stops), sorted
    spots_enabled: bool = False
    spots: tuple[tuple[float, float, float], ...] = ()  # (x, y, radius) in source pixels
    stabilize_enabled: bool = False
    stabilize_smoothing: int = 0  # 0 = Lock; otherwise an odd smoothing window
    stabilize_region: tuple[int, int, int, int] | None = None
    stabilize_fill: bool = True
    # Kept-path pins: (source frame, axis 0 = X / 1 = Y, delta px), sorted by (axis, frame).
    stabilize_nodes: tuple[tuple[int, int, float], ...] = ()
    denoise_enabled: bool = False
    denoise_frames: int = 3
    denoise_strength: float = .5
    rate: str = ""
    timecode: str = ""
    deflicker_weight: float = 1.
    # Additional source-pixel x, y, width, height, relative weight. The existing region remains primary.
    deflicker_regions: tuple[tuple[int, int, int, int, float], ...] = ()
    deflicker_reject_motion: bool = False
    deflicker_passes: int = 1
    color_drift_balance: float = 0.  # red minus blue, in stops
    color_drift_tint: float = 0.  # magenta minus green, in stops
    color_drift_tint_nodes: tuple[tuple[int, float], ...] = ()
    color_drift_reference: int | None = None  # absolute source frame, zero based
    stabilize_model: str = "translation"
    stabilize_reference: int | None = None  # absolute source frame, None selects first retained photo
    stabilize_regions: tuple[tuple[int, int, int, int], ...] = ()
    stabilize_exclusions: tuple[tuple[int, int, int, int], ...] = ()
    stabilize_corners: tuple[tuple[float, float], ...] = ()
    stabilize_zoom_limit: float = 1.05
    scale_policy: str = "legacy"
    enc_speed: str = ""
    enc_tune: str = ""
    enc_profile: str = ""
    enc_level: str = ""
    rate_control: str = "quality"
    bitrate_kbps: int = 8000
    target_mib: int = 100
    two_pass: bool = False
    scale_algorithm: str = "lanczos"
    sharpen: int = 0
    output_colour: str = "source"
    output_range: str = "auto"
    metadata_mode: str = "workflow"
    metadata_comment: str = ""

    def __post_init__(self):
        _validate_delivery_clock(self)
        object.__setattr__(self, "lens_profile", normalize_lens(self))
        validate_lens(self)
        object.__setattr__(self, "warp_points", normalize_warp(self))
        for name, value in normalize_straighten(self).items():
            object.__setattr__(self, name, value)
        for name, value in normalize_transform(self).items():
            object.__setattr__(self, name, value)
        start, end = normalize_pan_zoom(self.pan_zoom_enabled, self.pan_zoom_start,
                                        self.pan_zoom_end, self.pan_zoom_motion)
        object.__setattr__(self, "pan_zoom_start", start)
        object.__setattr__(self, "pan_zoom_end", end)
        object.__setattr__(self, "crop_ratio", validate_crop_ratio(
            self.crop_enabled, self.crop_width, self.crop_height, self.crop_ratio))


def render_settings_from_dict(data: dict) -> RenderSettings:
    """Build RenderSettings, dropping unknown keys for forward-compat."""
    allowed = RenderSettings.__dataclass_fields__.keys()
    values = {key: value for key, value in data.items() if key in allowed}
    if "retime_nodes" in values: values["retime_nodes"] = nodes_from_data(values["retime_nodes"])
    if isinstance(values.get("deflicker_region"), list): values["deflicker_region"] = tuple(values["deflicker_region"])
    for field in ('temporal_effects', 'gap_repairs'):
        if isinstance(values.get(field), (list, tuple)):
            values[field] = tuple(tuple(item) if isinstance(item, list) else item for item in values[field])
    if isinstance(values.get("trim_cuts"), list):
        values["trim_cuts"] = tuple(tuple(cut) if isinstance(cut, list) else cut for cut in values["trim_cuts"])
    if isinstance(values.get("trim_splits"), list): values["trim_splits"] = tuple(values["trim_splits"])
    if isinstance(values.get("spots"), list):
        values["spots"] = tuple(tuple(spot) if isinstance(spot, list) else spot for spot in values["spots"])
    if isinstance(values.get("stabilize_region"), list): values["stabilize_region"] = tuple(values["stabilize_region"])
    for name in ("stabilize_nodes", "stabilize_regions", "stabilize_exclusions", "stabilize_corners",
                 "ramp_nodes", "color_drift_nodes", "color_drift_tint_nodes", "deflicker_regions"):
        if isinstance(values.get(name), list):
            values[name] = tuple(tuple(node) if isinstance(node, list) else node for node in values[name])
    settings = RenderSettings(**values)
    if not _positive_number(settings.input_fps) or not _positive_number(settings.output_fps):
        raise ValueError("FPS values must be positive numbers.")
    # Older projects allowed software CRF up to 63. Keep them editable, then check the
    # encoder's actual range before creating either a native or a fallback command.
    delivery_codec(settings, legacy=True)
    if not isinstance(settings.output_basename, str):
        raise ValueError("Output base name must be text.")
    for name in ("custom_width", "custom_height", "crop_width", "crop_height"):
        value = getattr(settings, name)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 2):
            raise ValueError(f"{name} must be null or an integer of at least 2.")
    for name in ("crop_x", "crop_y"):
        value = getattr(settings, name)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer.")
    if not isinstance(settings.crop_enabled, bool) or not isinstance(settings.retime_enabled, bool):
        raise ValueError("Crop and retime flags must be true or false.")
    if not _positive_number(settings.retime_speed):
        raise ValueError("Retime speed must be a positive number.")
    if not isinstance(settings.retime_preset, str) or settings.retime_preset not in RETIME_PRESETS:
        raise ValueError(f"Unknown retime preset: {settings.retime_preset}")
    from .temporal import validate_effects
    validate_effects(settings.temporal_effects, settings.gap_repairs)
    _validate_trim(settings)
    validate_deflicker(settings)
    validate_cleanup(settings)
    scale_filter(settings)
    crop_filter(settings)
    return settings


def validate_deflicker(settings: RenderSettings) -> None:
    if type(settings.deflicker_enabled) is not bool:
        raise ValueError("Deflicker enabled must be true or false.")
    if (type(settings.deflicker_strength) not in (int, float) or not math.isfinite(settings.deflicker_strength)
            or not 0 <= settings.deflicker_strength <= 1):
        raise ValueError("Deflicker strength must be between 0 and 1.")
    if type(settings.deflicker_window) is not int or not 3 <= settings.deflicker_window <= 301 or settings.deflicker_window % 2 != 1:
        raise ValueError("Deflicker window must be an odd frame count from 3 to 301.")
    if type(settings.deflicker_reject_motion) is not bool:
        raise ValueError("Deflicker motion rejection must be true or false.")
    if type(settings.deflicker_passes) is not int or not 1 <= settings.deflicker_passes <= 4:
        raise ValueError("Use one to four Deflicker passes.")
    extra = settings.deflicker_regions
    if (not isinstance(extra, tuple) or len(extra) > 3 or
            any(not isinstance(item, tuple) or len(item) != 5 for item in extra)):
        raise ValueError("Choose up to three additional Deflicker reference areas with weights.")
    for weight in (settings.deflicker_weight, *(item[4] for item in extra)):
        if type(weight) not in (int, float) or not .01 <= weight <= 100:
            raise ValueError("Deflicker reference weights must be between 0.01 and 100.")
    for region in (settings.deflicker_region, *(item[:4] for item in extra)):
        if region is not None and (not isinstance(region, tuple) or len(region) != 4
                or any(type(v) is not int for v in region) or min(region[:2]) < 0 or min(region[2:]) < 2
                or region[0] + region[2] > 32768 or region[1] + region[3] > 32768):
            raise ValueError("Deflicker reference area must fit within supported source dimensions.")


MAX_EV_NODE_DELTA = 4  # stops; the composed curve is capped at ±4 too
MAX_COLOR_NODE_DELTA = 2  # stops of red/blue balance: ±1 per channel, Colour drift's own correction limit


def _validate_ev_nodes(nodes, tool: str, limit: float = MAX_EV_NODE_DELTA) -> None:
    if (not isinstance(nodes, tuple) or len(nodes) > MAX_STABILIZE_NODES or any(
            not isinstance(node, tuple) or len(node) != 2 or type(node[0]) is not int or node[0] < 0
            or type(node[1]) not in (int, float) or not math.isfinite(node[1]) or abs(node[1]) > limit
            for node in nodes) or any(a[0] >= b[0] for a, b in zip(nodes, nodes[1:]))):
        raise ValueError(f"{tool} nodes must be at most {MAX_STABILIZE_NODES} unique (frame, offset) values "
                         f"sorted by frame, with an offset of at most {limit} stops.")


MAX_SPOTS = 512
MAX_STABILIZE_NODES = 1000


def _window(value) -> bool:
    return type(value) is int and 3 <= value <= 301 and value % 2 == 1


def _fraction(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1


def validate_cleanup(settings: RenderSettings) -> None:
    """Exposure ramp, Colour drift, Spots, Stabilize and Denoise fields."""
    for name in ("ramp_enabled", "color_drift_enabled", "spots_enabled", "stabilize_enabled", "stabilize_fill", "denoise_enabled"):
        if type(getattr(settings, name)) is not bool:
            raise ValueError(f"{name} must be true or false.")
    if not _window(settings.ramp_window):
        raise ValueError("Exposure ramp window must be an odd frame count from 3 to 301.")
    _validate_ev_nodes(settings.ramp_nodes, "Exposure ramp")
    if not _window(settings.color_drift_window):
        raise ValueError("Colour drift window must be an odd frame count from 3 to 301.")
    if not _fraction(settings.color_drift_strength):
        raise ValueError("Colour drift strength must be between 0 and 1.")
    _validate_ev_nodes(settings.color_drift_nodes, "Colour drift", MAX_COLOR_NODE_DELTA)
    _validate_ev_nodes(settings.color_drift_tint_nodes, "Colour drift tint", 1)
    for label, amount, limit in (("balance", settings.color_drift_balance, 2), ("tint", settings.color_drift_tint, 1)):
        if type(amount) not in (int, float) or not -limit <= amount <= limit:
            raise ValueError(f"Colour drift {label} must be within ±{limit} stops.")
    reference = settings.color_drift_reference
    if reference is not None and (type(reference) is not int or reference < 0):
        raise ValueError("Colour drift reference must be a non-negative source frame or null.")
    spots = settings.spots
    if (not isinstance(spots, tuple) or len(spots) > MAX_SPOTS or any(
            not isinstance(spot, tuple) or len(spot) != 3
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in spot)
            or not (0 <= spot[0] <= 32768 and 0 <= spot[1] <= 32768 and .5 <= spot[2] <= 200) for spot in spots)):
        raise ValueError(f"Spots must be at most {MAX_SPOTS} (x, y, radius) values with a radius from 0.5 to 200 pixels.")
    if not (settings.stabilize_smoothing == 0 or _window(settings.stabilize_smoothing)) or type(settings.stabilize_smoothing) is not int:
        raise ValueError("Stabilize smoothing must be 0 (Lock) or an odd frame count from 3 to 301.")
    if settings.stabilize_model not in ("translation", "similarity", "perspective"):
        raise ValueError("Stabilize tracking must use translation, similarity or perspective.")
    if (settings.stabilize_reference is not None and
            (type(settings.stabilize_reference) is not int or settings.stabilize_reference < 0)):
        raise ValueError("Stabilize reference must be a non-negative source frame or null.")
    if type(settings.stabilize_zoom_limit) not in (int, float) or not 1 <= settings.stabilize_zoom_limit <= 2:
        raise ValueError("Stabilize fill limit must be between 1 and 2.")
    if (not isinstance(settings.stabilize_regions, tuple) or len(settings.stabilize_regions) > 3 or
            not isinstance(settings.stabilize_exclusions, tuple) or len(settings.stabilize_exclusions) > 4):
        raise ValueError("Stabilize accepts up to four areas and four exclusions.")
    primary = (settings.stabilize_region,) if settings.stabilize_region is not None else ()
    if any(not isinstance(region, tuple) or len(region) != 4
            or any(type(v) is not int for v in region) or min(region[:2]) < 0 or min(region[2:]) < 16
            or region[0] + region[2] > 32768 or region[1] + region[3] > 32768
            for region in (*primary, *settings.stabilize_regions, *settings.stabilize_exclusions)):
        raise ValueError("Stabilize area must fit within supported source dimensions.")
    corners = settings.stabilize_corners
    if (not isinstance(corners, tuple) or len(corners) not in (0, 4) or any(
            not isinstance(p, tuple) or len(p) != 2 or any(type(v) not in (int, float) or not 0 <= v <= 32768 for v in p)
            for p in corners)):
        raise ValueError("Stabilize canvas needs four source-pixel corner positions.")
    for i, a in enumerate(corners):
        b, c = corners[(i+1) % 4], corners[(i+2) % 4]
        if math.dist(a, b) < 16 or (b[0]-a[0])*(c[1]-b[1]) - (b[1]-a[1])*(c[0]-b[0]) < 1:
            raise ValueError("Stabilize canvas corners must form a clockwise, convex surface.")
    nodes = settings.stabilize_nodes
    if (not isinstance(nodes, tuple) or len(nodes) > MAX_STABILIZE_NODES or any(
            not isinstance(node, tuple) or len(node) != 3 or type(node[0]) is not int or node[0] < 0
            or type(node[1]) is not int or node[1] not in (0, 1) or type(node[2]) not in (int, float)
            or not math.isfinite(node[2]) or abs(node[2]) > 32768 for node in nodes)
            or any((a[1], a[0]) >= (b[1], b[0]) for a, b in zip(nodes, nodes[1:]))):
        raise ValueError(f"Stabilize nodes must be at most {MAX_STABILIZE_NODES} unique (frame, axis, offset) values "
                         "sorted by axis then frame, with an offset of at most 32768 pixels.")
    if type(settings.denoise_frames) is not int or settings.denoise_frames not in (3, 5, 7):
        raise ValueError("Denoise frames must be 3, 5 or 7.")
    if not _fraction(settings.denoise_strength):
        raise ValueError("Denoise strength must be between 0 and 1.")


def _positive_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def _validate_trim(settings: RenderSettings) -> None:
    if type(settings.trim_start) is not int or settings.trim_start < 0:
        raise ValueError("First frame must be a non-negative integer.")
    if settings.trim_end is not None and (type(settings.trim_end) is not int or settings.trim_end < settings.trim_start):
        raise ValueError("Last frame must be null or an integer at or after the first frame.")
    _validate_cuts(settings, settings.trim_end)
    value = settings.hold_seconds
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError("End hold must be a finite non-negative duration.")
    if not _positive_number(settings.hold_saved_seconds):
        raise ValueError("Saved end hold must be a finite positive duration.")


def _validate_cuts(settings: RenderSettings, last: int | None) -> None:
    """Removed ranges [start, end) and blade splits inside In..last (None: Out unknown)."""
    cuts, splits, first = settings.trim_cuts, settings.trim_splits, settings.trim_start
    if type(cuts) is not tuple or any(type(cut) is not tuple or len(cut) != 2 or any(type(v) is not int for v in cut)
                                      for cut in cuts):
        raise ValueError("Cuts must be a list of [start, end) source frame pairs.")
    if len(cuts) > 10000:
        raise ValueError("A clip supports at most 10,000 cuts.")
    previous = first - 1
    for start, end in cuts:
        if start >= end:
            raise ValueError("Each cut must remove at least one frame.")
        if start <= previous:
            raise ValueError("Cuts must be sorted, separate and inside the clip's In and Out frames.")
        if last is not None and end > last + 1:
            raise ValueError("Cuts must lie inside the clip's In and Out frames.")
        previous = end
    if last is not None and sum(end - start for start, end in cuts) > last - first:
        raise ValueError("Cuts must leave at least one frame in the clip.")
    if type(splits) is not tuple or any(type(v) is not int for v in splits):
        raise ValueError("Splits must be a list of source frame numbers.")
    if len(splits) > 10000:
        raise ValueError("A clip supports at most 10,000 splits.")
    if any(b <= a for a, b in zip(splits, splits[1:])) or (splits and (splits[0] <= first or (last is not None and splits[-1] > last))):
        raise ValueError("Splits must be sorted, unique and after the clip's In frame, up to its Out frame.")
    for start, end in cuts:
        pos = bisect_left(splits, start)
        if pos < len(splits) and splits[pos] <= end:
            raise ValueError("Splits cannot lie inside a cut or at its end.")


@dataclass(frozen=True)
class Codec:
    id: str
    label: str
    codec: str
    extension: str
    pix_fmt: str = "yuv420p"
    crf: int | None = None
    preset: str | None = None
    extra: tuple[str, ...] = field(default_factory=tuple)
    hardware: bool = False

    @property
    def quality(self) -> str:
        return "cq" if self.hardware else "crf" if self.crf is not None else "fixed"

    @property
    def quality_max(self) -> int:
        return 63 if self.crf is None or self.codec in ("libvpx-vp9", "libaom-av1") else 51

    def options(self, quality: int) -> tuple[str, ...]:
        """One ordered set of encoder arguments for the native and command-line adapters."""
        controls = (f"-{self.quality}", str(quality)) if self.crf is not None else ()
        speed_flag = {"libvpx-vp9": "-deadline", "libaom-av1": "-cpu-used"}.get(self.codec, "-preset")
        speed = (speed_flag, self.preset) if self.preset else ()
        return controls + speed + self.extra


def delivery_codec(settings: RenderSettings, *, legacy=False) -> Codec:
    if not isinstance(settings.codec_id, str) or settings.codec_id not in CODECS:
        raise ValueError(f"Unknown codec: {settings.codec_id}")
    codec = CODECS[settings.codec_id]
    maximum = 63 if legacy and not codec.hardware else codec.quality_max
    if type(settings.crf) is not int or not 0 <= settings.crf <= maximum:
        quality = "CQ" if codec.hardware else "CRF"
        raise ValueError(f"{quality} must be an integer from 0 to {maximum} for {codec.label}.")
    validate_options(settings)
    return codec


CODECS = {
    "h264_mp4": Codec("h264_mp4", "H.264 MP4", "libx264", ".mp4", crf=23, preset="medium"),
    "h265_mp4": Codec("h265_mp4", "H.265 MP4", "libx265", ".mp4", crf=28, preset="medium"),
    "vp9_webm": Codec("vp9_webm", "VP9 WebM", "libvpx-vp9", ".webm", crf=31, preset="good", extra=("-b:v", "0", "-cpu-used", "1")),
    "ffv1_mkv": Codec("ffv1_mkv", "FFV1 lossless 16-bit RGB MKV", "ffv1", ".mkv", "gbrp16le", extra=("-level", "3", "-coder", "1", "-context", "1", "-slicecrc", "1")),
    "prores_mov": Codec("prores_mov", "ProRes 422 HQ MOV", "prores_ks", ".mov", "yuv422p10le", extra=("-profile:v", "3")),
    "dnxhr_mov": Codec("dnxhr_mov", "DNxHR HQ MOV", "dnxhd", ".mov", "yuv422p", extra=("-profile:v", "dnxhr_hq")),
    "vp9_10bit_webm": Codec("vp9_10bit_webm", "VP9 Profile 2 WebM", "libvpx-vp9", ".webm", "yuv420p10le", crf=31, preset="good", extra=("-b:v", "0", "-cpu-used", "1", "-profile:v", "2")),
    "prores_422_mov": Codec("prores_422_mov", "ProRes 422 MOV", "prores_ks", ".mov", "yuv422p10le", extra=("-profile:v", "2")),
    "prores_lt_mov": Codec("prores_lt_mov", "ProRes 422 LT MOV", "prores_ks", ".mov", "yuv422p10le", extra=("-profile:v", "1")),
    "prores_proxy_mov": Codec("prores_proxy_mov", "ProRes 422 Proxy MOV", "prores_ks", ".mov", "yuv422p10le", extra=("-profile:v", "0")),
    "dnxhr_hqx_mov": Codec("dnxhr_hqx_mov", "DNxHR HQX MOV", "dnxhd", ".mov", "yuv422p10le", extra=("-profile:v", "dnxhr_hqx")),
    "h265_10bit_mp4": Codec("h265_10bit_mp4", "H.265 Main 10 MP4", "libx265", ".mp4", "yuv420p10le", crf=28, preset="medium", extra=("-profile:v", "main10")),
    "h264_nvenc_mp4": Codec("h264_nvenc_mp4", "NVIDIA H.264 MP4", "h264_nvenc", ".mp4", crf=23, preset="p5", extra=("-rc", "vbr", "-b:v", "0", "-surfaces", "8", "-rc-lookahead", "0", "-bf", "0", "-gpu", "0", "-profile:v", "high"), hardware=True),
    "h265_nvenc_mp4": Codec("h265_nvenc_mp4", "NVIDIA H.265 MP4", "hevc_nvenc", ".mp4", crf=28, preset="p5", extra=("-rc", "vbr", "-b:v", "0", "-surfaces", "8", "-rc-lookahead", "0", "-bf", "0", "-gpu", "0", "-profile:v", "main"), hardware=True),
    "h265_nvenc_10bit_mp4": Codec("h265_nvenc_10bit_mp4", "NVIDIA H.265 Main 10 MP4", "hevc_nvenc", ".mp4", "p010le", crf=28, preset="p5", extra=("-rc", "vbr", "-b:v", "0", "-surfaces", "8", "-rc-lookahead", "0", "-bf", "0", "-gpu", "0", "-profile:v", "main10"), hardware=True),
    "prores_4444_mov": Codec("prores_4444_mov", "ProRes 4444 MOV (no alpha)", "prores_ks", ".mov",
                             "yuv444p10le", extra=("-profile:v", "4", "-alpha_bits", "0")),
    "prores_4444_xq_mov": Codec("prores_4444_xq_mov", "ProRes 4444 XQ MOV (no alpha)", "prores_ks", ".mov",
                                "yuv444p10le", extra=("-profile:v", "5", "-alpha_bits", "0")),
    "dnxhr_lb_mov": Codec("dnxhr_lb_mov", "DNxHR LB MOV", "dnxhd", ".mov", "yuv422p", extra=("-profile:v", "dnxhr_lb")),
    "dnxhr_sq_mov": Codec("dnxhr_sq_mov", "DNxHR SQ MOV", "dnxhd", ".mov", "yuv422p", extra=("-profile:v", "dnxhr_sq")),
    "dnxhr_444_mov": Codec("dnxhr_444_mov", "DNxHR 444 MOV", "dnxhd", ".mov",
                           "yuv444p10le", extra=("-profile:v", "dnxhr_444")),
    # The RGB16 → YUV10 conversion precedes these lossless encoders. Keep their queues
    # bounded on high-resolution sequences and let the worker control frame threads.
    "h264_lossless_mp4": Codec("h264_lossless_mp4", "H.264 lossless 10-bit YUV 4:4:4 MP4", "libx264", ".mp4",
                               "yuv444p10le", preset="medium",
                               extra=("-profile:v", "high444", "-qp", "0", "-tune", "zerolatency")),
    "h265_lossless_mp4": Codec("h265_lossless_mp4", "H.265 lossless 10-bit YUV 4:4:4 MP4", "libx265", ".mp4",
                               "yuv444p10le", preset="medium",
                               extra=("-profile:v", "main444-10", "-x265-params", "lossless=1:pools=none",
                                      "-tune", "zerolatency")),
    "huffyuv_mkv": Codec("huffyuv_mkv", "HuffYUV lossless 8-bit YUV 4:2:2 MKV", "huffyuv", ".mkv", "yuv422p"),
    "ffvhuff_mkv": Codec("ffvhuff_mkv", "FFmpeg HuffYUV lossless 16-bit RGB MKV", "ffvhuff", ".mkv", "gbrp16le"),
    "raw_rgb_mov": Codec("raw_rgb_mov", "Uncompressed 16-bit RGB MOV", "rawvideo", ".mov", "rgb48be"),
    "raw_yuv_mov": Codec("raw_yuv_mov", "Uncompressed 8-bit YUV 4:2:2 MOV", "rawvideo", ".mov", "uyvy422"),
    **{key: Codec(key, f"AV1 {label} WebM", "libaom-av1", ".webm", pixel, crf=30, preset="6",
                  extra=("-b:v", "0", "-lag-in-frames", "0", "-row-mt", "1"))
       for key, label, pixel in (("av1_webm", "8-bit 4:2:0", "yuv420p"),
                                 ("av1_10bit_webm", "10-bit 4:2:0", "yuv420p10le"),
                                 ("av1_12bit_webm", "12-bit 4:4:4", "yuv444p12le"))},
}

CODEC_FAMILIES = {
    **{key: key for key in ("h264_mp4", "h265_mp4", "vp9_webm", "ffv1_mkv", "prores_mov", "dnxhr_mov")},
    "vp9_10bit_webm": "vp9_webm",
    "prores_422_mov": "prores_mov", "prores_lt_mov": "prores_mov",
    "prores_proxy_mov": "prores_mov", "dnxhr_hqx_mov": "dnxhr_mov",
    "h265_10bit_mp4": "h265_mp4",
    "h264_nvenc_mp4": "h264_mp4", "h265_nvenc_mp4": "h265_mp4",
    "h265_nvenc_10bit_mp4": "h265_mp4",
    "prores_4444_mov": "prores_mov", "prores_4444_xq_mov": "prores_mov",
    "dnxhr_lb_mov": "dnxhr_mov", "dnxhr_sq_mov": "dnxhr_mov", "dnxhr_444_mov": "dnxhr_mov",
    "h264_lossless_mp4": "h264_mp4", "h265_lossless_mp4": "h265_mp4",
    "huffyuv_mkv": "huffyuv_mkv", "ffvhuff_mkv": "huffyuv_mkv",
    "raw_rgb_mov": "raw_rgb_mov", "raw_yuv_mov": "raw_rgb_mov",
    "av1_webm": "av1_webm", "av1_10bit_webm": "av1_webm", "av1_12bit_webm": "av1_webm",
}
CODEC_PROFILES = {
    "h264_mp4": "8-bit 4:2:0", "h265_mp4": "Main · 8-bit 4:2:0",
    "vp9_webm": "Profile 0 · 8-bit 4:2:0", "ffv1_mkv": "Lossless · 16-bit RGB",
    "prores_mov": "422 HQ · 10-bit", "dnxhr_mov": "HQ · 8-bit 4:2:2",
    "vp9_10bit_webm": "Profile 2 · 10-bit 4:2:0",
    "prores_422_mov": "422 · 10-bit", "prores_lt_mov": "422 LT · 10-bit",
    "prores_proxy_mov": "422 Proxy · 10-bit", "dnxhr_hqx_mov": "HQX · 10-bit 4:2:2",
    "h265_10bit_mp4": "Main 10 · 10-bit 4:2:0",
    "h264_nvenc_mp4": "NVIDIA NVENC · High · 8-bit 4:2:0",
    "h265_nvenc_mp4": "NVIDIA NVENC · Main · 8-bit 4:2:0",
    "h265_nvenc_10bit_mp4": "NVIDIA NVENC · Main 10 · 10-bit 4:2:0",
    "prores_4444_mov": "4444 · 10-bit input · no alpha",
    "prores_4444_xq_mov": "4444 XQ · 10-bit input · no alpha",
    "dnxhr_lb_mov": "LB · 8-bit 4:2:2", "dnxhr_sq_mov": "SQ · 8-bit 4:2:2",
    "dnxhr_444_mov": "444 · 10-bit 4:4:4",
    "h264_lossless_mp4": "Lossless · 10-bit YUV 4:4:4",
    "h265_lossless_mp4": "Lossless · 10-bit YUV 4:4:4",
    "huffyuv_mkv": "HuffYUV · 8-bit YUV 4:2:2",
    "ffvhuff_mkv": "FFmpeg HuffYUV · 16-bit RGB",
    "raw_rgb_mov": "RGB · 16-bit",
    "raw_yuv_mov": "UYVY · 8-bit 4:2:2",
    "av1_webm": "Main · 8-bit 4:2:0",
    "av1_10bit_webm": "Main · 10-bit 4:2:0",
    "av1_12bit_webm": "Professional · 12-bit 4:4:4",
}


def delivery_profiles() -> list[dict]:
    return [
        {"id": codec.id, "label": codec.label, "container": codec.extension.lstrip("."),
         "encoder": codec.codec, "pixel_format": codec.pix_fmt,
         "family": CODEC_FAMILIES[codec.id], "profile": CODEC_PROFILES[codec.id],
         "quality": codec.quality, "hardware": codec.hardware}
        for codec in CODECS.values()
    ]


def split_name_number(name: str) -> tuple[str, int, int, str] | None:
    match = re.match(r"^(.*?)(\d+)(\.[^.]+)$", name)
    if not match:
        return None
    prefix, number, suffix = match.groups()
    if suffix.lower() not in IMAGE_SUFFIXES:
        return None
    value = int(number)
    if value > 2147483647:
        raise ValueError(f"Frame number in {name!r} exceeds the supported maximum 2147483647.")
    return prefix, value, len(number), suffix


def _check_scan_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled and cancelled():
        raise CancelledError()


def find_sequences(directory: Path | str, cancelled: Callable[[], bool] | None = None) -> list[Sequence]:
    directory = Path(directory)
    _check_scan_cancelled(cancelled)
    try:
        entries = os.scandir(directory)
    except (FileNotFoundError, NotADirectoryError):
        return []

    grouped: dict[tuple[str, str, int], list[tuple[int, Path]]] = {}
    with entries:
        for entry in entries:
            _check_scan_cancelled(cancelled)
            if not entry.is_file():
                continue
            parsed = split_name_number(entry.name)
            if parsed is None:
                continue
            prefix, number, digits, suffix = parsed
            grouped.setdefault((prefix, suffix, digits), []).append((number, Path(entry.path)))

    sequences: list[Sequence] = []
    for (prefix, suffix, digits), numbered_paths in grouped.items():
        _check_scan_cancelled(cancelled)
        numbered_paths.sort()
        batch: list[tuple[int, Path]] = []
        previous: int | None = None
        for number, path in numbered_paths:
            _check_scan_cancelled(cancelled)
            if previous is not None and number != previous + 1:
                sequences.append(_sequence(directory, prefix, suffix, digits, batch))
                batch = []
            batch.append((number, path))
            previous = number
        if batch:
            sequences.append(_sequence(directory, prefix, suffix, digits, batch))

    return sorted(sequences, key=lambda item: (item.directory.name, item.prefix, item.first_number, item.suffix, item.digits))


def scan_tree(parent: Path | str, cancelled: Callable[[], bool] | None = None) -> list[Sequence]:
    parent = Path(parent)
    _check_scan_cancelled(cancelled)
    try:
        entries = os.scandir(parent)
    except (FileNotFoundError, NotADirectoryError):
        return []
    children = []
    with entries:
        for entry in entries:
            _check_scan_cancelled(cancelled)
            if entry.is_dir():
                children.append(Path(entry.path))
    sequences = find_sequences(parent, cancelled)
    for child in sorted(children):
        _check_scan_cancelled(cancelled)
        sequences.extend(find_sequences(child, cancelled))
    return sequences


def _sequence(directory: Path, prefix: str, suffix: str, digits: int, batch: list[tuple[int, Path]]) -> Sequence:
    first = batch[0][0]
    return Sequence(directory, prefix, suffix, first, digits, tuple(path for _, path in batch))


def scale_filter(settings: RenderSettings) -> str:
    return output_filters(settings, _scale_geometry(settings))


def _scale_geometry(settings: RenderSettings) -> str:
    policy = settings.scale_policy
    if policy not in SCALE_POLICIES:
        raise ValueError("Choose legacy, fit, limit, crop or pad for custom scaling.")
    if policy != "legacy":
        width, height = settings.custom_width, settings.custom_height
        if settings.scale != "custom" or any(
                type(side) is not int or side % 2 or not 2 <= side <= 32768 for side in (width, height)):
            raise ValueError("Fit, limit, crop and pad require a custom size with even sides between 2 and 32768 pixels.")
        if policy == "crop":
            # Crop before scaling so a narrow portrait export never allocates a
            # many-times-larger offscreen landscape frame. Preserve odd offsets.
            return (f"format=gbrp16le,crop=w='min(iw,max(2,round(ih*{width}/{height})))':"
                    f"h='min(ih,max(2,round(iw*{height}/{width})))':x=(iw-ow)/2:y=(ih-oh)/2:exact=1,"
                    f"scale={width}:{height}:flags=lanczos,setsar=1")
        if policy == "limit":
            width, height = f"'min(iw,{width})'", f"'min(ih,{height})'"
        fit = (f"scale={width}:{height}:flags=lanczos:force_original_aspect_ratio=decrease:"
               "force_divisible_by=2,setsar=1")
        if policy == "pad":
            # Pad in RGB16 before any chroma subsampling, including odd offsets.
            return fit + f",format=gbrp16le,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black"
        return fit
    if settings.scale == "original":
        return ""
    if settings.scale == "6k":
        return "scale=6016:-2:flags=lanczos"
    if settings.scale == "4k":
        return "scale=3840:-2:flags=lanczos"
    if settings.scale == "1080p":
        return "scale=1920:-2:flags=lanczos"
    if settings.scale == "720p":
        return "scale=1280:-2:flags=lanczos"
    if settings.scale == "custom":
        width = settings.custom_width
        height = settings.custom_height
        if width is None and height is None:
            return ""
        if not width or not height or width < 2 or height < 2:
            raise ValueError("Custom scale requires width and height of at least 2 pixels.")
        return f"scale={width}:{height}:flags=lanczos"
    raise ValueError(f"Unknown scale option: {settings.scale}")


def crop_filter(settings: RenderSettings) -> str:
    if not settings.crop_enabled:
        return ""
    width = settings.crop_width
    height = settings.crop_height
    if not width or not height or width < 2 or height < 2:
        raise ValueError("Crop requires width and height of at least 2 pixels.")
    return f"crop={width}:{height}:{max(settings.crop_x, 0)}:{max(settings.crop_y, 0)}:exact=1"


# Retime curve presets: id -> (label, viewer map g(output_pos in [0,1]) -> source position in [0,1]).
# The slider scrubs the OUTPUT timeline; g picks which source frame to show.
# Math from the canonical easing functions (easings.net); "bullet_time" is a mid-freeze.
# ponytail: audio atempo skipped; image-sequence timelapses have no audio track.
RETIME_PRESETS: dict[str, tuple[str, Callable[[float], float]]] = {
    "linear": ("Constant", lambda x: x),
    "ease_in": ("Ease In", lambda x: x * x),
    "ease_out": ("Ease Out", lambda x: 1 - (1 - x) ** 2),
    "ease_in_out": ("Ease In/Out", lambda x: 4 * x ** 3 if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2),
    "bullet_time": ("Bullet Time", lambda x: 0.5 + 0.5 * (2 * x - 1) ** 3),
}

_RETIME_SAMPLES = 16


@dataclass(frozen=True)
class TimingMap:
    """Output-frame clock shared by native export and preview; no per-frame table."""

    settings: RenderSettings
    source_count: int

    def __post_init__(self) -> None:
        if type(self.source_count) is not int or self.source_count < 1:
            raise ValueError("Timing requires at least one source frame.")
        if not all(_positive_number(v) for v in
                   (self.settings.input_fps, self.settings.output_fps, self.settings.retime_speed)):
            raise ValueError("Timing rates must be finite positive numbers.")
        if self.settings.retime_preset not in RETIME_PRESETS:
            raise ValueError("Unknown retime preset.")
        validate_nodes(self.settings.retime_nodes)
        _validate_trim(self.settings)
        if self.settings.trim_start >= self.source_count or self.last_source >= self.source_count:
            raise ValueError("Trim extends beyond the available source frames.")
        _validate_cuts(self.settings, self.last_source)
        if self.settings.temporal_effects or self.settings.gap_repairs:
            from .temporal import active_repairs, validate_effects
            validate_effects(self.settings.temporal_effects, self.settings.gap_repairs, self.source_count)
            active_repairs(self)

    @cached_property
    def clock_key(self):
        """Only the fields that map output ticks to source photos."""
        s = self.settings
        return (self.source_count, s.input_fps, s.output_fps, s.rate, s.trim_start, s.trim_end,
                s.trim_cuts, s.trim_splits, s.hold_seconds, s.retime_enabled, s.retime_speed,
                s.retime_preset, s.retime_nodes)

    @property
    def last_source(self) -> int:
        return self.source_count - 1 if self.settings.trim_end is None else self.settings.trim_end

    @cached_property
    def kept_ranges(self) -> tuple[tuple[int, int], ...]:
        """Source ranges [start, end) between In and Out that are not cut."""
        ranges, start = [], self.settings.trim_start
        for cut_start, cut_end in self.settings.trim_cuts:
            if cut_start > start:
                ranges.append((start, cut_start))
            start = cut_end
        if start <= self.last_source:
            ranges.append((start, self.last_source + 1))
        return tuple(ranges)

    @cached_property
    def pieces(self) -> tuple[tuple[int, int], ...]:
        """Kept ranges further divided at blade splits, in source order."""
        pieces = []
        splits = iter(self.settings.trim_splits)
        split = next(splits, None)
        for start, end in self.kept_ranges:
            while split is not None and split < end:
                pieces.append((start, split))
                start = split
                split = next(splits, None)
            pieces.append((start, end))
        return tuple(pieces)

    @cached_property
    def trimmed_count(self) -> int:
        """Frames that reach the output: In..Out minus cuts."""
        return self.last_source - self.settings.trim_start + 1 - sum(end - start for start, end in self.settings.trim_cuts)

    @cached_property
    def kept_offsets(self) -> tuple[int, ...]:
        """One prefix sum per retained range, regardless of the number of frames or holds."""
        return tuple(accumulate((end - start for start, end in self.kept_ranges[:-1]), initial=0))

    def kept_source(self, index: int) -> int:
        """Source frame of the index-th kept frame."""
        if type(index) is not int or not 0 <= index < self.trimmed_count:
            raise ValueError("Kept frame is outside the clip.")
        if not self.settings.trim_cuts:
            return self.settings.trim_start + index
        segment = bisect_right(self.kept_offsets, index) - 1
        return self.kept_ranges[segment][0] + index - self.kept_offsets[segment]

    def kept_before(self, source: int) -> int:
        """Count retained photos before a source position, including positions in a cut."""
        segment = bisect_right(self.kept_ranges, (source, math.inf)) - 1
        if segment < 0:
            return 0
        start, end = self.kept_ranges[segment]
        return self.kept_offsets[segment] + min(source, end) - start

    def kept_position(self, source: int) -> int | None:
        """Kept index of a source frame, or None when it is trimmed or cut."""
        segment = bisect_right(self.kept_ranges, (source, math.inf)) - 1
        if segment >= 0:
            start, end = self.kept_ranges[segment]
            if source < end:
                return self.kept_offsets[segment] + source - start
        return None

    @property
    def speed(self) -> float:
        return self.settings.retime_speed if self.settings.retime_enabled else 1.0

    @property
    def preset(self) -> str:
        return self.settings.retime_preset if self.settings.retime_enabled else "linear"

    @property
    def curve(self):
        if self.settings.retime_enabled and self.settings.retime_nodes:
            return compile_speed_map(self.settings.retime_nodes, self.trimmed_count, self.settings.input_fps, self.settings.output_fps, self.speed)
        return None

    @cached_property
    def moving_frames(self) -> int:
        if self.curve is not None: return self.curve.moving_frames
        return max(1, math.floor(self.trimmed_count * self.settings.output_fps / self.settings.input_fps / self.speed + 0.5))

    @cached_property
    def hold_frames(self) -> int:
        return math.floor(self.settings.hold_seconds * self.settings.output_fps + 0.5)

    @cached_property
    def output_frames(self) -> int:
        return self.moving_frames + self.hold_frames

    @property
    def duration(self) -> float:
        return self.output_frames / self.settings.output_fps

    def source_tick(self, index: int) -> int:
        """Output frame where kept frame ``index`` (not a source frame number) first appears."""
        if self.curve is not None:
            return math.floor(self.curve.tick(index / max(self.trimmed_count - 1, 1)) + .5)
        if self.preset == "linear":
            tick = index * self.settings.output_fps / self.settings.input_fps / self.speed
        else:
            points = _retime_points(self.preset)
            p = index / max(self.trimmed_count - 1, 1)
            a, b = points[-2:]
            for left, right in zip(points, points[1:]):
                if p < right[0]:
                    a, b = left, right
                    break
            q = a[1] + (b[1] - a[1]) / (b[0] - a[0]) * (p - a[0])
            tick = q * (self.moving_frames - 1)
        return math.floor(tick + 0.5)

    def source_index(self, output_index: int) -> int:
        if type(output_index) is not int or not 0 <= output_index < self.output_frames:
            raise ValueError("Output frame is outside the timeline.")
        # FFmpeg fps keeps the last input at a timestamp when several quantize to one tick.
        output_index = min(output_index, self.moving_frames - 1)
        if (self.settings.input_fps == self.settings.output_fps and self.speed == 1
                and self.preset == "linear" and self.curve is None):
            return self.kept_source(output_index)
        low, high = 0, self.trimmed_count
        while low < high:
            middle = (low + high) // 2
            if self.source_tick(middle) <= output_index:
                low = middle + 1
            else:
                high = middle
        return self.kept_source(max(0, low - 1))


def trimmed_sequence(sequence: Sequence, settings: RenderSettings) -> Sequence:
    timing = TimingMap(settings, sequence.frame_count)
    return replace(sequence, first_number=sequence.first_number + settings.trim_start,
                   frames=sequence.frames[settings.trim_start:timing.last_source + 1])


def kept_frames(sequence: Sequence, settings: RenderSettings) -> tuple[Path, ...]:
    """Source frames that reach the output, in order (In..Out minus cuts)."""
    timing = TimingMap(settings, sequence.frame_count)
    return tuple(frame for start, end in timing.kept_ranges for frame in sequence.frames[start:end])


def cut_select_filter(settings: RenderSettings) -> str | None:
    """Drop cut frames from a contiguous decode of In..Out (``N`` counts from In); None without cuts.

    The bundled FFmpeg has no ``select`` filter, so each frame is stamped with the kept index of the first
    kept frame at or after it (``N`` minus the cut frames before it). A cut frame then shares its timestamp
    with the next kept frame, and ``fps`` keeps the last frame per timestamp: the kept one. Frames cut at
    the very end land past the last kept index, where the retime chain's ``trim`` drops them.
    Commas are escaped for a chain joined with ',' (as retime_filter's setpts). Place it before
    retime_filter so its setpts N counts kept frames only.
    """
    if not settings.trim_cuts:
        return None
    first = settings.trim_start
    kept = "".join(f"-clip(N-{start - first}\\,0\\,{end - start})" for start, end in settings.trim_cuts)
    return f"settb=expr=1,setpts=N{kept},fps=1"


def retime_filter(settings: RenderSettings, frame_count: int, input_fps: float) -> str:
    timing = TimingMap(replace(settings, input_fps=input_fps), frame_count)
    rate = settings.rate or repr(settings.output_fps)
    expression = f"({rate})" if settings.rate else rate
    if timing.curve is not None:
        setpts = timing.curve.expression(max(timing.trimmed_count - 1, 1))
    elif timing.preset == "linear":
        setpts = f"floor(N*{expression}/{input_fps!r}/{timing.speed!r}+0.5)"
    else:
        setpts = _retime_setpts(timing.preset, timing.trimmed_count, timing.moving_frames - 1)
    # tpad counts at the input rate; a positive duration can round to zero for a one-frame trim.
    padding = math.ceil(timing.moving_frames * input_fps / settings.output_fps) + 1
    return (
        f"settb=expr=1/{expression},setpts={setpts},"
        f"tpad=stop_mode=clone:stop={padding},"
        f"fps={rate},trim=end_frame={timing.moving_frames}"
        + (f",tpad=stop_mode=clone:stop={timing.hold_frames}" if timing.hold_frames else "")
    )


@lru_cache(maxsize=len(RETIME_PRESETS))
def _retime_points(preset_id: str) -> tuple[tuple[float, float], ...]:
    g = RETIME_PRESETS[preset_id][1]
    return tuple((g(i / _RETIME_SAMPLES), i / _RETIME_SAMPLES) for i in range(_RETIME_SAMPLES + 1))


def _retime_setpts(preset_id: str, frame_count: int, last_output_tick: int) -> str:
    # presets are the viewer map g (output->source); build its inverse f (source->output)
    # for setpts by sampling g at uniform output positions and swapping axes.
    pts = _retime_points(preset_id)
    p = f"N/{max(frame_count - 1, 1)}"
    expr = _retime_seg(pts[-2], pts[-1], p)
    for i in range(len(pts) - 3, -1, -1):
        expr = f"if(lt({p},{pts[i + 1][0]!r}),{_retime_seg(pts[i], pts[i + 1], p)},{expr})"
    graph = f"floor({expr}*{last_output_tick}+0.5)"
    return graph.replace(",", "\\,")


def _retime_seg(a: tuple[float, float], b: tuple[float, float], p: str) -> str:
    (p0, q0), (p1, q1) = a, b
    slope = (q1 - q0) / (p1 - p0)
    return f"({q0!r}+{slope!r}*({p}-{p0!r}))"


def retime_source_position(preset_id: str, output_pos: float) -> float:
    """Viewer map: output (scrub) position [0,1] -> source frame position [0,1]."""
    if preset_id == "linear":
        return output_pos
    g = RETIME_PRESETS.get(preset_id, RETIME_PRESETS["linear"])[1]
    return g(max(0.0, min(1.0, output_pos)))


def video_filters(settings: RenderSettings, pix_fmt: str, retime: str = "") -> list[str]:
    filters = []
    if retime:
        filters.append(retime)
    if not retime:
        filters.append("fps=" + (settings.rate or f"{settings.output_fps:g}"))
    cf = crop_filter(settings)
    if cf:
        filters.append(cf)
    sf = scale_filter(settings)
    if sf:
        filters.append(sf)
    if pix_fmt:
        filters.append(f"format={pix_fmt}")
    return filters


def _scale_tag(settings: RenderSettings) -> str:
    return settings.scale if settings.scale != "custom" or not settings.custom_width or not settings.custom_height else f"{settings.custom_width}x{settings.custom_height}"


def output_path(sequence: Sequence, output_dir: Path | str, settings: RenderSettings, name_template: str | None = None) -> Path:
    """Readable per-sequence name; None reads the export-name-template preference."""
    from .naming import LEGACY_TEMPLATE, render_name, resolve_template
    template = resolve_template(name_template)
    if template == LEGACY_TEMPLATE:
        return legacy_output_path(sequence, output_dir, settings)
    codec = delivery_codec(settings, legacy=True)
    stem = render_name(template, prefix=settings.output_basename.strip() or sequence.directory.name,
                       sequence=sequence.frames[0].stem,
                       folder=sequence.directory.name, codec=codec.id.split("_")[0], fps=f"{settings.output_fps:g}fps",
                       # shortcut: "original"/"4k" for preset scales; exact pixels would need a header probe here.
                       size=_scale_tag(settings))
    return Path(output_dir) / f"{stem}{codec.extension}"


def legacy_output_path(sequence: Sequence, output_dir: Path | str, settings: RenderSettings) -> Path:
    """The pre-template, hash-based name (LEGACY_TEMPLATE); kept byte-for-byte."""
    codec = delivery_codec(settings, legacy=True)
    base = _safe_slug(settings.output_basename or sequence.directory.name)
    scale_tag = _scale_tag(settings)
    name = f"{base}_src{_source_id(sequence)}_seq{sequence.first_number:0{sequence.digits}d}_{codec.id}_{settings.input_fps:g}in-{settings.output_fps:g}out_{scale_tag}"
    if settings.retime_enabled and (settings.retime_preset != "linear" or settings.retime_speed != 1.0):
        tag = settings.retime_preset if settings.retime_preset != "linear" else f"{settings.retime_speed:g}"
        name += f"_rt{tag}"
    return Path(output_dir) / f"{name}{codec.extension}"


# Keep saved source coordinates and prevent orientation tags from reaching output players.
STORED_RASTER_FILTER = "sidedata=mode=delete:type=DISPLAYMATRIX"


def ffmpeg_command(sequence: Sequence, output_dir: Path | str, settings: RenderSettings) -> tuple[list[str], Path]:
    if settings.pan_zoom_enabled or settings.straighten_enabled or settings.transform_enabled or settings.warp_enabled or settings.lens_profile or (settings.lens_manual_enabled and settings.lens_manual_amount):
        raise ValueError("Pan & Zoom, Level, Transform and Warp require the native renderer for 16-bit processing.")
    validate_deflicker(settings)
    if settings.deflicker_enabled and settings.deflicker_strength > 0:
        raise ValueError("Deflicker requires native analysis and export; use a native render job")
    codec = delivery_codec(settings)
    destination = output_path(sequence, output_dir, settings)
    source = trimmed_sequence(sequence, settings)
    input_duration = source.frame_count / settings.input_fps
    command = [
        "ffmpeg",
        "-y",
        "-noautorotate",
        # Normalize before decoding so mixed EXIF tags cannot reset the timing graph.
        "-display_rotation:v:0", "0",
        "-framerate",
        str(settings.input_fps),
        "-start_number",
        source.start_number,
        "-t",
        str(input_duration),
        "-i",
        str(sequence.pattern),
    ]

    filters = [STORED_RASTER_FILTER, *filter(None, [cut_select_filter(settings)]), *video_filters(settings, codec.pix_fmt, retime_filter(settings, sequence.frame_count, settings.input_fps))]
    if filters:
        command.extend(["-vf", ",".join(filters)])

    command.extend(["-c:v", codec.codec])
    frames = TimingMap(settings, sequence.frame_count).output_frames if settings.rate_control == "size" else None
    command.extend(encoder_options(settings, codec, frames))
    if settings.timecode:
        command.extend(["-timecode", settings.timecode])
    command.extend(["-pix_fmt", codec.pix_fmt, str(destination)])
    return command, destination


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip()).strip("._")
    return slug or "timelapse"


def _source_id(sequence: Sequence) -> str:
    source = "\0".join(
        (
            str(sequence.directory.resolve()),
            sequence.prefix,
            sequence.suffix,
            str(sequence.digits),
            str(sequence.first_number),
        )
    )
    return hashlib.sha256(source.encode()).hexdigest()[:12]
