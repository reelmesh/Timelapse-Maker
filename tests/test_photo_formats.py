"""Production still profiles use the existing render engine and one private batch."""
import csv
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from timelapse_maker import cli
from timelapse_maker.engine import RenderSettings, find_sequences
from timelapse_maker.native import native_command
from timelapse_maker.photo_export import PHOTO_FORMATS, render_photos, review_photos
from timelapse_maker.project import Project, SequenceRef, save_project
from timelapse_maker.runner import FFmpegRunner
from test_native import _matrix_icc, _profiled_png, native_binary, pixels, rgb16_sequence
from test_photo_export import snapshot

PROFILES = {'png': 16, 'tiff': 16, 'jpeg': 8, 'webp': 8, 'dpx': 16, 'exr': 32}


def test_photo_registry_matches_linked_worker(native_binary):
    caps = json.loads(subprocess.check_output([str(native_binary), '--capabilities'], timeout=10))
    assert caps['numbered_photos'].keys() == PHOTO_FORMATS.keys() == PROFILES.keys()
    for key, codec in PHOTO_FORMATS.items():
        assert caps['numbered_photos'][key] == dict(encoder=codec.codec, pixel_format=codec.pix_fmt,
                                                    extension=codec.extension, depth=PROFILES[key])


@pytest.mark.parametrize('format', PROFILES)
def test_flag_specific_photo_contract(snapshot, tmp_path, format):
    project, clips = snapshot
    codec = PHOTO_FORMATS[format]
    path = tmp_path / 'save'
    review = review_photos(project, clips, path, format=format)
    assert review.format == codec.id and review.summary()['pixel_format'] == codec.pix_fmt
    assert review.summary()['clips'][0]['pattern'] == f'0001/frame-%08d{codec.extension}'
    command = native_command(clips[0], project.settings, path, [], photo_format=format)
    assert command[command.index('--encoder') + 1] == codec.codec
    assert command[command.index('--pixel-format') + 1] == codec.pix_fmt
    assert command[command.index('--overwrite') + 1] == '0'
    assert ('--numbered-png' if format == 'png' else '--numbered-images') in command
    assert '--still-preview' not in command and '--decode-scale' not in command
    changed = 'tiff' if format == 'png' else 'png'
    result = render_photos(project, clips, path, FFmpegRunner(), tmp_path / 'cache', review=review, format=changed)
    assert not result.success and 'changed' in result.message and not path.exists()


@pytest.mark.parametrize('format', ['jxl', '', None, [], '../../danger'])
def test_unlisted_photo_format_refused(snapshot, tmp_path, format):
    project, clips = snapshot
    with pytest.raises(ValueError, match='format'):
        review_photos(project, clips, tmp_path / 'save', format=format)


@pytest.mark.parametrize('change', ['digest', 'missing', 'size', 'extra', 'hardlink', 'format', 'cancel'])
def test_photo_digest_and_verified_dimensions_mandatory(snapshot, tmp_path, change):
    project, clips = snapshot
    target = tmp_path / 'save'
    class MockImages(FFmpegRunner):
        def run(self, command, *args, **kwargs):
            if '--preflight' in command:
                return 0
            directory = Path(command[command.index('--output') + 1])
            directory.mkdir()
            n = int(command[command.index('--numbered-images') + 1])
            payload = b'test image'
            for i in range(n):
                (directory / f'frame-{i + 1:08}.tif').write_bytes(payload)
            journal = directory / '.ptm-verified'
            data = b'PTM1 16 8 bt709 iec61966-2-1 gbr pc\n' + hashlib.sha256(payload).digest() * n
            journal.write_bytes(data)
            if directory.name == '0002':
                if change == 'digest': (directory / 'frame-00000001.tif').write_bytes(b'changed')
                if change == 'missing': journal.unlink()
                if change == 'size': journal.write_bytes(data.replace(b'16 8', b'12 8'))
                if change == 'extra': journal.write_bytes(data + b'!')
                if change == 'hardlink': (tmp_path / 'journal-link').hardlink_to(journal)
                if change == 'format': journal.write_bytes(data.replace(b'PTM1', b'???1'))
                if change == 'cancel': self.cancel()
            return 0
    result = render_photos(project, clips, target, MockImages(), tmp_path / 'cache', format='tiff')
    assert not result.success and not target.exists() and not list(tmp_path.glob('.ptm-job-*'))
    assert result.cancelled is (change == 'cancel')


