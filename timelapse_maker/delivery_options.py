"""Portable, typed delivery controls shared by project files, presets and worker commands."""
from __future__ import annotations

ENCODER_FIELDS = (
    "enc_speed", "enc_tune", "enc_profile", "enc_level", "rate_control", "bitrate_kbps", "target_mib",
    "two_pass", "output_range",
)
ADVANCED_FIELDS = (*ENCODER_FIELDS, "scale_algorithm", "sharpen", "output_colour", "metadata_mode", "metadata_comment")
RANGES = {"bitrate_kbps": (64, 300_000), "target_mib": (1, 1_000_000), "sharpen": (0, 100)}
SAMPLERS = ("lanczos", "bicubic", "bilinear", "area", "neighbor", "spline")
H264_LEVELS = ("3.1", "3.2", "4.0", "4.1", "4.2", "5.0", "5.1", "5.2", "6.0", "6.1", "6.2")
VP9_SPEEDS = {"fast": "4", "medium": "1", "slow": "0"}
AV1_SPEEDS = {"fast": "6", "medium": "4", "slow": "2"}
VP9 = ("vp9_webm", "vp9_10bit_webm")
AV1 = ("av1_webm", "av1_10bit_webm", "av1_12bit_webm")
X26X = ("h264_mp4", "h265_mp4", "h265_10bit_mp4")
PASS_FRAME_LIMIT = 50_000


def choices(codec_id):
    """First in each list is the neutral choice for switching profiles."""
    options = {
        "rate_control": ("quality",),
        "enc_speed": ("",), "enc_tune": ("",), "enc_profile": ("",), "enc_level": ("",),
        "scale_algorithm": SAMPLERS,
        "output_colour": ("source", "tag-srgb", "tag-bt709", "convert-bt709"),
        "output_range": ("auto",),
        "metadata_mode": ("workflow", "none", "custom"),
    }
    if codec_id in X26X or codec_id in VP9 or codec_id in AV1:
        options["rate_control"] = ("quality", "bitrate", "size")
    if codec_id in X26X:
        options["enc_speed"] = ("", "ultrafast", "superfast", "veryfast", "faster", "fast",
                                "medium", "slow", "slower", "veryslow")
        options["output_range"] = ("auto", "limited", "full")
        options["enc_tune"] = ("", "animation", "grain", "fastdecode", "zerolatency")
        if codec_id == "h264_mp4":
            options["enc_tune"] += ("film", "stillimage")
            options["enc_profile"] = ("", "baseline", "main", "high")
            options["enc_level"] = ("", *H264_LEVELS)
    elif codec_id in VP9 or codec_id in AV1:
        options["enc_speed"] = ("", *(VP9_SPEEDS if codec_id in VP9 else AV1_SPEEDS))
        options["enc_tune"] = ("", "psnr", "ssim")
    return options


def validate_options(settings):
    for name, options in choices(settings.codec_id).items():
        value = getattr(settings, name)
        if not isinstance(value, str) or value not in options:
            raise ValueError(f"Unsupported {name.replace('_', ' ')} for this codec.")
    for name, (low, high) in RANGES.items():
        value = getattr(settings, name)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{name.replace('_', ' ')} must be an integer from {low} to {high}.")
    if type(settings.two_pass) is not bool or settings.two_pass and (
            settings.codec_id not in VP9 or settings.rate_control == "quality"):
        raise ValueError("Two-pass encoding requires VP9 with a bitrate or target size.")
    if (settings.enc_profile or settings.enc_level) and settings.rate_control == "quality" and not settings.crf:
        raise ValueError("H.264 CRF 0 requires automatic profile and level.")
    text = settings.metadata_comment
    if (not isinstance(text, str) or not text.isprintable() or text.startswith("--")
            or len(text.encode("utf-8")) > 2048):
        raise ValueError("Use up to 2048 UTF-8 bytes of printable text for the comment.")
    if settings.metadata_mode == "custom" and not text.strip():
        raise ValueError("Enter a custom comment or choose automatic metadata.")


def target_kbps(settings, frames):
    if settings.rate_control == "quality":
        return None
    if settings.rate_control == "bitrate":
        return settings.bitrate_kbps
    if type(frames) is not int or frames < 1:
        raise ValueError("A target size needs the final output duration.")
    value = round(settings.target_mib * 2**20 * 8 * settings.output_fps / (1000 * frames))
    low, high = RANGES["bitrate_kbps"]
    if not low <= value <= high:
        raise ValueError(f"This size and duration need {value:,} kb/s. Choose a size within {low}–{high:,} kb/s.")
    return value


def encoder_options(settings, codec, frames):
    defaults = codec.options(settings.crf)
    flags = dict(zip(defaults[::2], defaults[1::2]))
    if (kbps := target_kbps(settings, frames)) is not None:
        del flags["-crf"]
        flags["-b:v"] = str(kbps * 1000)
    if settings.enc_speed:
        if codec.id in VP9 or codec.id in AV1:
            speeds = VP9_SPEEDS if codec.id in VP9 else AV1_SPEEDS
            flags["-cpu-used"] = speeds[settings.enc_speed]
        else:
            flags["-preset"] = settings.enc_speed
    for option, value in (("-tune", settings.enc_tune), ("-profile:v", settings.enc_profile),
                          ("-level", settings.enc_level)):
        if value:
            flags[option] = value
    return tuple(value for item in flags.items() for value in item)


def special_sampling(settings):
    return (settings.scale_algorithm != "lanczos" or bool(settings.sharpen)
            or settings.output_colour == "convert-bt709" or settings.output_range != "auto")


def output_filters(settings, scale):
    """Stay in RGB16 for resizing, sharpening and transfer, before chroma subsampling."""
    if settings.scale_algorithm not in SAMPLERS:
        raise ValueError("Choose a supported scaling algorithm.")
    chain = [scale.replace("flags=lanczos", f"flags={settings.scale_algorithm}")] if scale else []
    if settings.sharpen:
        amount = settings.sharpen
        if type(amount) is not int or not 1 <= amount <= 100:
            raise ValueError("Sharpening must be an integer from 0 to 100.")
        matrix = f"0 -{amount} 0 -{amount} {100 + 4 * amount} -{amount} 0 -{amount} 0"
        chain += ["format=gbrp16le", "convolution=" + ":".join(
            f"{i}m='{matrix}':{i}rdiv=0.01" for i in range(3))]
    if settings.output_colour == "convert-bt709":
        srgb = "(val/65535)"
        linear = f"if(lte({srgb},0.04045),{srgb}/12.92,pow(({srgb}+0.055)/1.055,2.4))"
        rec709 = f"65535*if(lt({linear},0.018),4.5*{linear},1.099*pow({linear},0.45)-0.099)+0.5"
        chain += ["format=gbrp16le", "lutrgb=" + ":".join(f"{plane}='{rec709}'" for plane in "rgb")]
    if settings.output_range != "auto":
        output = "pc" if settings.output_range == "full" else "tv"
        chain += ["format=gbrp16le", f"scale=iw:ih:in_range=pc:out_range={output}:out_color_matrix=bt709"]
    return ",".join(chain)
