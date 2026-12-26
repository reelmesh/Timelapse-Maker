"""Bounded image headers for the inspector; never decode pixels or infer edit support."""
from concurrent.futures import CancelledError
import os
from pathlib import Path
import stat
import struct
import zlib


MAX_METADATA_BYTES = 2 * 1024 * 1024
MAX_RECORDS = 4096


class _Reader:
    def __init__(self, stream, size, cancelled):
        self.stream, self.size, self.cancelled = stream, size, cancelled
        self.remaining = MAX_METADATA_BYTES

    def read(self, offset, length):
        if self.cancelled and self.cancelled():
            raise CancelledError()
        if offset < 0 or length < 0 or offset + length > self.size:
            raise ValueError("Truncated or invalid image metadata.")
        self.remaining -= length
        if self.remaining < 0:
            raise ValueError("Image metadata exceeds the 2 MiB inspection limit.")
        self.stream.seek(offset)
        data = self.stream.read(length)
        if len(data) != length:
            raise ValueError("Image changed or was truncated during inspection.")
        return data


def _text(data):
    # Keep untrusted tags single-line and bounded in both GUI and protocol responses.
    return ' '.join(data.split(b'\0', 1)[0].decode('utf-8', 'replace').split())[:256]


def _tiff(reader, base, length, result, *, pages=False, mpf=False):
    def read(offset, size):
        if offset < 0 or offset + size > length:
            raise ValueError("Invalid TIFF metadata offset.")
        return reader.read(base + offset, size)

    signature = read(0, 8)
    if signature[:2] not in (b'II', b'MM'):
        raise ValueError("Invalid TIFF byte order.")
    order = '<' if signature[:2] == b'II' else '>'
    magic = struct.unpack(order + 'H', signature[2:4])[0]
    big = magic == 43
    if big:
        if signature[4:] != struct.pack(order + 'HH', 8, 0):
            raise ValueError("Unsupported BigTIFF offset size.")
        offset = struct.unpack(order + 'Q', read(8, 8))[0]
    elif magic == 42:
        offset = struct.unpack(order + 'I', signature[4:])[0]
    else:
        raise ValueError("Invalid TIFF signature.")
    pointer_size, entry_size = (8, 20) if big else (4, 12)
    pointer_fmt, count_fmt = ('Q', 'Q') if big else ('I', 'H')
    count_size = 8 if big else 2
    formats = {1: ('B', 1), 2: ('s', 1), 3: ('H', 2), 4: ('I', 4), 5: ('II', 8),
               7: ('B', 1), 9: ('i', 4), 10: ('ii', 8), 16: ('Q', 8), 18: ('Q', 8)}
    wanted = {256, 257, 258, 262, 271, 272, 274, 306, 34665, 34675, 33434, 33437,
              34855, 36867, 37386, 37500, 40961, 42036, 45057}
    seen, queue, page_count, records = set(), [(offset, True)], 0, 0
    tags = {}
    maker_note = None
    while queue:
        offset, is_page = queue.pop()
        if not offset:
            continue
        if offset in seen:
            raise ValueError("Cyclic TIFF metadata directories.")
        seen.add(offset)
        if len(seen) > MAX_RECORDS:
            raise ValueError("Too many TIFF metadata directories.")
        count = struct.unpack(order + count_fmt, read(offset, count_size))[0]
        records += count
        if records > MAX_RECORDS:
            raise ValueError("Too many TIFF metadata entries.")
        entries = read(offset + count_size, count * entry_size + pointer_size)
        if is_page:
            page_count += 1
        for index in range(count):
            entry = entries[index * entry_size:(index + 1) * entry_size]
            tag, kind = struct.unpack(order + 'HH', entry[:4])
            if tag not in wanted or kind not in formats or (is_page and page_count > 1):
                continue
            n = struct.unpack(order + ('Q' if big else 'I'), entry[4:4 + pointer_size])[0]
            fmt, unit = formats[kind]
            total = n * unit
            if not n:
                continue
            if tag == 37500 and not big and kind == 7 and total >= 14:
                maker_note = (struct.unpack(order + 'I', entry[-4:])[0], total)
                continue
            if tag == 34675:
                # Presence is useful; parsing an arbitrary embedded profile is not needed here.
                if total > pointer_size:
                    location = struct.unpack(order + pointer_fmt, entry[-pointer_size:])[0]
                    if location + total > length:
                        raise ValueError("Invalid TIFF profile offset.")
                tags[tag] = 'Embedded ICC profile'
                continue
            if total > 65536:
                raise ValueError("TIFF metadata value exceeds the inspection limit.")
            data = entry[-pointer_size:][:total] if total <= pointer_size else read(
                struct.unpack(order + pointer_fmt, entry[-pointer_size:])[0], total)
            if kind == 2:
                value = _text(data)
            elif kind in (5, 10):
                numerator, denominator = struct.unpack(order + fmt, data[:unit])
                value = numerator / denominator if denominator else None
            else:
                values = struct.unpack(order + fmt * n, data)
                value = values[0] if n == 1 else list(values)
            if value is not None:
                tags.setdefault(tag, value)
            if tag == 34665 and isinstance(value, int):
                queue.append((value, False))
        following = struct.unpack(order + pointer_fmt, entries[-pointer_size:])[0]
        if is_page and pages and following:
            queue.append((following, True))
    if pages:
        result['page_count'] = page_count
        for tag, key in ((256, 'width'), (257, 'height'), (258, 'bit_depth')):
            if tag in tags:
                value = tags[tag]
                if key == 'bit_depth' and isinstance(value, list) and len(set(value)) == 1:
                    value = value[0]
                result[key] = value
    if mpf:
        if type(tags.get(45057)) is int and tags[45057] > 0:
            result['image_count'] = tags[45057]
        return
    for tag, key in ((271, 'camera_make'), (272, 'camera_model')):
        if isinstance(tags.get(tag), str):
            result[key] = tags[tag][:256]
    if tags.get(271) or tags.get(272):
        result['camera'] = ' '.join(str(tags[key]) for key in (271, 272) if tags.get(key))[:256]
    for tag, key in ((42036, 'lens'), (36867, 'captured_at'), (274, 'orientation'),
                     (34855, 'iso'), (34675, 'icc_profile')):
        if tag in tags:
            result[key] = tags[tag]
    if not result.get('lens') and maker_note and result.get('camera_make', '').casefold() == 'panasonic' and result.get('camera_model') != 'DC-FT7':
        lens = _panasonic_lens(read, *maker_note, order)
        if lens:
            result['lens'] = lens
            result['lens_metadata_source'] = 'Panasonic MakerNote LensType'
    if 'captured_at' not in result and tags.get(306):
        result['captured_at'] = tags[306]
    for tag, key, suffix in ((33434, 'exposure_time', ' s'), (33437, 'aperture', ''),
                             (37386, 'focal_length', ' mm')):
        value = tags.get(tag)
        if isinstance(value, (int, float)) and value > 0:
            result[key] = f'{value:g}{suffix}'
            if tag == 37386:
                result['focal_length_mm'] = value
    if type(tags.get(40961)) is int:
        result['color_space'] = {1: 'sRGB', 65535: 'Uncalibrated'}.get(tags[40961], f'EXIF {tags[40961]}')
    elif pages and isinstance(tags.get(262), int):
        result['color_space'] = {0: 'Grayscale (white is zero)', 1: 'Grayscale', 2: 'RGB',
                                 3: 'Palette', 5: 'CMYK', 6: 'YCbCr', 8: 'CIELab'}.get(tags[262], 'Unspecified')



