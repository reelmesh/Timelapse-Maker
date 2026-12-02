"""Opt-in real-photo header acceptance; primary runs this in the guarded queue."""
from collections import Counter
from concurrent.futures import CancelledError
import hashlib
import json
import os
from pathlib import Path
import time

import pytest

from timelapse_maker.engine import find_sequences
from timelapse_maker import metadata
from timelapse_maker.project import Project, SequenceRef


pytestmark = pytest.mark.skipif(not os.environ.get('PTM_REAL_PHOTOS'), reason='requires the read-only real-photo catalog')
EXPECTED_SEQUENCES = 19
EXPECTED_PHOTOS = 11023


def catalog():
    root = Path(os.environ['PTM_REAL_PHOTOS']).resolve(strict=True)
    sequences = find_sequences(root)
    photos = sorted({path for sequence in sequences for path in sequence.frames})
    assert len(sequences) == EXPECTED_SEQUENCES, len(sequences)
    assert len(photos) == EXPECTED_PHOTOS, len(photos)
    assert sum(sequence.frame_count for sequence in sequences) == len(photos)
    return root, sequences, photos


def inventory(root, photos):
    result = {}
    for path in photos:
        info = path.stat()
        result[str(path.relative_to(root))] = (info.st_dev, info.st_ino, info.st_size,
                                               info.st_mtime_ns, info.st_ctime_ns)
    return result


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def test_every_real_photo_has_bounded_read_only_metadata(tmp_path, monkeypatch):
    root, sequences, photos = catalog()
    before = inventory(root, photos)
    project = Project(input_folder=str(root)).with_clips(SequenceRef.of(sequence) for sequence in sequences)
    original = project
    samples = {sequence.frames[index]: (clip.id, index) for clip, sequence in zip(project.clips, sequences)
               for index in {0, sequence.frame_count // 2, sequence.frame_count - 1}}
    formats, dimensions, depths, optional = Counter(), Counter(), Counter(), Counter()
    errors, latencies, representatives = [], [], []
    inspected = failures = bytes_read = maximum_read = 0
    current_read = 0
    read = metadata._Reader.read

    def measured_read(reader, offset, length):
        nonlocal current_read
        data = read(reader, offset, length)
        current_read += len(data)
        return data

    monkeypatch.setattr(metadata._Reader, 'read', measured_read)
    started = time.monotonic()
    deadline = started + 210
    for path in photos:
        current_read = 0
        tick = time.monotonic()
        try:
            result = metadata.inspect_file(path, cancelled=lambda: time.monotonic() >= deadline)
            formats[result['format']] += 1
            dimensions[f"{result['width']}x{result['height']}"] += 1
            depths[json.dumps(result.get('bit_depth'))] += 1
            optional.update(set(result) - {'format', 'width', 'height', 'size_bytes'})
            assert result['size_bytes'] == before[str(path.relative_to(root))][2]
            assert current_read <= metadata.MAX_METADATA_BYTES
            bytes_read += current_read
            maximum_read = max(maximum_read, current_read)
            if path in samples:
                clip_id, index = samples[path]
                inspected_frame = metadata.inspect_frame(project, sequences, clip_id, index)
                assert {key: value for key, value in inspected_frame.items() if key not in {'lens_profiles', 'lens_profile_unavailable_reason'}} == {**result, 'clip_id': clip_id, 'source_index': index,
                                            'source_path': str(path)}
                representatives.append({'file': str(path.relative_to(root)), 'metadata': result})
            inspected += 1
        except (OSError, ValueError, CancelledError) as error:
            failures += 1
            if len(errors) < 20:
                errors.append({'file': str(path.relative_to(root)), 'error': type(error).__name__,
                               'message': str(error)[:400]})
            if isinstance(error, CancelledError):
                break
        finally:
            latencies.append(time.monotonic() - tick)
    elapsed = time.monotonic() - started
    after = inventory(root, photos)
    changed = [name for name in before if before[name] != after[name]]
    ordered = sorted(latencies)
    report = {'root': str(root), 'sequences': len(sequences), 'photos': len(photos),
              'inspected': inspected, 'failures': failures, 'error_examples': errors,
              'source_bytes': sum(info[2] for info in before.values()),
              'seconds': elapsed, 'latency_ms': {'median': ordered[len(ordered) // 2] * 1000,
                  'p99': ordered[min(len(ordered) - 1, int(len(ordered) * .99))] * 1000,
                  'maximum': max(ordered) * 1000},
              'header_bytes_read': bytes_read, 'maximum_header_bytes_per_photo': maximum_read,
              'formats': dict(formats), 'dimensions': dict(dimensions), 'bit_depths': dict(depths),
              'optional_field_counts': dict(optional), 'representatives': representatives,
              'inventory_before_sha256': digest(before), 'inventory_after_sha256': digest(after),
              'changed_files': changed[:20], 'changed_count': len(changed),
              'project_unchanged': project == original,
              'limits': ['Headers only; this does not decode every photo or qualify playback cadence.',
                         'Metadata byte totals exclude the additional representative inspect_frame reads.']}
    (tmp_path / 'real-photo-metadata.json').write_text(json.dumps(report, indent=2) + '\n')
    assert inspected == EXPECTED_PHOTOS and failures == 0, report['error_examples']
    assert set(formats) <= {'JPEG', 'MPO'} and dimensions == {'4592x2584': EXPECTED_PHOTOS}
    assert len(representatives) == 3 * EXPECTED_SEQUENCES
    assert before == after and project == original


def test_real_photo_representative_headers_match_independent_reader(tmp_path):
    Image = pytest.importorskip('PIL.Image')
    root, sequences, _photos = catalog()
    samples = []
    for sequence in sequences:
        for index in (0, sequence.frame_count // 2, sequence.frame_count - 1):
            path = sequence.frames[index]
            before = inventory(root, [path])
            result = metadata.inspect_file(path)
            with Image.open(path) as image:
                assert image.size == (result['width'], result['height'])
                assert image.format == result['format'], path.name
                exif = image.getexif()
                capture = exif.get_ifd(34665) if 34665 in exif else {}
                maker_model = ' '.join(str(exif[tag]) for tag in (271, 272) if exif.get(tag))
                if maker_model:
                    assert result['camera'] == maker_model
                if 274 in exif:
                    assert result['orientation'] == exif[274]
                for tag, key in ((36867, 'captured_at'), (34855, 'iso'), (42036, 'lens')):
                    if tag in capture:
                        assert result[key] == capture[tag], (path.name, key)
                for tag, key, suffix in ((33434, 'exposure_time', ' s'), (33437, 'aperture', ''),
                                         (37386, 'focal_length', ' mm')):
                    if capture.get(tag):
                        assert result[key] == f'{float(capture[tag]):g}{suffix}', (path.name, key)
                if result['format'] == 'MPO':
                    assert result['image_count'] == image.n_frames
                samples.append({'file': str(path.relative_to(root)), 'format': image.format,
                                'dimensions': list(image.size), 'capture_tags_available': len(capture)})
            assert before == inventory(root, [path])
    (tmp_path / 'real-photo-independent-headers.json').write_text(json.dumps(samples, indent=2) + '\n')
    assert len(samples) == 3 * EXPECTED_SEQUENCES
