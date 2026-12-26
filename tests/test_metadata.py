"""Header inspection is bounded, format-aware, read-only and independent of GTK."""
from concurrent.futures import CancelledError
import struct
import zlib

import pytest

from timelapse_maker.metadata import inspect_file, inspect_frame


def chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))


def png(*extra, color=2, depth=16):
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 640, 480, depth, color, 0, 0, 0)) + b''.join(extra) + chunk(b'IEND', b'')


def test_header_reads_work_when_the_filesystem_rejects_readahead_hints(tmp_path, monkeypatch):
    import os
    def unsupported(fd, offset, length, advice):
        assert (offset, length, advice) == (0, 0, os.POSIX_FADV_RANDOM)
        raise OSError('Advice not supported')
    monkeypatch.setattr(os, 'POSIX_FADV_RANDOM', 1, raising=False)
    monkeypatch.setattr(os, 'posix_fadvise', unsupported, raising=False)
    assert inspect_file(write(tmp_path, png()))['width'] == 640


def tiff(tags, *, next_page=False, big=False, order='<'):
    marker = b'II' if order == '<' else b'MM'
    start, pointer, record = (16, 8, 20) if big else (8, 4, 12)
    countfmt, intfmt = ('Q', 'Q') if big else ('H', 'I')
    payload_offset = start + struct.calcsize(countfmt) + len(tags) * record + pointer
    entries, payload = [], bytearray()
    for tag, kind, value in tags:
        if kind == 2:
            data = value.encode() + b'\0'; count = len(data)
        elif kind == 5:
            data = struct.pack(order + 'II', *value); count = 1
        else:
            values = value if isinstance(value, list) else [value]
            data = struct.pack(order + ({3: 'H', 4: 'I', 7: 'B'}[kind] * len(values)), *values); count = len(values)
        if len(data) <= pointer:
            field = data.ljust(pointer, b'\0')
        else:
            field = struct.pack(order + intfmt, payload_offset + len(payload)); payload.extend(data)
        entries.append(struct.pack(order + 'HH' + intfmt, tag, kind, count) + field)
    following = payload_offset + len(payload) if next_page else 0
    header = marker + (struct.pack(order + 'HHHQ', 43, 8, 0, start) if big else struct.pack(order + 'HI', 42, start))
    directory = struct.pack(order + countfmt, len(tags)) + b''.join(entries) + struct.pack(order + intfmt, following)
    return header + directory + payload + (struct.pack(order + countfmt + intfmt, 0, 0) if next_page else b'')


def segment(kind, data):
    return bytes([255, kind]) + struct.pack('>H', len(data) + 2) + data


def jpeg(*extra):
    return b'\xff\xd8' + b''.join(extra) + segment(0xC2, b'\x0c' + struct.pack('>HH', 480, 640) + b'\x03') + b'\xff\xda'


def webp(*chunks):
    data = b'WEBP' + b''.join(kind + struct.pack('<I', len(body)) + body + b'\0' * (len(body) % 2) for kind, body in chunks)
    return b'RIFF' + struct.pack('<I', len(data)) + data


def write(tmp_path, data):
    path = tmp_path / 'misleading.extension'; path.write_bytes(data)
    return path


def test_png_type_transparency_profile_and_absent_capture_fields(tmp_path):
    data = png(chunk(b'tRNS', b'\0' * 6), chunk(b'sRGB', b'\0'), chunk(b'iCCP', b'My profile\0\0compressed'))
    result = inspect_file(write(tmp_path, data))
    assert result == {'format': 'PNG', 'size_bytes': len(data), 'width': 640, 'height': 480,
                      'bit_depth': 16, 'transparency': True, 'color_space': 'sRGB', 'icc_profile': 'My profile'}
    assert inspect_file(write(tmp_path, png(color=6, depth=8)))['transparency'] is True
    assert inspect_file(write(tmp_path, png()))['transparency'] is False


@pytest.mark.parametrize('big,order', [(False, '<'), (False, '>'), (True, '<'), (True, '>')])
def test_tiff_pages_and_capture_metadata(tmp_path, big, order):
    tags = [(256, 4, 6000), (257, 4, 4000), (258, 3, [16, 16, 16]), (262, 3, 2),
            (271, 2, 'Camera maker'), (272, 2, 'Model'), (274, 3, 6), (42036, 2, 'Lens'),
            (36867, 2, '2026:11:28 12:00:00'), (33434, 5, (1, 125)), (33437, 5, (28, 10)),
            (34855, 3, 200), (37386, 5, (50, 1)), (40961, 3, 1), (34675, 7, [1, 2, 3])]
    result = inspect_file(write(tmp_path, tiff(tags, next_page=True, big=big, order=order)))
    assert result['format'] == 'TIFF' and result['page_count'] == 2
    assert (result['width'], result['height'], result['bit_depth']) == (6000, 4000, 16)
    assert result['camera'] == 'Camera maker Model' and result['lens'] == 'Lens'
    assert result['camera_make'] == 'Camera maker' and result['camera_model'] == 'Model'
    assert result['focal_length_mm'] == 50
    assert result['orientation'] == 6 and result['color_space'] == 'sRGB'
    assert result['captured_at'] == '2026:11:28 12:00:00'
    assert result['exposure_time'] == '0.008 s' and result['aperture'] == '2.8'
    assert result['focal_length'] == '50 mm' and result['iso'] == 200
    assert result['icc_profile'] == 'Embedded ICC profile'