def _panasonic_lens(read, offset, length, order):
    """Panasonic's TIFF-relative LensType string; no lens inference from focal length."""
    header = read(offset,14)
    if header[:12] != b'Panasonic\0\0\0': return None
    count = struct.unpack(order+'H',header[12:])[0]
    if count > MAX_RECORDS or 14+12*count > length:
        raise ValueError('Invalid Panasonic MakerNote directory.')
    entries = read(offset+14,12*count)
    for i in range(count):
        entry = entries[i*12:(i+1)*12]
        tag,kind,n = struct.unpack(order+'HHI',entry[:8])
        if tag != 0x51 or kind != 2: continue
        if not 1 <= n <= 512: raise ValueError('Invalid Panasonic lens model length.')
        if n <= 4: data = entry[8:8+n]
        else:
            pointer = struct.unpack(order+'I',entry[8:])[0]
            if pointer < offset or pointer+n > offset+length:
                raise ValueError('Invalid Panasonic lens model offset.')
            data = read(pointer,n)
        return _text(data) or None
    return None

def _jpeg(reader, result):
    offset = 2
    for _ in range(MAX_RECORDS):
        marker = reader.read(offset, 2)
        offset += 2
        if marker[0] != 255:
            raise ValueError("Invalid JPEG marker.")
        while marker[1] == 255:
            marker = b'\xff' + reader.read(offset, 1)
            offset += 1
        kind = marker[1]
        if kind in (0xDA, 0xD9):
            return
        if kind in range(0xD0, 0xD9) or kind == 1:
            continue
        length = int.from_bytes(reader.read(offset, 2), 'big') - 2
        offset += 2
        if length < 0 or offset + length > reader.size:
            raise ValueError("Invalid JPEG segment length.")
        if kind in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            data = reader.read(offset, min(length, 6))
            if len(data) != 6:
                raise ValueError("Invalid JPEG dimensions.")
            result.update(bit_depth=data[0], height=int.from_bytes(data[1:3], 'big'),
                          width=int.from_bytes(data[3:5], 'big'))
        elif kind in (0xE1, 0xE2):
            prefix = reader.read(offset, min(length, 14))
            if prefix.startswith(b'Exif\0\0'):
                _tiff(reader, offset + 6, length - 6, result)
            elif prefix.startswith(b'MPF\0'):
                _tiff(reader, offset + 4, length - 4, result, mpf=True)
                if result.get('image_count', 0) > 1:
                    result['format'] = 'MPO'
            elif prefix.startswith(b'ICC_PROFILE\0'):
                result['icc_profile'] = 'Embedded ICC profile'
        offset += length
    raise ValueError("Too many JPEG metadata segments.")


