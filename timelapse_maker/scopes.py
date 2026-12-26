"""Signal scopes of the worker's bounded RGB48 PNG. No display conversion or 8-bit round trip."""
from dataclasses import dataclass
import struct
import zlib

from .preview import MAX_IMAGE_BYTES, MAX_PREVIEW_SIZE


SIZE = 128
_RGB = struct.Struct('>HHH')


@dataclass(frozen=True)
class Scopes:
    width: int
    height: int
    histogram: tuple[tuple[int, ...], ...]  # 256 code bins per channel
    waveform: tuple[int, ...]               # row zero = black, columns run left to right
    parade: tuple[tuple[int, ...], ...]
    shadows: int                            # pixels with at least one channel at code 0
    highlights: int                         # pixels with at least one channel at code 65,535


def _scanlines(data):
    """Unpack only a non-interlaced native RGB16 preview, with a hard inflation limit."""
    invalid = 'Image scopes need a complete 16-bit RGB frame preview.'
    if (len(data) > MAX_IMAGE_BYTES or len(data) < 58 or data[:16] != b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR'
            or data[24:29] != b'\x10\x02\0\0\0' or data[-12:] != b'\0\0\0\0IEND\xaeB\x60\x82'):
        raise ValueError(invalid)
    width, height = struct.unpack_from('>2I', data, 16)
    if min(width, height) < 2 or max(width, height) > MAX_PREVIEW_SIZE:
        raise ValueError(invalid)
    offset = 8
    encoded = bytearray()
    while offset < len(data) - 12:
        if offset + 12 > len(data) - 12:
            raise ValueError(invalid)
        length, kind = struct.unpack_from('>I4s', data, offset)
        end = offset + length + 8
        if end + 4 > len(data) - 12 or zlib.crc32(data[offset+4:end]) != struct.unpack_from('>I', data, end)[0]:
            raise ValueError(invalid)
        if kind == b'IDAT':
            encoded.extend(data[offset+8:end])
        elif offset > 8 and not (kind[0] & 32):  # unsupported critical chunk
            raise ValueError(invalid)
        offset = end + 4
    expected = height * (1 + width * _RGB.size)
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(encoded, expected + 1)
    except zlib.error as exc:
        raise ValueError(invalid) from exc
    if len(raw) != expected or not decoder.eof or decoder.unused_data:
        raise ValueError(invalid)
    return width, height, raw


def _unfilter(kind, row, previous):
    if kind == 0:
        return row
    if kind > 4:
        raise ValueError('Invalid PNG scanline filter.')
    result = bytearray(row)
    for i, above in enumerate(previous):
        left = result[i-6] if i >= 6 else 0
        if kind == 1:
            predictor = left
        elif kind == 2:
            predictor = above
        elif kind == 3:
            predictor = (left + above) // 2
        else:
            corner = previous[i-6] if i >= 6 else 0
            a, b, c = abs(above - corner), abs(left - corner), abs(left + above - 2 * corner)
            predictor = left if a <= b and a <= c else above if b <= c else corner
        result[i] = (result[i] + predictor) & 255
    return result


def measure(data, cancelled=lambda: False):
    """Count every sampled pixel. Luma uses Rec. 709 weights on full-range RGB signal codes."""
    width, height, raw = _scanlines(data)
    rh, gh, bh = histogram = [[0] * 256 for _ in range(3)]
    rd, gd, bd, wave = [[0] * (SIZE * SIZE) for _ in range(4)]
    columns = tuple(x * SIZE // width for x in range(width))
    shadows = highlights = 0
    stride = 1 + width * _RGB.size
    previous = bytes(stride - 1)
    for offset in range(0, len(raw), stride):
        if cancelled():
            raise ValueError('Image scopes cancelled.')
        previous = _unfilter(raw[offset], raw[offset+1:offset+stride], previous)
        for column, (r, g, b) in zip(columns, _RGB.iter_unpack(previous)):
            rh[r >> 8] += 1
            gh[g >> 8] += 1
            bh[b >> 8] += 1
            rd[(r >> 9) * SIZE + column] += 1
            gd[(g >> 9) * SIZE + column] += 1
            bd[(b >> 9) * SIZE + column] += 1
            wave[((2126*r + 7152*g + 722*b) // (10000 * 512)) * SIZE + column] += 1
            shadows += r == 0 or g == 0 or b == 0
            highlights += r == 65535 or g == 65535 or b == 65535
    return Scopes(width, height, tuple(map(tuple, histogram)), tuple(wave),
                  tuple(map(tuple, (rd, gd, bd))), shadows, highlights)