def test_jpeg_mpo_exif_detected_from_contents(tmp_path):
    exif = tiff([(271, 2, 'Maker'), (274, 3, 8), (40961, 3, 1)])
    data = jpeg(segment(0xE1, b'Exif\0\0' + exif), segment(0xE2, b'MPF\0' + tiff([(45057, 4, 2)])),
                segment(0xE2, b'ICC_PROFILE\0\x01\x01profile'))
    result = inspect_file(write(tmp_path, data))
    assert result['format'] == 'MPO' and result['image_count'] == 2
    assert result['camera'] == 'Maker' and result['orientation'] == 8
    assert result['width'] == 640 and result['height'] == 480 and result['bit_depth'] == 12
    assert result['icc_profile'] == 'Embedded ICC profile'


def test_webp_animation_and_lossless_dimensions(tmp_path):
    extended = b'\x02\0\0\0' + (639).to_bytes(3, 'little') + (479).to_bytes(3, 'little')
    data = webp((b'VP8X', extended), (b'ANMF', b'first'), (b'ANMF', b'second'),
                (b'EXIF', tiff([(274, 3, 3)])), (b'ICCP', b'profile'))
    result = inspect_file(write(tmp_path, data))
    assert result['format'] == 'WebP' and result['animation_frames'] == 2 and result['orientation'] == 3
    assert (result['width'], result['height'], result['bit_depth']) == (640, 480, 8)
    lossless = b'\x2f' + (639 | (479 << 14)).to_bytes(4, 'little')
    result = inspect_file(write(tmp_path, webp((b'VP8L', lossless))))
    assert result['width'] == 640 and result['height'] == 480 and 'animation_frames' not in result


def test_png_embedded_exif_and_tiff_exif_directory(tmp_path):
    tags = [(274, 3, 2), (36867, 2, 'Today')]
    result = inspect_file(write(tmp_path, png(chunk(b'eXIf', tiff(tags)))))
    assert result['orientation'] == 2 and result['captured_at'] == 'Today'
    base = tiff([(256, 4, 640), (257, 4, 480), (34665, 4, 50)])
    assert len(base) == 50
    # The EXIF directory uses offsets relative to the containing TIFF header.
    base += struct.pack('<H', 1) + struct.pack('<HHII', 34855, 3, 1, 400) + struct.pack('<I', 0)
    assert inspect_file(write(tmp_path, base))['iso'] == 400


@pytest.mark.parametrize('data', [b'', b'not a photo', b'\xff\xd8\xff\xe1\xff\xff',
    b'II*\0\xff\xff\xff\xff', png()[:30], webp((b'VP8X', b'bad'))])
def test_malformed_headers_fail_predictably(tmp_path, data):
    with pytest.raises(ValueError):
        inspect_file(write(tmp_path, data))


def test_cyclic_tiff_and_read_budget(tmp_path, monkeypatch):
    import timelapse_maker.metadata as metadata
    data = bytearray(tiff([(256, 4, 640), (257, 4, 480)])); data[-4:] = struct.pack('<I', 8)
    with pytest.raises(ValueError, match='Cyclic'):
        inspect_file(write(tmp_path, data))
    monkeypatch.setattr(metadata, 'MAX_METADATA_BYTES', 16)
    with pytest.raises(ValueError, match='limit'):
        inspect_file(write(tmp_path, png()))


def test_scope_cancellation_and_changed_file(tmp_path):
    path = write(tmp_path, png())
    with pytest.raises(CancelledError):
        inspect_file(path, cancelled=lambda: True)
    def denied(path):
        raise PermissionError('outside root')
    with pytest.raises(PermissionError):
        inspect_file(path, check_path=denied)
    calls = []
    def scope(path):
        calls.append(path)
        if len(calls) == 2:
            path.write_bytes(png(color=6))
    with pytest.raises(ValueError, match='changed'):
        inspect_file(path, check_path=scope)
    assert calls == [path, path]


def test_frame_inspection_uses_clip_identity_and_preserves_project(tmp_path):
    from timelapse_maker.engine import find_sequences
    from timelapse_maker.project import Project, SequenceRef
    path = tmp_path / 'A001.png'; path.write_bytes(png())
    sequence, = find_sequences(tmp_path)
    project = Project(input_folder=str(tmp_path)).with_clips([SequenceRef.of(sequence)])
    clip_id = project.clips[0].id
    result = inspect_frame(project, [sequence], clip_id)
    assert result['source_path'] == str(path) and result['source_index'] == 0 and result['clip_id'] == clip_id
    assert not project.selected_sequences and project.active_sequence is None
    for index in (-1, 1, True, 0.5):
        with pytest.raises(ValueError, match='index'):
            inspect_frame(project, [sequence], clip_id, index)
    with pytest.raises(ValueError, match='offline'):
        inspect_frame(project, [], clip_id)
    with pytest.raises(ValueError, match='Unknown'):
        inspect_frame(project, [sequence], 'unknown')


def test_png_with_thousands_of_pixel_chunks_is_inspected(tmp_path):
    """Audit 2026-12-02 #2: large PNGs store pixels in many 8 KiB IDAT chunks."""
    import struct, zlib
    from timelapse_maker.metadata import inspect_file

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)

    width = height = 64
    pixels = zlib.compress(b''.join(b'\0' + b'\x80' * width * 6 for _ in range(height)))
    parts = [pixels[i:i + 1] for i in range(len(pixels))] + [b''] * 5000
    path = tmp_path / 'many.png'
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 16, 2, 0, 0, 0))
                     + b''.join(chunk(b'IDAT', part) for part in parts) + chunk(b'IEND', b''))
    info = inspect_file(path)
    assert (info['width'], info['height'], info['bit_depth']) == (64, 64, 16)