def _png(reader, result):
    offset, index, records = 8, 0, 0
    # Encoders split pixel data into many small IDAT chunks (8 KiB each in libpng), so only
    # metadata chunks count toward the limit; every chunk advances, so the walk still ends.
    while records < MAX_RECORDS:
        size, kind = struct.unpack('>I4s', reader.read(offset, 8))
        offset += 8
        if offset + size + 4 > reader.size:
            raise ValueError("Truncated PNG chunk.")
        if index == 0 and (kind != b'IHDR' or size != 13):
            raise ValueError("Invalid PNG header.")
        if kind == b'IHDR':
            data = reader.read(offset, size)
            if size != 13 or zlib.crc32(kind + data) != int.from_bytes(reader.read(offset + size, 4), 'big'):
                raise ValueError("Invalid PNG header checksum.")
            width, height, depth, color, compression, filtering, interlace = struct.unpack('>IIBBBBB', data)
            allowed = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
            if depth not in allowed.get(color, ()) or compression or filtering or interlace not in (0, 1):
                raise ValueError("Invalid PNG sample format.")
            result.update(width=width, height=height, bit_depth=depth, transparency=color in (4, 6))
        elif kind == b'tRNS':
            result['transparency'] = True
        elif kind == b'sRGB':
            result['color_space'] = 'sRGB'
        elif kind == b'iCCP':
            name = _text(reader.read(offset, min(size, 80)))
            result['icc_profile'] = name or 'Embedded ICC profile'
        elif kind == b'eXIf':
            _tiff(reader, offset, size, result)
        elif kind == b'IEND':
            return
        offset += size + 4
        index += 1
        records += kind != b'IDAT'
    raise ValueError("Too many PNG metadata chunks.")


def _webp(reader, result):
    end = int.from_bytes(reader.read(4, 4), 'little') + 8
    if end > reader.size or end < 12:
        raise ValueError("Invalid WebP container length.")
    offset, frames, animated = 12, 0, False
    for _ in range(MAX_RECORDS):
        if offset == end:
            if animated:
                result['animation_frames'] = frames
            return
        if offset + 8 > end:
            raise ValueError("Truncated WebP chunk header.")
        kind, size = struct.unpack('<4sI', reader.read(offset, 8))
        offset += 8
        if offset + size + size % 2 > end:
            raise ValueError("Truncated WebP chunk.")
        if kind == b'VP8X':
            if size != 10:
                raise ValueError("Invalid WebP extended header.")
            data = reader.read(offset, 10)
            result.update(width=int.from_bytes(data[4:7], 'little') + 1,
                          height=int.from_bytes(data[7:10], 'little') + 1, bit_depth=8)
            animated = bool(data[0] & 2)
        elif kind == b'VP8 ' and 'width' not in result:
            data = reader.read(offset, min(size, 10))
            if len(data) < 10 or data[3:6] != b'\x9d\x01\x2a':
                raise ValueError("Invalid WebP image header.")
            result.update(width=int.from_bytes(data[6:8], 'little') & 0x3FFF,
                          height=int.from_bytes(data[8:10], 'little') & 0x3FFF, bit_depth=8)
        elif kind == b'VP8L' and 'width' not in result:
            data = reader.read(offset, min(size, 5))
            if len(data) < 5 or data[0] != 0x2F:
                raise ValueError("Invalid lossless WebP header.")
            bits = int.from_bytes(data[1:5], 'little')
            result.update(width=(bits & 0x3FFF) + 1, height=((bits >> 14) & 0x3FFF) + 1, bit_depth=8)
        elif kind == b'ANMF':
            frames += 1
        elif kind == b'ICCP':
            result['icc_profile'] = 'Embedded ICC profile'
        elif kind == b'EXIF':
            prefix = reader.read(offset, min(size, 6))
            skip = 6 if prefix == b'Exif\0\0' else 0
            _tiff(reader, offset + skip, size - skip, result)
        offset += size + size % 2
    raise ValueError("Too many WebP metadata chunks.")


