"""Guarded alternate-format acceptance using explicitly photo-derived fixtures."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

import pytest

pytest.importorskip('mcp.server.lowlevel')
import anyio
from mcp import Client, StdioServerParameters
from mcp.types import ImageContent

from timelapse_maker.app import Gdk, GdkPixbuf, Gio, _ScanRequest
from timelapse_maker.engine import find_sequences
from timelapse_maker.metadata import inspect_file
from timelapse_maker.project import Crop, SequenceRef, load_project
from test_native import pixels
from test_orientation import write_tagged_image
from test_relink_ui import settle, window_for_test
from test_workspace import wait_io, wait_preview
from test_m3_viewer import snapshot, until

pytestmark = pytest.mark.skipif(
    not os.environ.get('PTM_TEST_RENDERER') or not os.environ.get('PTM_REAL_PHOTOS')
    or Gdk.Display.get_default() is None,
    reason='requires opt-in read-only photos and guarded native/GTK environment')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def derived_pixels():
    Image = pytest.importorskip('PIL.Image')
    np = pytest.importorskip('numpy')
    original = find_sequences(Path(os.environ['PTM_REAL_PHOTOS']))[0].frames[0]
    checksum = digest(original)
    with Image.open(original) as image:
        image.seek(0)
        rgb = image.convert('RGB').resize((96, 64), Image.Resampling.LANCZOS)
    samples = np.asarray(rgb)
    # Deliberately add low-bit detail: converted 8-bit photos are not native camera 16-bit evidence.
    y, x = np.mgrid[:64, :96]
    precision = np.minimum(samples.astype('uint32') * 257 + ((x + y) % 17)[..., None], 65535).astype('uint16')
    return original, checksum, rgb, samples, precision


def big_tiff(path, samples):
    height, width, _ = samples.shape
    payload = samples.astype('<u2').tobytes()
    tags = [(256, 4, 1, width), (257, 4, 1, height), (258, 3, 3, None),
            (259, 3, 1, 1), (262, 3, 1, 2), (273, 16, 1, 232),
            (277, 3, 1, 3), (278, 4, 1, height), (279, 16, 1, len(payload)), (284, 3, 1, 1)]
    entries = [struct.pack('<HHQ', tag, kind, count) +
               (struct.pack('<HHH', 16, 16, 16).ljust(8, b'\0') if value is None else struct.pack('<Q', value))
               for tag, kind, count, value in tags]
    header = b'II' + struct.pack('<HHHQ', 43, 8, 0, 16) + struct.pack('<Q', len(tags))
    path.write_bytes(header + b''.join(entries) + struct.pack('<Q', 0) + payload)


def adapters(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    environment = dict(os.environ)
    environment.pop('DISPLAY', None); environment.pop('WAYLAND_DISPLAY', None)
    environment['PYTHONPATH'] = os.pathsep.join(filter(None, (str(repo), environment.get('PYTHONPATH'))))

    def command(*arguments, success=True):
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', *map(str, arguments), '--json'],
                                cwd=repo, env=environment, capture_output=True, text=True, timeout=40)
        assert (result.returncode == 0) == success, (result.returncode, result.stdout, result.stderr)
        return json.loads(result.stdout)

    sdk_environment = {key: value for key, value in environment.items()
                       if key.startswith('TIMELAPSE_') or key in {
                           'PTM_TEST_RENDERER', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'PATH',
                           'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'}}
    server = StdioServerParameters(command=sys.executable,
        args=['-m', 'timelapse_maker', 'mcp', '--write-root', str(tmp_path),
              '--cache-dir', str(tmp_path / 'mcp-cache')], cwd=str(repo), env=sdk_environment)
    return command, server


async def result_for(client, job):
    with anyio.fail_after(35):
        while True:
            response = await client.call_tool('job_status', {'job_id': job['id']})
            assert not response.is_error, response.structured_content
            if response.structured_content['state'] != 'running':
                return response
            await anyio.sleep(.02)


def display_pixels(path):
    np = pytest.importorskip('numpy')
    image = GdkPixbuf.Pixbuf.new_from_file(str(path))
    width, height = image.get_width(), image.get_height()
    return np.ndarray((height, width, image.get_n_channels()), dtype='uint8',
                      buffer=image.get_pixels(), strides=(image.get_rowstride(), image.get_n_channels(), 1))[:, :, :3].copy()


def test_photo_derived_formats_gui_cli_mcp_metadata_pixels_and_persistence(tmp_path, monkeypatch):
    Image = pytest.importorskip('PIL.Image')
    np = pytest.importorskip('numpy')
    original, checksum, rgb, samples, precision = derived_pixels()
    root = tmp_path / 'formats'; root.mkdir()
    paths, expected, literal_pixels = {}, {}, {}
    for name, suffix in [('jpeg', '.jpg'), ('mpo', '.JPG'), ('png8', '.png'), ('png16', '.png'),
                         ('png-alpha', '.png'), ('tiff16', '.tif'), ('tiff-pages', '.tif'),
                         ('webp', '.webp'), ('bigtiff', '.tif')]:
        folder = root / name; folder.mkdir()
        paths[name] = folder / ('A001' + suffix)
    rgb.save(paths['jpeg'], quality=95)
    shutil.copy2(original, paths['mpo'])
    rgb.save(paths['png8'])
    write_tagged_image(paths['png16'], precision, 1)
    rgba = rgb.convert('RGBA')
    rgba.putalpha(Image.fromarray(np.tile(np.arange(96, dtype='uint8') * 2, (64, 1))))
    rgba.save(paths['png-alpha'])
    write_tagged_image(paths['tiff16'], precision, 1)
    rgb.save(paths['tiff-pages'], save_all=True, append_images=[Image.fromarray(255 - samples)])
    rgb.save(paths['webp'], format='WEBP', lossless=True)
    big_tiff(paths['bigtiff'], precision)
    expected.update(jpeg={'format': 'JPEG', 'bit_depth': 8}, mpo={'format': 'MPO'},
                    png8={'format': 'PNG', 'bit_depth': 8, 'transparency': False},
                    png16={'format': 'PNG', 'bit_depth': 16, 'transparency': False},
                    tiff16={'format': 'TIFF', 'bit_depth': 16, 'page_count': 1},
                    webp={'format': 'WebP', 'bit_depth': 8},
                    bigtiff={'format': 'TIFF', 'bit_depth': 16, 'page_count': 1})
    expected['png-alpha'] = {'format': 'PNG', 'bit_depth': 8, 'transparency': True}
    expected['tiff-pages'] = {'format': 'TIFF', 'bit_depth': 8, 'page_count': 2}
    literal_pixels.update(png16=precision, tiff16=precision, bigtiff=precision)
    hashes = {name: digest(path) for name, path in paths.items()}
    command, server = adapters(tmp_path)
    project_path = tmp_path / 'formats.tlmaker'
    records = []
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'gui-cache')
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(root)), 0, 0)
        wait_io(window)
        # A scan is still on Import. Review it before asking the visible viewer for original pixels.
        window._confirm_import()
        until(lambda: window.workspace.get_visible_child_name() == 'Sequences'
              and window.preview_area.get_mapped() and window.preview_area.get_width() > 0)
        for index, sequence in enumerate(window.sequences):
            name = sequence.directory.name
            window._pick_clip(index)
            until(lambda: window._still_runner is None and window._still_pending is None)
            details = inspect_file(paths[name])
            assert window._preview_metadata == details
            assert all(details[key] == value for key, value in expected[name].items()), (name, details)
            if name != 'mpo': assert (details['width'], details['height']) == (96, 64)
            clip = next(clip for clip in window.history.current.clips if clip.reference == SequenceRef.of(sequence))
            record = {'name': name, 'clip_id': clip.id, 'metadata': details,
                      'native_preview': window.preview_pixbuf is not None}
            if window.preview_pixbuf is None:
                assert name == 'bigtiff', (name, window._still_error)
                assert window._still_error and 'Preview unavailable' in window.preview_label.get_text()
                record['limitation'] = 'Metadata readable; candidate native decoder rejected BigTIFF.'
            else:
                window._viewer_zoom(window.preview_area, 'actual')
                until(lambda: bool(window._detail_tiles) and window._detail_runner is None)
                region, texture = window._detail_tiles[0]
                gui = tmp_path / (name + '-gui.png'); assert texture.save_to_png(str(gui))
                record['region'] = list(region)
                window._viewer_zoom(window.preview_area, 'fit')
                window._open_in_framing()
                assert window.workspace.get_visible_child_name() == 'Framing'
                window._set_crop((4, 4, 32, 24)); window._commit_project_from_ui()
                assert Crop.of(window.history.current.settings_for(clip.reference)) == Crop(True, 4, 4, 32, 24)
                window.tabs['Sequences'].set_active(True)
            records.append(record)
        assert len(records) == len(paths)
        window._pick_clip(next(index for index, sequence in enumerate(window.sequences) if sequence.directory.name == 'png16'))
        wait_preview(window)
        window._write_project(project_path); wait_io(window)
        persisted = load_project(project_path)
        assert persisted == window.history.current == window.saved_project
        window._request_scan(_ScanRequest('open', path=project_path)); wait_preview(window)
        assert window.history.current == persisted and window._crop_rect() == (4, 4, 32, 24)
    finally:
        window._stop_background_work(); window.destroy(); settle()
    saved = project_path.read_bytes()
    for record in records:
        name, clip_id = record['name'], record['clip_id']
        inspected = command('frame-inspect', project_path, '--clip', clip_id)
        assert all(inspected[key] == value for key, value in record['metadata'].items())
        destination = tmp_path / (name + '-cli.png')
        region = record.get('region', [4, 4, 32, 24])
        result = command('frame-preview', project_path, '--clip', clip_id, '--source', '--region', *region,
                         '--output', destination, '--cache-dir', tmp_path / 'cli-cache', success=record['native_preview'])
        if record['native_preview']:
            assert result['sampling'] == 'source-pixels'
            assert np.array_equal(display_pixels(destination), display_pixels(tmp_path / (name + '-gui.png')))
            if name in literal_pixels:
                x, y, width, height = region
                actual = pixels(destination, width, height)[0]
                expected_pixels = literal_pixels[name][y:y+height, x:x+width]
                error = int(np.abs(actual.astype('int32') - expected_pixels.astype('int32')).max())
                assert error == 0, (name, 'literal 16-bit source mismatch', error)
                record['literal_16bit_max_error'] = error
            elif name in {'png8', 'tiff-pages', 'webp'}:
                # RGB8 unpacking follows the accepted libavfilter path, not ideal sample*257 replication.
                reference = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-noautorotate',
                    '-i', str(paths[name]), '-map', '0:v:0', '-frames:v', '1', '-vf', 'format=rgb48be',
                    '-pix_fmt', 'rgb48be', '-f', 'rawvideo', 'pipe:1'],
                    capture_output=True, check=True, timeout=20).stdout
                assert len(reference) == 96 * 64 * 3 * 2, (name, len(reference))
                reference = np.frombuffer(reference, dtype='>u2').reshape(64, 96, 3)
                x, y, width, height = region
                actual = pixels(destination, width, height)[0]
                expected_pixels = reference[y:y+height, x:x+width]
                error = int(np.abs(actual.astype('int32') - expected_pixels.astype('int32')).max())
                assert error == 0, (name, 'independent FFmpeg RGB48 reference mismatch', error)
                ideal = samples[y:y+height, x:x+width].astype('int32') * 257
                ideal_error = int(np.abs(actual.astype('int32') - ideal).max())
                assert ideal_error <= 300, (name, 'accepted RGB8 conversion error exceeded', ideal_error)
                record.update(ffmpeg_rgb48_max_error=error, ideal_rgb8_replication_max_error=ideal_error)
        else:
            assert 'error' in result and not destination.exists()

    async def check_mcp():
        with anyio.fail_after(100):
            async with Client(server, mode='auto', read_timeout_seconds=20) as client:
                opened = await client.call_tool('project_open', {'path': str(project_path)})
                assert not opened.is_error
                state = opened.structured_content
                for record in records:
                    args = {'session_id': state['session_id'], 'expected_revision': state['revision'], 'clip_id': record['clip_id']}
                    inspected = await client.call_tool('frame_inspect', args)
                    assert not inspected.is_error, inspected.structured_content
                    assert all(inspected.structured_content[key] == value for key, value in record['metadata'].items())
                    preview = await client.call_tool('frame_preview', {**args, 'view': 'source',
                        'region': record.get('region', [4, 4, 32, 24])})
                    assert not preview.is_error, preview.structured_content
                    completed = await result_for(client, preview.structured_content)
                    assert completed.structured_content['state'] == ('succeeded' if record['native_preview'] else 'failed')
                    images = [part for part in completed.content if isinstance(part, ImageContent)]
                    if record['native_preview']:
                        assert len(images) == 1
                        data = base64.b64decode(images[0].data, validate=True)
                        assert data == (tmp_path / (record['name'] + '-cli.png')).read_bytes()
                    else:
                        assert not images
                current = await client.call_tool('project_inspect', {'session_id': state['session_id']})
                assert not current.is_error and current.structured_content == state
    anyio.run(check_mcp)
    assert project_path.read_bytes() == saved
    assert {name: digest(path) for name, path in paths.items()} == hashes and digest(original) == checksum
    assert not list((tmp_path / 'mcp-cache').iterdir()) and not list((tmp_path / 'cli-cache').iterdir())
    assert not list(tmp_path.rglob('.ptm-job-*'))
    (tmp_path / 'format-acceptance.json').write_text(json.dumps({
        'original': str(original), 'original_sha256': checksum, 'records': records,
        'fixture_provenance': 'MPO is an unchanged original-file copy; other images are 96×64 conversions of its first image. PNG16/TIFF16/BigTIFF include deliberate synthetic low-bit detail, not native camera 16-bit source evidence.',
        'fixture_sha256': hashes, 'project_unchanged_by_inspection': True,
        'limits': ['Transparent PNG output is the existing opaque RGB preview path; no alpha editing claim.',
                   'Multipage TIFF checks the first image and page-count metadata, not page editing.',
                   'Unprofiled RGB8 conversion matches independent FFmpeg RGB48 output; it is not ideal sample*257 replication. Exact source-level assertions apply to the synthetic 16-bit fixtures.']}, indent=2) + '\n')


def test_malformed_formats_fail_without_stale_gui_or_project_output_changes(tmp_path, monkeypatch):
    original, checksum, rgb, _samples, _precision = derived_pixels()
    root = tmp_path / 'errors'; root.mkdir()
    good = root / 'Good001.png'; rgb.save(good)
    (root / 'Broken001.png').write_bytes(good.read_bytes()[:33])
    (root / 'Unsupported001.tif').write_bytes(b'Unrecognized image bytes; not a TIFF file.')
    command, server = adapters(tmp_path)
    project_path = tmp_path / 'errors.tlmaker'
    command('create', project_path, '--input', root)
    original_project = load_project(project_path)
    saved = project_path.read_bytes()
    bad_ids = {clip.reference.prefix: clip.id for clip in original_project.clips if clip.reference.prefix != 'Good'}
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'gui-cache')
    try:
        window._request_scan(_ScanRequest('open', path=project_path)); wait_io(window)
        window.tabs['Sequences'].set_active(True)
        good_index = next(index for index, sequence in enumerate(window.sequences) if sequence.prefix == 'Good')
        window._pick_clip(good_index); wait_preview(window)
        assert window.detail_values[0].get_text() == 'PNG'
        window._set_crop((4, 4, 32, 24)); window._commit_project_from_ui()
        good_ref = SequenceRef.of(window.sequences[good_index])
        good_crop = window.history.current.settings_for(good_ref)
        for index, sequence in enumerate(window.sequences):
            if sequence.prefix == 'Good': continue
            window._pick_clip(index); wait_preview(window, success=False)
            assert window._preview_metadata is None and not window._detail_tiles
            assert [value.get_text() for value in window.detail_values] == ['—', '—', '—']
            assert 'Preview unavailable' in window.preview_label.get_text()
            snapshot(window, tmp_path / (sequence.prefix + '-unavailable.png'))
            assert window.history.current.settings_for(good_ref) == good_crop
            window._pick_clip(good_index); wait_preview(window)
            assert window.detail_values[0].get_text() == 'PNG' and window._crop_rect() == (4, 4, 32, 24)
    finally:
        window._stop_background_work(); window.destroy(); settle()
    for name, clip_id in bad_ids.items():
        assert 'error' in command('frame-inspect', project_path, '--clip', clip_id, success=False)
        destination = tmp_path / (name + '-previous.png'); destination.write_bytes(b'previous output')
        assert 'error' in command('frame-preview', project_path, '--clip', clip_id, '--source',
            '--output', destination, '--overwrite', '--cache-dir', tmp_path / 'cli-cache', success=False)
        assert destination.read_bytes() == b'previous output'

    async def check_mcp():
        with anyio.fail_after(60):
            async with Client(server, mode='auto', read_timeout_seconds=20) as client:
                opened = await client.call_tool('project_open', {'path': str(project_path)})
                assert not opened.is_error
                state = opened.structured_content
                for clip_id in bad_ids.values():
                    args = {'session_id': state['session_id'], 'expected_revision': state['revision'], 'clip_id': clip_id}
                    assert (await client.call_tool('frame_inspect', args)).is_error
                    preview = await client.call_tool('frame_preview', {**args, 'view': 'source'})
                    assert not preview.is_error
                    completed = await result_for(client, preview.structured_content)
                    assert completed.structured_content['state'] == 'failed'
                    assert not any(isinstance(part, ImageContent) for part in completed.content)
                current = await client.call_tool('project_inspect', {'session_id': state['session_id']})
                assert not current.is_error and current.structured_content == state
    anyio.run(check_mcp)
    assert project_path.read_bytes() == saved and digest(original) == checksum
    assert not list((tmp_path / 'mcp-cache').iterdir()) and not list((tmp_path / 'cli-cache').iterdir())
    assert not list(tmp_path.rglob('.ptm-job-*'))
