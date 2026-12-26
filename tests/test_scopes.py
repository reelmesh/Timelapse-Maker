"""Full-range RGB16 diagnostics include low bits that an 8-bit display would discard."""
import struct
import zlib

import pytest

from timelapse_maker.scopes import SIZE, measure
from test_frame_preview import png


def _png(raw):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    frame = png(2, 2)
    compressed = zlib.compress(raw)
    return frame[:33] + chunk(b'IDAT', compressed[:3]) + chunk(b'IDAT', compressed[3:]) + frame[-12:]


def test_histogram_waveform_and_rgb_parade_keep_sub_display_clipping_precision():
    data = _png(b'\0' + struct.pack('>6H', 0, 0, 0, 65535, 32768, 0) +
                b'\0' + struct.pack('>6H', 1, 1, 1, 65534, 65534, 65534))
    sample = measure(data)
    assert (sample.shadows, sample.highlights) == (2, 1)
    assert sample.histogram[1][128] == 1
    assert sample.histogram[2][0] == 3
    assert sample.waveform[0] == 2
    assert sample.waveform[(SIZE - 1) * SIZE + SIZE // 2] == 1
    assert sample.parade[0][(SIZE - 1) * SIZE + SIZE // 2] == 2
    assert sample.parade[1][(SIZE // 2) * SIZE + SIZE // 2] == 1
    assert all(sum(channel) == 4 for channel in (*sample.histogram, *sample.parade, sample.waveform))


@pytest.mark.parametrize('kind', range(5))
def test_scanline_filters(kind):
    # Uniform code bytes use left, above, their average or the Paeth predictor.
    top = bytes([12]) * 12
    left = (12, 12, 0, 6, 0)[kind]
    right = (12, 0, 0, 0, 0)[kind]
    sample = measure(_png(b'\0' + top + bytes([kind]) + bytes([left]) * 6 + bytes([right]) * 6))
    assert all(channel[12] == 4 for channel in sample.histogram)


@pytest.mark.parametrize('data', [png(depth=8), png(width=1153), png()[:-1], _png(bytes(27)),
                                  _png(b'\5' + bytes(25)), _png(bytes(500000))])
def test_bad_format_inflation_limit_or_scanline(data):
    with pytest.raises(ValueError):
        measure(data)


def test_checks_integrity_and_cancellation():
    frame = bytearray(png())
    frame[-13] ^= 1
    with pytest.raises(ValueError):
        measure(frame)
    with pytest.raises(ValueError, match='cancelled'):
        measure(png(), lambda: True)