def inspect_file(path, *, cancelled=None, check_path=None):
    """Read declared metadata only. Unsupported/malformed headers fail without pixel decoding."""
    path = Path(path)
    if cancelled and cancelled():
        raise CancelledError()
    if check_path:
        check_path(path)
    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("Image metadata requires a regular file.")
    # Inspecting thousands of headers should not read ahead into their full-size photographs.
    with path.open('rb', buffering=4096) as stream:
        if hasattr(os, 'posix_fadvise') and hasattr(os, 'POSIX_FADV_RANDOM'):
            try:
                os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_RANDOM)
            except OSError:
                pass  # Some filesystems reject read-ahead hints.
        opened = os.fstat(stream.fileno())
        stamp = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if stamp(opened) != stamp(before):
            raise ValueError("Image changed during inspection.")
        reader = _Reader(stream, opened.st_size, cancelled)
        signature = reader.read(0, min(12, opened.st_size))
        result = {'size_bytes': opened.st_size}
        if signature.startswith(b'\xff\xd8'):
            result['format'] = 'JPEG'
            _jpeg(reader, result)
        elif signature.startswith(b'\x89PNG\r\n\x1a\n'):
            result['format'] = 'PNG'
            _png(reader, result)
        elif signature[:4] in (b'II*\0', b'MM\0*', b'II+\0', b'MM\0+'):
            result['format'] = 'TIFF'
            _tiff(reader, 0, opened.st_size, result, pages=True)
        elif signature[:4] == b'RIFF' and signature[8:12] == b'WEBP':
            result['format'] = 'WebP'
            _webp(reader, result)
        else:
            raise ValueError("Unsupported or unrecognized image header.")
        if any(type(result.get(key)) is not int or result[key] <= 0 for key in ('width', 'height')):
            raise ValueError("Image header does not contain valid dimensions.")
        if check_path:
            check_path(path)
        if stamp(os.fstat(stream.fileno())) != stamp(before) or stamp(path.stat()) != stamp(before):
            raise ValueError("Image changed during inspection.")
        return result


def inspect_frame(project, sequences, clip_id, source_index=0, *, cancelled=None, check_path=None):
    """Inspect one available source frame without changing viewing or export selection."""
    from .project import SequenceRef
    clip = next((clip for clip in project.clips if clip.id == clip_id), None)
    if clip is None:
        raise ValueError("Unknown clip ID in this project.")
    sequence = next((sequence for sequence in sequences if SequenceRef.of(sequence) == clip.reference), None)
    if sequence is None:
        raise ValueError("Clip is offline; locate its source photos before inspecting a frame.")
    if type(source_index) is not int or not 0 <= source_index < sequence.frame_count:
        raise ValueError("Source frame index must be an integer within the sequence.")
    path = sequence.frames[source_index]
    from dataclasses import asdict
    from .lens import lens_choices, lens_unavailable_reason
    metadata = inspect_file(path, cancelled=cancelled, check_path=check_path)
    size = (metadata.get('width'), metadata.get('height'))
    choices = lens_choices(metadata, size) if all(type(v) is int and 2 <= v <= 32768 for v in size) else ()
    reason = lens_unavailable_reason(metadata, size) if all(type(v) is int and 2 <= v <= 32768 for v in size) else 'Source dimensions are unavailable.'
    return {**metadata, 'lens_profiles': [asdict(profile) for profile in choices],
            'lens_profile_unavailable_reason': reason,
            'clip_id': clip_id, 'source_index': source_index, 'source_path': str(path)}
