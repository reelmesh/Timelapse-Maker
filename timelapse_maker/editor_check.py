"""Editor-ready output check: what a video editor will see in each planned file, with plain warnings.

Pure: settings plus the output geometry the caller already knows (width, height, frame count). GUI, CLI and MCP
share it; nothing here reads media.
"""
from .engine import BROADCAST_RATES, CODEC_FAMILIES, delivery_codec

# pix_fmt -> (bit depth, chroma, RGB). Output range follows the format: the native renderer writes YUV as limited
# (video) range and RGB as full range (ffprobe on its renders: yuv* "tv", gbrp16le "pc").
_FORMATS = {'yuv420p': (8, '4:2:0', False), 'yuv422p': (8, '4:2:2', False),
            'yuv420p10le': (10, '4:2:0', False), 'p010le': (10, '4:2:0', False),
            'yuv422p10le': (10, '4:2:2', False), 'yuv444p10le': (10, '4:4:4', False),
            'yuv444p12le': (12, '4:4:4', False), 'uyvy422': (8, '4:2:2', False),
            'gbrp16le': (16, '4:4:4 RGB', True), 'rgb48be': (16, '4:4:4 RGB', True)}
EDITOR_RATES = (23.976, 24., 25., 29.97, 30., 48., 50., 59.94, 60., 100., 119.88, 120.)
_ARCHIVE = {'vp9_webm': 'Many editors cannot import WebM. Choose ProRes or DNxHR for editing.',
            'av1_webm': 'AV1 software encoding can be slow.',
            'huffyuv_mkv': 'HuffYUV in Matroska has limited editor support. Keep the original photos.',
            'ffv1_mkv': 'FFV1 in MKV is an archive format; many editors cannot import it.'}
_RESOLVE_ADVICE = {'h264_mp4': 'H.264', 'h265_mp4': 'H.265', 'av1_webm': 'AV1'}


def _standard(fps: float) -> bool:
    return any(abs(fps - rate) < .01 for rate in EDITOR_RATES)


def rate_label(fps, rate=''):
    """Keep 24000/1001 visibly distinct from a project using literal 23.976."""
    return (rate or f'{fps:.9g}') + ' fps'


def editor_check(settings, width: int, height: int, frames: int) -> dict:
    """Facts and warnings for one output. ``width``/``height`` are output pixels, ``frames`` output frames."""
    codec = delivery_codec(settings)
    bits, chroma, rgb = _FORMATS[codec.pix_fmt]
    fps = float(settings.output_fps)
    warnings = []
    if not _standard(fps):
        warnings.append(f'{fps:g} fps falls outside standard editing rates. Editors may conform or drop frames.')
    elif not settings.rate:
        for rate, value in BROADCAST_RATES.items():
            if fps == round(value, 3):
                warnings.append(f'{fps:g} fps is a decimal rate. For a broadcast timeline choose {rate} fps.')
    if abs(settings.input_fps - fps) > 1e-6:
        warnings.append(f'Input {rate_label(settings.input_fps)} and output {rate_label(fps, settings.rate)} differ. '
                        'Frames may be dropped or repeated.')
    if settings.output_colour.startswith('tag-'):
        tag = 'sRGB' if settings.output_colour == 'tag-srgb' else 'Rec. 709'
        warnings.append(f'Tag only · {tag}. Pixel values keep their original transfer.')
    elif settings.output_colour == 'convert-bt709':
        warnings.append('Transfer conversion to Rec. 709 requires a tagged sRGB picture.')
    if chroma in ('4:2:0', '4:2:2') and (width % 2 or (chroma == '4:2:0' and height % 2)):
        warnings.append(f'{width} × {height} is odd for {chroma}; encoders need an even size. Adjust the crop or scale.')
    family = CODEC_FAMILIES[settings.codec_id]
    if name := _RESOLVE_ADVICE.get(family):
        warnings.append(f'Resolve Free on Linux may reject {name}. Try ProRes or DNxHR HQX (MOV).')
    if bits == 8:
        warnings.append('8-bit skies can show banding after grading. Use 10-bit for editing.')
    if family == 'dnxhr_mov' and (width < 256 or height < 120):
        warnings.append('DNxHR needs at least 256 × 120 pixels. Increase the output size or choose another codec.')
    if settings.codec_id in ('h264_lossless_mp4', 'h265_lossless_mp4'):
        warnings.append('Lossless after conversion to 10-bit YUV 4:4:4. Some editors cannot decode this profile. '
                        'Choose FFV1 to retain 16-bit RGB.')
    if family in _ARCHIVE:
        warnings.append(_ARCHIVE[family])
    if family == 'raw_rgb_mov' and frames > 0:
        from .size_estimate import uncompressed_demand
        size, rate = uncompressed_demand(settings, width, height, frames)
        warnings.append(f'Uncompressed video needs {size / 1e9:.2f} GB before overhead. '
                        f'Real-time playback needs {rate / 1e6:.1f} MB/s sustained.')
    if family in ('h264_mp4', 'h265_mp4') and max(width, height) > 4096:
        warnings.append(f'{max(width, height)} px is beyond what many hardware decoders play smoothly; '
                        'ProRes or DNxHR edits more easily at this size.')
    return {'codec_id': settings.codec_id, 'codec': codec.label, 'fps': fps, 'width': width, 'height': height,
            'bit_depth': bits, 'chroma': chroma, 'colour_range': 'full' if rgb or settings.output_range == 'full' else 'limited',
            'rate': settings.rate, 'timecode': settings.timecode,
            'frames': frames, 'seconds': frames / fps, 'warnings': warnings}


