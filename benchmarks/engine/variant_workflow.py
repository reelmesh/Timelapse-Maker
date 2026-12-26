"""Opt-in camera qualification of named outputs, frozen queue jobs and 1:1 proofs."""
import csv
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.engine.camera_guard import camera_sequence
from benchmarks.engine.resolve_workflow import _probe
from timelapse_maker._storage import OUTPUT_RESERVE_BYTES
from timelapse_maker.engine import RenderSettings, TimingMap, find_sequences
from timelapse_maker.metadata import inspect_file
from timelapse_maker.operations import ProjectSession, apply_edit, scan_project
from timelapse_maker.pan_zoom import pan_zoom_rect
from timelapse_maker.persistent_queue import QueueStore, _proof
from timelapse_maker.preview import frame_preview, output_size
from timelapse_maker.project import Project, SequenceRef
from timelapse_maker.relink import capture_sources
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.variants import rows, select


ORIGINAL = (4592, 2584)
PORTRAIT = (1080, 1920)
UHD = (3840, 2160)
RASTERS = dict(Master=ORIGINAL, Proxy=(1920, 1080), Portrait=PORTRAIT, UHD=UHD, Retained=ORIGINAL, Ticks=PORTRAIT)
TC = '01:59:59:22'
KEPT = [0, 2, 3, 4]
TICKS = [0, 2, 2, 3, 4, 4]
UHD_CROP = (160, 128, 4096, 2304)
# Independent source coordinates at the five moving ticks and one hold.
POSES = [(1520 + 90 * i, 12 + 160 * i, *PORTRAIT) for i in (0, 1, 2, 3, 4, 4)]
SCRATCH = 2 * 1024**3


def _digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _session(work, originals):
    folder = work / 'photos'
    folder.mkdir()
    for index, original in enumerate(originals):
        (folder / f'shot{index:04}.jpg').symlink_to(original)
    take, = find_sequences(folder)
    header = inspect_file(take.frames[0])
    assert (header['width'], header['height']) == ORIGINAL
    ref = SequenceRef.of(take)
    project = Project(input_folder=str(folder), output_folder=str(work / 'Master'),
                      settings=RenderSettings(codec_id='prores_mov', timecode=TC),
                      selected_sequences=(ref,), active_sequence=ref)
    session = ProjectSession(capture_sources(project, [take]))
    session.set_catalog([take])
    clip = session.clip_id(ref)

    def variant(action, **options):
        apply_edit(session, dict(variant=dict(action=action, **options)))

    def framed(name, canvas, rectangle, **edits):
        variant('duplicate', id='master', name=name)
        x, y, w, h = rectangle
        apply_edit(session, dict(output_folder=str(work / name), clip=clip,
            settings=dict(codec_id='ffv1_mkv', timecode='', scale='custom', scale_policy='fit',
                          custom_width=canvas[0], custom_height=canvas[1]),
            crop=dict(crop_enabled=True, crop_x=x, crop_y=y, crop_width=w, crop_height=h,
                      crop_ratio=[9, 16] if canvas == PORTRAIT else [16, 9]), **edits))

    framed('Portrait', PORTRAIT, (1520, 12, 1440, 2560),
           pan_zoom=dict(pan_zoom_enabled=True, pan_zoom_motion='linear',
                         pan_zoom_start=list(POSES[0]), pan_zoom_end=list(POSES[-1])))
    variant('duplicate', name='Ticks')
    variant('configure', kind='photos', format='png', mode='ticks')
    apply_edit(session, dict(output_folder=str(work / 'Ticks')))
    framed('UHD', UHD, UHD_CROP)
    variant('duplicate', id='master', name='Retained')
    variant('configure', kind='photos', format='tiff', mode='retained')
    apply_edit(session, dict(output_folder=str(work / 'Retained')))
    variant('proxy', id='master', name='Proxy')
    apply_edit(session, dict(output_folder=str(work / 'Proxy')))
    variant('select', id='master')
    # Apply shared edits last. A variant that only copied the original settings will fail.
    apply_edit(session, dict(clip=clip, timing=dict(trim_cuts=[[1, 2]], retime_enabled=True, retime_speed=.8,
               hold_seconds=1 / 24, ramp_enabled=True, ramp_nodes=[[0, .25], [4, .25]])))
    path = work / 'variants.tlmaker'
    session.save(path)
    reopened = ProjectSession.open(path)
    reopened.set_catalog(scan_project(reopened.current))
    assert reopened.current == session.current and reopened.clip_id(ref) == clip
    assert {v.name for v in rows(reopened.current)} == set(RASTERS)
    for variant in rows(reopened.current):
        settings = select(reopened.current, variant.id).settings_for(ref)
        assert variant.parent == ('master' if variant.name == 'Proxy' else '')
        assert output_size(settings, ORIGINAL) == RASTERS[variant.name]
        assert settings.ramp_enabled and settings.ramp_nodes == ((0, .25), (4, .25))
        clock = TimingMap(settings, len(originals))
        assert (clock.moving_frames, clock.hold_frames) == (5, 1)
        assert [clock.source_index(i) for i in range(clock.output_frames)] == TICKS
        if variant.name in ('Portrait', 'Ticks'):
            assert [pan_zoom_rect(settings, i, 5) for i in range(6)] == POSES
        elif variant.name == 'UHD':
            assert (settings.crop_x, settings.crop_y, settings.crop_width, settings.crop_height) == UHD_CROP
            assert settings.scale_policy == 'fit' and not settings.pan_zoom_enabled
        else:
            assert not settings.crop_enabled and not settings.pan_zoom_enabled
    return reopened


