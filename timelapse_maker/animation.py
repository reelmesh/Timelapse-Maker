"""Structural and timing checks for staged native animations. Keep image data on disk."""
from fractions import Fraction
import hashlib
import os
import stat
import struct
import zlib


def animation_rate(settings, format, count):
    if count < 2:
        raise ValueError('Each animation needs at least two output ticks.')
    rate = Fraction(settings.rate or str(settings.output_fps))
    maximum = 50 if format == 'gif' else 120
    if not 1 <= rate <= maximum:
        raise ValueError(f'Choose a rate between 1 and {maximum} fps for this animation.')
    if format == 'apng' and max(rate.numerator, rate.denominator) > 65535:
        raise ValueError('APNG cannot store this exact frame delay. Choose a standard rate.')
    return rate


def _check(condition):
    if not condition:
        raise ValueError('Animation data, loop count or timing differs from the reviewed output.')


class _Reader:
    def __init__(self, stream, cancelled):
        self.stream = stream
        self.cancelled = cancelled
        self.digest = hashlib.sha256()

    def read(self, length):
        if self.cancelled():
            raise ValueError('Animation verification cancelled.')
        _check(0 <= length <= 1024**2)
        data = self.stream.read(length)
        _check(len(data) == length)
        self.digest.update(data)
        return data

    def skip(self, length, crc=None):
        while length > 0:
            data = self.read(min(length, 1024**2))
            if crc is not None:
                crc = zlib.crc32(data, crc)
            length -= len(data)
        return crc


def _apng(reader, size, count, length):
    read = reader.read
    _check(read(8) == b'\x89PNG\r\n\x1a\n')
    seen = set()
    sequence = frames = 0
    data = False
    while True:
        n, kind = struct.unpack('>I4s', read(8))
        crc = zlib.crc32(kind)
        if kind in (b'IDAT', b'fdAT'):
            _check(n > 0 and frames and (frames == 1) == (kind == b'IDAT'))
            if kind == b'fdAT':
                _check(n > 4)
                header = read(4)
                _check(int.from_bytes(header, 'big') == sequence)
                sequence += 1
                n -= 4
                crc = zlib.crc32(header, crc)
            crc = reader.skip(n, crc)
            data = True
        else:
            sizes = {b'IHDR': 13, b'sRGB': 1, b'cHRM': 32, b'gAMA': 4, b'cICP': 4, b'pHYs': 9,
                     b'acTL': 8, b'fcTL': 26, b'IEND': 0}
            _check(sizes.get(kind) == n and (frames == 0 or kind in (b'fcTL', b'IEND')))
            _check((seen or kind == b'IHDR') and (kind == b'fcTL' or kind not in seen))
            seen.add(kind)
            chunk = read(n)
            crc = zlib.crc32(chunk, crc)
            if kind == b'IHDR':
                _check(struct.unpack('>IIBBBBB', chunk) == (*size, 16, 2, 0, 0, 0))
            elif kind == b'acTL':
                _check(struct.unpack('>II', chunk) == (count, 0))
            elif kind == b'fcTL':
                seq, w, h, x, y, num, den, dispose, blend = struct.unpack('>IIIIIHHBB', chunk)
                _check(seq == sequence and b'acTL' in seen and num and den and (not frames or data))
                _check(0 < w <= size[0] - x and 0 < h <= size[1] - y and dispose <= 2 and blend <= 1)
                _check(frames or (w, h) == size)
                sequence += 1
                frames += 1
                data = False
                yield Fraction(num, den)
            elif kind == b'IEND':
                _check(data and frames == count)
        _check(crc == int.from_bytes(read(4), 'big'))
        if kind == b'IEND':
            break


def _gif(reader, size, count, length):
    read = reader.read
    header = read(13)
    _check(header[:6] == b'GIF89a' and struct.unpack_from('<HH', header, 6) == size and header[10] & 0x87 == 0x87)
    reader.skip(256 * 3)
    _check(read(19) == b'!\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00')
    for _ in range(count):
        gce = read(8)
        _check(gce[:4] == b'!\xf9\x04\x04' and not gce[7])
        _check(read(11) == b',' + struct.pack('<HHHHBB', 0, 0, *size, 0, 8))
        data = False
        while n := read(1)[0]:
            read(n)
            data = True
        _check(data)
        yield Fraction(int.from_bytes(gce[4:6], 'little'), 100)
    _check(read(1) == b';')


def _webp(reader, size, count, length):
    read = reader.read
    le = lambda n: int.from_bytes(read(n), 'little')
    _check(read(4) == b'RIFF' and le(4) == length - 8 and read(8) == b'WEBPVP8X')
    _check(le(4) == 10 and le(4) in (2, 18) and (le(3) + 1, le(3) + 1) == size)
    _check(read(4) == b'ANIM' and le(4) == 6)
    read(4)
    _check(le(2) == 0)
    for _ in range(count):
        _check(read(4) == b'ANMF')
        outer = le(4)
        _check(le(6) == 0 and (le(3) + 1, le(3) + 1) == size)
        delay = le(3)
        _check(le(1) == 0 and read(4) == b'VP8L')
        payload = le(4)
        _check(payload > 5 and outer == 24 + payload + payload % 2 and le(1) == 0x2F)
        # VP8L stores each side minus one in 14 bits, followed by alpha and version flags.
        _check(le(4) == (size[0] - 1) | ((size[1] - 1) << 14))
        reader.skip(payload - 5)
        if payload % 2:
            _check(le(1) == 0)
        yield Fraction(delay, 1000)


def verify_animation(path, format, size, clip, cancelled, on_tick):
    """Check every duration including the last hold, with no accumulation of rounding error."""
    parser = {'apng': _apng, 'gif': _gif, 'animated-webp': _webp}[format]
    rate = animation_rate(clip.settings, format, clip.count)
    ticks = {'apng': rate.numerator, 'gif': 100, 'animated-webp': 1000}[format]
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        _check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
               32 <= info.st_size <= clip.count * (size[0] * size[1] * 16 + 1024**2))
        reader = _Reader(stream, cancelled)
        elapsed = Fraction()
        count = 0
        for n, delay in enumerate(parser(reader, size, clip.count, info.st_size), 1):
            elapsed += delay
            boundary = (2 * n * ticks * rate.denominator + rate.numerator) // (2 * rate.numerator)
            _check(n <= clip.count and delay > 0 and elapsed == Fraction(boundary, ticks))
            on_tick(n, delay)
            count = n
        _check(count == clip.count and stream.tell() == info.st_size and not stream.read(1))
        after = path.lstat()
        _check(os.path.samestat(info, after) and
               (info.st_size, info.st_mtime_ns, info.st_ctime_ns) == (after.st_size, after.st_mtime_ns, after.st_ctime_ns))
    return dict(bytes=info.st_size, sha256=reader.digest.hexdigest(), duration=str(elapsed), loop=0, alpha=False)