def check_outputs(outputs) -> list[dict]:
    """``outputs``: (name, settings, width, height, frames) per planned file. Adds a warning where frame rates or
    sizes differ between outputs, since they usually share one editor timeline."""
    checks = [{'name': name, **editor_check(settings, width, height, frames)}
              for name, settings, width, height, frames in outputs]
    rates = {rate_label(c['fps'], c['rate']) for c in checks}
    sizes = {(c['width'], c['height']) for c in checks}
    for c in checks:
        if len(rates) > 1:
            other = rates - {rate_label(c['fps'], c['rate'])}
            c['warnings'].append(f'Other outputs use {", ".join(sorted(other))}. '
                                 'One editor timeline plays them at one rate.')
        if len(sizes) > 1:
            c['warnings'].append('Other outputs have a different size.')
    return checks


def check_summary(checks, errors=(), skipped=0, *, destination=True) -> str:
    """Warnings are compatibility advice. Failed or omitted checks leave the batch incomplete."""
    if not checks and not errors and not skipped:
        return 'No planned files.'
    count = len(checks)
    parts = [f'{count:,} output{"" if count == 1 else "s"} checked']
    warned = sum(bool(check['warnings']) for check in checks)
    if warned:
        parts.append(f'{warned:,} with warnings')
    if errors:
        parts.append(f'{len(errors):,} failed')
    if skipped:
        parts.append(f'{skipped:,} more not checked')
    if not destination:
        parts.append('choose an output folder')
    elif not (warned or errors or skipped):
        parts.append('ready for an editor')
    return ' · '.join(parts)


def describe(check: dict) -> list[tuple[str, str]]:
    """(label, value) rows for display."""
    return [('Frame rate', rate_label(check['fps'], check.get('rate'))),
            *([('MOV start', check['timecode'])] if check.get('timecode') else []),
            ('Size', f"{check['width']} × {check['height']}"),
            ('Codec', check['codec']),
            ('Bit depth', f"{check['bit_depth']}-bit" +
             (' input' if check['codec_id'] in ('prores_4444_mov', 'prores_4444_xq_mov') else '')),
            ('Chroma', check['chroma']),
            ('Colour range', 'Full (RGB)' if 'RGB' in check['chroma'] else
             'Full (video)' if check['colour_range'] == 'full' else 'Limited (video)'),
            ('Duration', f"{check['seconds']:.2f} s · {check['frames']:,} frames")]