def _deliver(work, session):
    root = work / 'queue'
    store = QueueStore(root)
    ids = {v.name: v.id for v in rows(session.current)}
    batch = store.review_session(session, variant_ids=list(ids.values()), full_verification=True,
                                 name_template='{sequence}')
    for job in batch.summary()['jobs']:
        name, settings = job['variant']['name'], job['settings']
        retained = name == 'Retained'
        assert not job['existing'] and len(job['paths']) == 1
        assert Path(job['paths'][0]).resolve().is_relative_to(work)
        assert job['frames'] == (len(KEPT) if retained else len(TICKS))
        assert settings['sizes'] == [list(RASTERS[name])]
        assert settings['verification'] == ('checksums' if name in ('Retained', 'Ticks') else 'full')
        assert settings['rate'] == (None if retained else 24)
        assert settings['hold_frames'] == (0 if retained else 1)
    store.submit(batch, token=batch.token)
    # Changing the live edit after confirmation must leave the saved queue intact.
    apply_edit(session, dict(clip=1, timing=dict(hold_seconds=0)))
    queued = {row['name']: row for row in QueueStore(root).inspect()['jobs']}
    assert queued.keys() == RASTERS.keys() and queued['Proxy']['dependencies'] == [queued['Master']['id']]
    paths = {}
    for name, row in queued.items():
        phases = []
        result = QueueStore(root).run(FFmpegRunner(), identifier=row['id'], status=lambda phase, *_: phases.append(phase))
        assert result['success'] and result['completed'] == row['paths'], (name, result['message'])
        assert phases.index('Checking') < phases.index('Rendering') < phases.index('Verifying')
        paths[name] = Path(row['paths'][0])
        assert sum(p.stat().st_size for p in work.rglob('*') if not p.is_symlink() and p.is_file()) < SCRATCH
    for job in QueueStore(root).inspect()['jobs']:
        assert job['state'] == 'completed' and job['pending'] is None
        published, = job['completed']
        assert published['checksum'] == _proof(paths[job['name']])
    return paths


def _photos(folder, mode, fmt, pixels, raster, sources):
    manifest = json.loads((folder / 'manifest.json').read_text())
    assert (manifest['mode'], manifest['format'], manifest['pixel_format']) == (mode, fmt, pixels)
    clip, = manifest['clips']
    assert (clip['width'], clip['height']) == raster
    assert (clip['retained'], clip['ticks'], clip['output_fps']) == (4, 6, 24)
    with (folder / 'frames.csv').open(newline='') as stream:
        records = list(csv.DictReader(stream))
    assert manifest['count'] == len(records) == len(sources)
    assert [int(record['source_index']) for record in records] == sources
    pattern = folder / clip['pattern']
    for i, record in enumerate(records, 1):
        path = folder / record['path']
        assert path.resolve().is_relative_to(folder) and path == Path(str(pattern) % i)
        assert record['clip_id'] == clip['clip_id']
        assert _digest(path) == record['sha256'] and path.stat().st_size == int(record['bytes'])
    return str(pattern)


def _decode(path, *options, sequence=False):
    inputs = ['-framerate', '24', '-start_number', '1'] if sequence else []
    return subprocess.check_output(['ffmpeg', '-v', 'error', '-nostdin', '-threads', '1', '-filter_threads', '1',
                                    *inputs, '-i', str(path), '-map', '0:v:0', '-fps_mode', 'passthrough',
                                    '-threads', '1', *options, '-'], timeout=90)


def _frames(path, *, sequence=False):
    hashes = _decode(path, '-pix_fmt', 'rgb48le', '-f', 'framehash', '-hash', 'sha256', sequence=sequence)
    frames = [row.rsplit(',', 1)[1].strip() for row in hashes.decode().splitlines() if row and row[0] != '#']
    assert len(frames) == len(TICKS) and all(len(digest) == 64 for digest in frames)
    return frames