@pytest.mark.parametrize('format', ['tiff', 'dpx'])
def test_numbered_16_bit_files_match_source_samples(rgb16_sequence, tmp_path, format):
    np = pytest.importorskip('numpy')
    seq, originals = rgb16_sequence
    project = Project(selected_sequences=(SequenceRef.of(seq),))
    target = tmp_path / 'images'
    logs = []
    result = render_photos(project, [seq], target, FFmpegRunner(), tmp_path / 'cache', format=format,
                           log=logs.append, mode='retained')
    assert result.success, (result.message, logs)
    for i, original in enumerate(originals):
        image = target / '0001' / f'frame-{i + 1:08}{PHOTO_FORMATS[format].extension}'
        assert np.array_equal(pixels(image, 96, 64)[0], original)


@pytest.mark.parametrize('format', PROFILES)
def test_corrected_photos_cli_precision_colour_and_packet_hashes(native_binary, tmp_path, format, capsys):
    np = pytest.importorskip('numpy')
    source = tmp_path / 'private'
    source.mkdir()
    original = np.full((144, 256, 3), (12000, 30000, 45000), dtype='uint16')
    profile = _matrix_icc()
    for i in range(3):
        _profiled_png(source / f'I{i:03}.png', original + i * 1200, profile)
    seq, = find_sequences(source)
    project = Project(input_folder=str(source), settings=RenderSettings(hold_seconds=1/24),
                      selected_sequences=(SequenceRef.of(seq),))
    path = tmp_path / 'project.tlmaker'
    save_project(project, path)
    destination = tmp_path / 'photos'
    command = ['export-photos', str(path), '--output', str(destination), '--json', '--format', format]
    assert cli.main(command + ['--validate-only']) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['photos']['count'] == 4 and plan['photos']['format'] == format
    assert cli.main(command) == 0
    info = json.loads(capsys.readouterr().out)
    assert info['success'] and info['completed'] == [str(destination)]
    manifest = json.loads((destination / 'manifest.json').read_text())
    assert str(tmp_path) not in json.dumps(manifest)
    assert manifest['format'] == format and manifest['count'] == 4
    with (destination / 'frames.csv').open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == len(list((destination / '0001').iterdir())) == 4
    assert [int(r['source_index']) for r in rows] == [0, 1, 2, 2]
    for row in rows:
        photo = destination / row['path']
        assert photo.suffix == PHOTO_FORMATS[format].extension
        assert int(row['bytes']) == photo.stat().st_size
        assert hashlib.sha256(photo.read_bytes()).hexdigest() == row['sha256']
    sample = destination / rows[0]['path']
    if format == 'exr':
        raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-nostdin', '-threads', '1', '-i', str(sample),
                                       '-pix_fmt', 'gbrpf32le', '-f', 'rawvideo', 'pipe:1'], timeout=15)
        converted = np.frombuffer(raw, dtype='<f4').reshape((3, 144, 256))[[2, 0, 1]].transpose(1, 2, 0)
        assert np.allclose(converted, original / 65535., atol=.0005)
        assert manifest['clips'][0]['colour']['transfer'] == 'linear'
    else:
        expected = np.round((1.055 * (original / 65535.) ** (1 / 2.4) - .055) * 65535)
        actual = pixels(sample, 256, 144)[0]
        tolerance = {'jpeg': 1300, 'webp': 512}.get(format, 32)
        assert np.max(np.abs(actual - expected)) <= tolerance


def test_openexr_never_guesses_an_untagged_transfer(rgb16_sequence, tmp_path):
    seq, _ = rgb16_sequence
    project = Project(selected_sequences=(SequenceRef.of(seq),))
    logs = []
    target = tmp_path / 'export'
    result = render_photos(project, [seq], target, FFmpegRunner(), tmp_path / 'cache', format='exr', log=logs.append)
    assert not result.success and 'OpenEXR requires' in ''.join(logs)
    assert not target.exists() and not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize('format', ['tiff', 'jpeg', 'webp', 'dpx', 'exr'])
def test_worker_rejects_noncanonical_photo_options(native_binary, tmp_path, format):
    target = tmp_path / 'export'
    _profiled_png(tmp_path / 'A001.png', pytest.importorskip('numpy').zeros((32, 32, 3), dtype='uint16'), None)
    seq, = find_sequences(tmp_path)
    command = native_command(seq, RenderSettings(), target, [], photo_format=format)
    logs = []
    assert FFmpegRunner().run(command + ['--option', 'threads', '8'], on_log=logs.append) != 0
    assert 'unsupported numbered photo' in ''.join(logs) and not target.exists()
