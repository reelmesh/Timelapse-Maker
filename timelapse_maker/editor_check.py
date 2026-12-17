"""Editor-ready output check: what a video editor will see in each planned file, with plain warnings.

Pure: settings plus the output geometry the caller already knows (width, height, frame count). GUI, CLI and MCP
share it; nothing here reads media.
"""
from .engine import CODECS, CODEC_FAMILIES

# pix_fmt -> (bit depth, chroma, RGB). Output range follows the format: the native renderer writes YUV as limited
# (video) range and RGB as full range (ffprobe on its renders: yuv* "tv", gbrp16le "pc").
_FORMATS = {'yuv420p': (8, '4:2:0', False), 'yuv422p': (8, '4:2:2', False),
            'yuv420p10le': (10, '4:2:0', False), 'p010le': (10, '4:2:0', False),
            'yuv422p10le': (10, '4:2:2', False), 'gbrp16le': (16, '4:4:4 RGB', True)}
EDITOR_RATES = (23.976, 24., 25., 29.97, 30., 48., 50., 59.94, 60., 100., 119.88, 120.)
_ARCHIVE = {'vp9_webm': 'Many editors cannot import WebM; choose ProRes, DNxHR or H.265 for editing.',
            'ffv1_mkv': 'FFV1 in MKV is an archive format; many editors cannot import it.'}


def _standard(fps: float) -> bool:
    return any(abs(fps - rate) < .01 for rate in EDITOR_RATES)


def editor_check(settings, width: int, height: int, frames: int) -> dict:
    """Facts and warnings for one output. ``width``/``height`` are output pixels, ``frames`` output frames."""
    codec = CODECS[settings.codec_id]
    bits, chroma, rgb = _FORMATS[codec.pix_fmt]
    fps = float(settings.output_fps)
    warnings = []
    if not _standard(fps):
        warnings.append(f'{fps:g} fps is not a standard editing rate; editors may conform or drop frames.')
    if abs(settings.input_fps - fps) > 1e-6:
        warnings.append(f'Frames are played at {settings.input_fps:g} fps but written at {fps:g} fps, '
                        'so some are dropped or repeated.')
    if not rgb and (width % 2 or (chroma == '4:2:0' and height % 2)):
        warnings.append(f'{width} × {height} is odd for {chroma}; encoders need an even size. Adjust the crop or scale.')
    if bits == 8:
        warnings.append('8-bit: fine to watch, but heavy grading can band skies. Choose a 10-bit codec to grade.')
    family = CODEC_FAMILIES[settings.codec_id]
    if family in _ARCHIVE:
        warnings.append(_ARCHIVE[family])
    if family in ('h264_mp4', 'h265_mp4') and max(width, height) > 4096:
        warnings.append(f'{max(width, height)} px is beyond what many hardware decoders play smoothly; '
                        'ProRes or DNxHR edits more easily at this size.')
    return {'codec_id': settings.codec_id, 'codec': codec.label, 'fps': fps, 'width': width, 'height': height,
            'bit_depth': bits, 'chroma': chroma, 'colour_range': 'full' if rgb else 'limited',
            'frames': frames, 'seconds': frames / fps, 'warnings': warnings}


def check_outputs(outputs) -> list[dict]:
    """``outputs``: (name, settings, width, height, frames) per planned file. Adds a warning where frame rates or
    sizes differ between outputs, since they usually share one editor timeline."""
    checks = [{'name': name, **editor_check(settings, width, height, frames)}
              for name, settings, width, height, frames in outputs]
    rates = {c['fps'] for c in checks}
    sizes = {(c['width'], c['height']) for c in checks}
    for c in checks:
        if len(rates) > 1:
            c['warnings'].append(f'Other outputs use {", ".join(f"{r:g}" for r in sorted(rates - {c["fps"]}))} fps; '
                                 'one editor timeline plays them at one rate.')
        if len(sizes) > 1:
            c['warnings'].append('Other outputs have a different size.')
    return checks


def describe(check: dict) -> list[tuple[str, str]]:
    """(label, value) rows for display."""
    return [('Frame rate', f"{check['fps']:g} fps"),
            ('Size', f"{check['width']} × {check['height']}"),
            ('Codec', check['codec']),
            ('Bit depth', f"{check['bit_depth']}-bit"),
            ('Chroma', check['chroma']),
            ('Colour range', 'Full (RGB)' if check['colour_range'] == 'full' else 'Limited (video)'),
            ('Duration', f"{check['seconds']:.2f} s · {check['frames']:,} frames")]