def _luma(path, grid, crop=None):
    filters = ['format=gbrp16le']
    if crop:
        x, y, w, h = crop
        filters.append(f'crop={w}:{h}:{x}:{y}')
    filters.append(f'scale={grid[0]}:{grid[1]}:flags=area')
    return _decode(path, '-vf', ','.join(filters), '-pix_fmt', 'gray', '-f', 'rawvideo')


def _errors(actual, reference, limit):
    stride = 160 * 90
    assert len(actual) == len(reference) == stride * len(TICKS)
    errors = [sum(abs(a - b) for a, b in zip(actual[i:i+stride], reference[i:i+stride])) / stride
              for i in range(0, len(actual), stride)]
    assert max(errors) < limit, errors
    return errors


def _lossless(movie, raster, photos, grid, poses):
    data = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-threads', '1', '-of', 'json',
                     '-show_streams', '-show_entries', 'packet=pts', str(movie)], timeout=30))
    video, = data['streams']
    assert (video['codec_name'], video['pix_fmt']) == ('ffv1', 'gbrp16le')
    assert (video['width'], video['height']) == raster and Fraction(video['avg_frame_rate']) == 24
    unit = Fraction(video['time_base'])
    assert len(data['packets']) == len(TICKS) and 0 < unit <= Fraction(1, 24)
    for i, packet in enumerate(data['packets']):
        assert abs(int(packet['pts']) * unit - Fraction(i, 24)) <= unit / 2
    # Compare against an independent crop of each full-resolution, corrected TIFF.
    reference = b''.join(_luma(photos % (KEPT.index(source) + 1), grid, pose) for source, pose in zip(TICKS, poses))
    return _errors(_luma(movie, grid), reference, 2)


def _tiles(work, project, sequence, pngs):
    for tick, x, y in ((0, 0, 0), (2, 457, 913), (5, 920, 1824)):
        metadata, pixels = frame_preview(project, sequence, work / 'proofs', FFmpegRunner(),
                                         output_frame=tick, region=(x, y, 160, 96))
        assert metadata['sampling'] == 'output-pixels' and metadata['source_index'] == TICKS[tick]
        tile = work / 'tile.png'
        tile.write_bytes(pixels)
        raw = ('-pix_fmt', 'rgb48le', '-f', 'rawvideo')
        proof = _decode(tile, *raw)
        assert len(proof) == 160 * 96 * 6 and proof[::2] != proof[1::2]
        assert proof == _decode(pngs % (tick + 1), '-vf', f'crop=160:96:{x}:{y}', *raw)


def test_camera_variants_survive_reopen_and_queue(tmp_path):
    shoot = camera_sequence(tmp_path, cpu_preview=True)
    if shutil.disk_usage(tmp_path).free < OUTPUT_RESERVE_BYTES + SCRATCH:
        raise RuntimeError('Reserve 2 GiB of isolated variant scratch above the 5 GiB free-space floor.')
    originals = shoot.frames[::24]
    assert len(originals) == 5
    before = [_digest(path) for path in originals]
    try:
        with TemporaryDirectory(prefix='variants-', dir=tmp_path) as directory:
            work = Path(directory).resolve()
            session = _session(work, originals)
            portrait = select(session.current, next(v.id for v in rows(session.current) if v.name == 'Portrait'))
            sequence, = session.sequences
            paths = _deliver(work, session)
            retained = _photos(paths['Retained'], 'retained', 'tiff', 'rgb48le', ORIGINAL, KEPT)
            ticks = _photos(paths['Ticks'], 'ticks', 'png', 'rgb48be', PORTRAIT, TICKS)
            frames = _frames(paths['Portrait'])
            assert frames == _frames(ticks, sequence=True)
            assert frames[1] != frames[2] and frames[4] == frames[5]
            _tiles(work, portrait, sequence, ticks)
            master, full = _probe(paths['Master'], list(ORIGINAL), len(TICKS), TC, grid=(160, 90))
            proxy, small = _probe(paths['Proxy'], list(RASTERS['Proxy']), len(TICKS), TC, grid=(160, 90))
            assert master['codec'] == proxy['codec'] == 'prores'
            assert (master['profile'], proxy['profile']) == ('HQ', 'Proxy')
            errors = dict(proxy=_errors(small, full, 5),
                          portrait=_lossless(paths['Portrait'], PORTRAIT, retained, (90, 160), POSES),
                          uhd=_lossless(paths['UHD'], UHD, retained, (160, 90), [UHD_CROP] * len(TICKS)))
    finally:
        assert all(_digest(path) == digest for path, digest in zip(originals, before)), 'Camera input changed'
    report = dict(verified_originals=len(originals), raster=RASTERS, master=master, proxy=proxy, timecode=TC,
                  rate='24/1', retained_sources=KEPT, output_sources=TICKS, exact_rgb48_ticks=len(frames),
                  exact_preview_ticks=[0, 2, 5], mean_absolute_luma_errors=errors)
    (tmp_path / 'variants.json').write_text(json.dumps(report, indent=2))
