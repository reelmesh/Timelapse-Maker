from pathlib import Path
from types import SimpleNamespace

import pytest

from timelapse_maker import sequence_facts
from timelapse_maker.engine import find_sequences

Image = pytest.importorskip('PIL.Image')


def _seq(*paths):
    return SimpleNamespace(frames=tuple(Path(p) for p in paths))


@pytest.mark.parametrize('ext', ['jpg', 'png', 'tif'])
def test_resolution_reads_header(tmp_path, ext):
    path = tmp_path / f'P0001.{ext}'
    Image.new('RGB', (64, 36)).save(path)
    assert sequence_facts.resolution(_seq(path)) == (64, 36)


def test_resolution_tracks_mtime_and_failures(tmp_path):
    path = tmp_path / 'P0001.png'
    Image.new('RGB', (8, 4)).save(path)
    assert sequence_facts.resolution(_seq(path)) == (8, 4)
    Image.new('RGB', (10, 6)).save(path)
    import os
    os.utime(path, ns=(1, 10**18))  # force a distinct mtime even on coarse clocks
    assert sequence_facts.resolution(_seq(path)) == (10, 6)
    (tmp_path / 'bad.jpg').write_bytes(b'not an image')
    assert sequence_facts.resolution(_seq(tmp_path / 'bad.jpg')) is None
    assert sequence_facts.resolution(_seq(tmp_path / 'gone.jpg')) is None
    assert sequence_facts.resolution(_seq()) is None


def test_missing_frames_and_status():
    full = _seq(*(f'P{n:07d}.JPG' for n in range(1250061, 1250071)))
    assert sequence_facts.missing_frames(full) == 0
    assert sequence_facts.status_text(full) == ('Complete', False)
    gaps = _seq(*(f'P{n:07d}.JPG' for n in range(1250061, 1250071) if n not in (1250063, 1250068)))
    assert sequence_facts.missing_frames(gaps) == 2
    assert sequence_facts.status_text(gaps) == ('2 missing frames', True)
    assert sequence_facts.status_text(_seq('a1.jpg', 'a3.jpg')) == ('1 missing frame', True)
    assert sequence_facts.missing_frames(_seq('noisy.jpg', 'a2.jpg')) == 0
    assert sequence_facts.missing_frames(_seq('a1.jpg', 'b3.jpg')) == 0
    assert sequence_facts.missing_frames(_seq()) == 0


def test_real_detected_sequence(tmp_path):
    for n in (1, 2, 3):
        Image.new('RGB', (12, 9)).save(tmp_path / f'IMG_{n:04d}.jpg')
    [sequence] = find_sequences(tmp_path)
    assert sequence_facts.resolution(sequence) == (12, 9)
    assert sequence_facts.status_text(sequence) == ('Complete', False)


def _jpeg(path, captured=None, model=None, size=(16, 9)):
    exif = Image.Exif()
    if captured:
        exif[306] = captured
    if model:
        exif[272] = model
    Image.new('RGB', size).save(path, exif=exif)
    return path


def test_card_details_lines(tmp_path):
    sequence_facts._card_facts.cache_clear()
    frames = [_jpeg(tmp_path / 'P0001.jpg', '2026:03:12 14:02:00', 'DMC-G7'),
              _jpeg(tmp_path / 'P0002.jpg'),
              _jpeg(tmp_path / 'P0003.jpg', '2026:03:12 14:02:10', 'DMC-G7')]
    total = sum(p.stat().st_size for p in frames)
    line1, line2 = sequence_facts.card_details(_seq(*frames), fps=24)
    assert line1 == '3 frames · JPEG · 16×9'
    assert line2 == f'125 ms at 24 fps · every 5 s · 12 Mar 14:02:00–14:02:10 · {sequence_facts.format_size(total)} · DMC-G7'
    # fps None omits the duration.
    assert 'fps' not in sequence_facts.card_details(_seq(*frames))[1]


def test_card_details_mixed_formats_and_missing_exif(tmp_path):
    a = _jpeg(tmp_path / 'A0001.jpg')
    b = tmp_path / 'A0002.png'
    Image.new('RGB', (16, 9)).save(b)
    raw = tmp_path / 'A0003.CR3'
    raw.write_bytes(b'not parsed')
    line1, line2 = sequence_facts.card_details(_seq(a, b, raw), fps=None)
    assert line1 == '3 frames · JPEG + PNG + CR3 · 16×9'
    assert line2 == sequence_facts.format_size(sum(p.stat().st_size for p in (a, b, raw)))
    assert 'None' not in line2 and '?' not in line2 and 'every' not in line2


def test_card_details_unreadable_does_not_raise(tmp_path):
    bad = tmp_path / 'B0001.jpg'
    bad.write_bytes(b'not an image')
    assert sequence_facts.card_details(_seq(bad, tmp_path / 'gone.jpg'), fps=24) == (
        '2 frames · JPEG', '83 ms at 24 fps · 12 B')
    assert sequence_facts.card_details(_seq(), fps=24) == ('0 frames', '')
    assert sequence_facts.card_details(object()) == ('', '')


def test_card_details_cached(tmp_path, monkeypatch):
    sequence_facts._card_facts.cache_clear()
    frames = [_jpeg(tmp_path / f'C{n:04d}.jpg') for n in range(1, 4)]
    first = sequence_facts.card_details(_seq(*frames), fps=30)
    monkeypatch.setattr(sequence_facts, 'inspect_file', lambda _p: pytest.fail('cache miss'))
    assert sequence_facts.card_details(_seq(*frames), fps=30) == first
    assert sequence_facts._card_facts.cache_info().hits == 1


def test_formatters():
    from datetime import datetime
    assert sequence_facts.format_count(1234) == '1,234'
    assert sequence_facts.format_size(6_100_000_000) == '6.1 GB'
    assert sequence_facts.format_size(12_340_000) == '12.3 MB'
    assert sequence_facts.format_duration(30) == '30 s'
    assert sequence_facts.format_duration(125) == '2 min 05 s'
    assert sequence_facts.format_duration(3720) == '1 h 02 min'
    assert sequence_facts.format_interval(.25) == 'every 250 ms'
    assert sequence_facts.format_size(1700) == '1.7 kB'
    assert sequence_facts.format_interval(5) == 'every 5 s'
    assert sequence_facts.format_interval(1.5) == 'every 1.5 s'
    assert sequence_facts.format_span(datetime(2026, 3, 12, 14, 2), datetime(2026, 3, 12, 15, 2)) == '12 Mar 14:02–15:02'
    assert sequence_facts.format_span(datetime(2026, 3, 12, 14, 2), datetime(2026, 3, 13, 9, 10)) == '12 Mar 14:02 – 13 Mar 09:10'


def test_cached_card_details_do_no_file_io(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace
    from timelapse_maker import sequence_facts
    frames = (tmp_path / 'never-read-1.jpg', tmp_path / 'never-read-2.jpg')
    monkeypatch.setattr(Path, 'stat', lambda *_a, **_k: (_ for _ in ()).throw(AssertionError('I/O')))
    assert sequence_facts.card_details(SimpleNamespace(frames=frames), 24, cached=True) == ('2 frames', '')
