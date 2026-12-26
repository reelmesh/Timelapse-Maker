"""Atomic, full-resolution numbered PNG bundles. Native cases run only in the guarded queue."""
import csv
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import zlib

import pytest

from timelapse_maker import cli, native, rendering
from timelapse_maker.engine import RenderSettings, TimingMap, find_sequences
from timelapse_maker.photo_export import render_photos, review_photos
from timelapse_maker.project import Project, SequenceRef, save_project
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary, rgb16_sequence


def _png(level=0):
    def chunk(name, data):
        return struct.pack('>I', len(data)) + name + data + struct.pack('>I', zlib.crc32(name + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 16, 8, 16, 2, 0, 0, 0)) +
            chunk(b'sRGB', b'\x01') + chunk(b'gAMA', struct.pack('>I', 45455)) +
            chunk(b'IDAT', zlib.compress((b'\x00' + bytes([level]) * 96) * 8)) + chunk(b'IEND', b''))


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    source = tmp_path / 'private-camera-folder'
    source.mkdir()
    for prefix in ('A', 'B'):
        for i in range(5):
            (source / f'{prefix}{i:03}.png').write_bytes(_png())
    clips = find_sequences(source)
    settings = RenderSettings(trim_start=1, trim_cuts=((2, 3),), hold_seconds=0.25)
    project = Project(str(source), settings=settings, selected_sequences=tuple(map(SequenceRef.of, reversed(clips))))
    monkeypatch.setattr(native, 'native_executable', lambda: Path('/mock/native/timelapse-render'))
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cpu')
    return project, clips


class Runner(FFmpegRunner):
    def __init__(self, after_write=None):
        super().__init__()
        self.commands = []
        self.after_write = after_write

    def run(self, command, *args, **kwargs):
        self.commands.append(command)
        if '--preflight' in command:
            return 0
        folder = Path(command[command.index('--output') + 1])
        folder.mkdir()
        for i in range(int(command[command.index('--numbered-png') + 1])):
            (folder / f'frame-{i + 1:08}.png').write_bytes(_png())
        if self.after_write:
            self.after_write(folder)
        return 0


@pytest.mark.parametrize('mode,indices', [('ticks', [1, 3, 4] + [4] * 6), ('retained', [1, 3, 4])])
def test_complete_bundle_respects_order_counts_and_relative_manifest(snapshot, tmp_path, mode, indices):
    project, clips = snapshot
    review = review_photos(project, clips, tmp_path / 'photos', mode=mode)
    assert review.count == 2 * len(indices)
    assert [(clip.ticks, clip.retained) for clip in review.clips] == [(9, 3)] * 2
    assert [clip.sequence for clip in review.clips] == clips[::-1]
    assert str(tmp_path) not in json.dumps(review.summary())
    runner = Runner()
    target, = review.paths
    result = render_photos(project, clips, target, runner, tmp_path / 'cache', mode=mode, review=review)
    assert result.success and result.completed == (target,), result
    assert ['--preflight' in command for command in runner.commands] == [True, True, False, False]
    for command in runner.commands:
        assert '--still-preview' not in command and '--decode-scale' not in command
        assert command[command.index('--pixel-format') + 1] == 'rgb48be'
        assert command[command.index('--overwrite') + 1] == '0'
        assert command[command.index('--filter') + 1].endswith('format=rgb48be')
    manifest = json.loads((target / 'manifest.json').read_text())
    assert str(tmp_path) not in json.dumps(manifest)
    assert manifest['count'] == review.count and manifest['mode'] == mode
    assert manifest['clips'][0]['colour'] == {'srgb': True, 'gamma': .45455}
    with (target / 'frames.csv').open() as stream:
        rows = list(csv.DictReader(stream))
    assert [int(record['source_index']) for record in rows] == indices * 2
    assert all(record['sha256'] == hashlib.sha256((target / record['path']).read_bytes()).hexdigest() for record in rows)
    assert rows[0]['path'] == '0001/frame-00000001.png'
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_retained_mode_requires_explicit_timing_decision_for_motion(snapshot, tmp_path):
    project, clips = snapshot
    moving = replace(project, settings=replace(project.settings, pan_zoom_enabled=True,
                                             pan_zoom_start=(0, 0, 16, 8), pan_zoom_end=(4, 2, 8, 4)))
    assert review_photos(moving, clips, tmp_path / 'photos').count == 18
    with pytest.raises(ValueError, match='output ticks'):
        review_photos(moving, clips, tmp_path / 'photos', mode='retained')
    with pytest.raises(ValueError, match='mode'):
        review_photos(project, clips, tmp_path / 'photos', mode='invalid')


def test_photo_validation_checks_every_clip_without_publishing(snapshot, tmp_path):
    project, clips = snapshot
    runner = Runner()
    target = tmp_path / 'photos'
    result = render_photos(project, clips, target, runner, tmp_path / 'cache', validate_only=True)
    assert result.success and result.planned == (target,) and not result.completed
    assert len(runner.commands) == 2 and all('--preflight' in command for command in runner.commands)
    assert not target.exists() and not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize('existing', ['file', 'folder', 'dangling', 'source', 'project', 'backup'])
def test_photo_export_never_replaces_files_folders_or_aliases(snapshot, tmp_path, existing):
    project, clips = snapshot
    path = tmp_path / 'test.tlmaker'
    path.write_text('project')
    backup = tmp_path / 'test.v24-000000000000.tlmaker'
    backup.write_text('backup')
    target = tmp_path / 'photos'
    if existing == 'file':
        target.write_text('other file')
    elif existing == 'folder':
        target.mkdir()
    elif existing == 'dangling':
        target.symlink_to(tmp_path / 'missing')
    elif existing == 'source':
        target.symlink_to(clips[0].frames[0])
    else:
        os.link(path if existing == 'project' else backup, target)
    runner = Runner()
    result = render_photos(project, clips, target, runner, tmp_path / 'cache', project_path=path)
    assert not result.success and not runner.commands
    assert path.read_text() == 'project' and backup.read_text() == 'backup'
    assert clips[0].frames[0].read_bytes() == _png()
    if existing in ('project', 'backup'):
        assert 'project file' in result.message


@pytest.mark.parametrize('damage', ['truncated', 'crc', 'missing', 'extra', 'symlink', 'cancel', 'competing', 'source'])
def test_bad_or_cancelled_batch_never_publishes_any_clip(snapshot, tmp_path, damage):
    project, clips = snapshot
    target = tmp_path / 'photos'
    def change(folder):
        if folder.name != '0002':
            return
        first = folder / 'frame-00000001.png'
        if damage == 'truncated':
            first.write_bytes(_png()[:-9])
        elif damage == 'crc':
            first.write_bytes(_png()[:-1] + b'\x00')
        elif damage == 'missing':
            first.unlink()
        elif damage == 'extra':
            (folder / 'unknown.png').write_bytes(_png())
        elif damage == 'symlink':
            first.unlink()
            first.symlink_to(clips[0].frames[0])
        elif damage == 'cancel':
            runner.cancel()
        elif damage == 'competing':
            target.mkdir()
            (target / 'keep').write_text('never merge')
        elif damage == 'source':
            clips[0].frames[-1].write_bytes(b'changed test fixture')
    runner = Runner(change)
    result = render_photos(project, clips, target, runner, tmp_path / 'cache')
    assert not result.success and not result.completed and not list(tmp_path.glob('.ptm-job-*')), result
    assert result.cancelled is (damage == 'cancel')
    if damage == 'competing':
        assert [p.name for p in target.iterdir()] == ['keep']
    else:
        assert not target.exists()


def test_photo_review_rejects_redirected_parent_and_late_cancel_preserves_success(snapshot, tmp_path, monkeypatch):
    project, clips = snapshot
    a, b = tmp_path / 'a', tmp_path / 'b'
    a.mkdir()
    b.mkdir()
    alias = tmp_path / 'output'
    alias.symlink_to(a)
    target = alias / 'photos'
    review = review_photos(project, clips, target)
    def redirect(folder):
        alias.unlink()
        alias.symlink_to(b)
    result = render_photos(project, clips, target, Runner(redirect), tmp_path / 'cache', review=review)
    assert not result.success and not list(a.iterdir()) and not list(b.iterdir())
    runner = Runner()
    publish = rendering.publish_file
    def cancel_after_publication(*args, **kwargs):
        publish(*args, **kwargs)
        runner.cancel()
    monkeypatch.setattr(rendering, 'publish_file', cancel_after_publication)
    result = render_photos(project, clips, target, runner, tmp_path / 'cache')
    assert result.success and not result.cancelled and result.completed == (target,)


@pytest.mark.parametrize('mode', ['retained', 'ticks'])
def test_native_numbered_png_matches_original_rgb16_after_cuts_retime_and_hold(rgb16_sequence, tmp_path, mode):
    import numpy as np
    seq, originals = rgb16_sequence
    settings = RenderSettings(trim_cuts=((1, 2),), retime_enabled=True, retime_speed=0.5,
                              hold_seconds=2 / 24, crop_enabled=True, crop_x=3, crop_y=5, crop_width=73, crop_height=51)
    project = Project(settings=settings, selected_sequences=(SequenceRef.of(seq),))
    logs = []
    target = tmp_path / 'photos'
    result = render_photos(project, [seq], target, FFmpegRunner(), tmp_path / 'cache', mode=mode, log=logs.append)
    assert result.success, (result, logs)
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-nostdin', '-threads', '1',
                                   '-i', str(target / '0001/frame-%08d.png'), '-pix_fmt', 'rgb48le',
                                   '-f', 'rawvideo', 'pipe:1'], timeout=15)
    pixels = np.frombuffer(raw, dtype='<u2').reshape(-1, 51, 73, 3)
    timing = TimingMap(settings, seq.frame_count)
    indices = ([0, 2, 3] if mode == 'retained' else
               [timing.source_index(index) for index in range(timing.output_frames)])
    assert np.array_equal(pixels, originals[indices, 5:56, 3:76])


def test_native_numbered_png_at_full_resolution_has_managed_srgb_and_gamma(native_binary, tmp_path):
    import numpy as np
    from test_native import _profiled_png, _matrix_icc, pixels, render
    source = np.arange(64 * 1536 * 3, dtype='uint16').reshape(64, 1536, 3)
    _profiled_png(tmp_path / 'A001.png', source, _matrix_icc(False))
    seq, = find_sequences(tmp_path)
    settings = RenderSettings(codec_id='ffv1_mkv')
    code, reference, logs, _ = render(seq, tmp_path, settings)
    assert not code, logs
    project = Project(settings=settings, selected_sequences=(SequenceRef.of(seq),))
    target = tmp_path / 'photos'
    result = render_photos(project, [seq], target, FFmpegRunner(), tmp_path / 'cache', log=logs.append)
    assert result.success, (result, logs)
    info = json.loads((target / 'manifest.json').read_text())['clips'][0]
    assert info['width'] == 1536 and info['height'] == 64
    assert info['colour']['srgb'] and info['colour']['gamma'] == .45455
    assert np.array_equal(pixels(target / '0001/frame-00000001.png', 1536, 64), pixels(reference, 1536, 64))


def test_native_numbered_png_240_photos_at_24_fps(native_binary, tmp_path):
    source = tmp_path / 'take'
    source.mkdir()
    for level in range(240):
        (source / f'A{level:03}.png').write_bytes(_png(level))
    sequence, = find_sequences(source)
    project = Project(str(source), selected_sequences=(SequenceRef.of(sequence),))
    target = tmp_path / 'photos'
    logs = []
    result = render_photos(project, [sequence], target, FFmpegRunner(), tmp_path / 'cache', log=logs.append)
    assert result.success, (result, logs)
    info = json.loads((target / 'manifest.json').read_text())['clips'][0]
    assert info['count'] / info['output_fps'] == 10
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-nostdin', '-threads', '1',
                                   '-framerate', '24', '-i', str(target / info['pattern']),
                                   '-pix_fmt', 'rgb48be', '-f', 'rawvideo', 'pipe:1'], timeout=15)
    assert raw == b''.join(bytes([level]) * 768 for level in range(240))


def test_native_numbered_png_and_movie_match_over_animated_exposure_crop_and_hold(rgb16_sequence, tmp_path):
    from test_native import pixels
    import numpy as np
    seq, _ = rgb16_sequence
    settings = RenderSettings(codec_id='ffv1_mkv', ramp_enabled=True, ramp_nodes=((0, 0.), (3, .25)),
                              crop_enabled=True, crop_x=4, crop_width=84, crop_height=56,
                              pan_zoom_enabled=True, pan_zoom_start=(4, 0, 84, 56), pan_zoom_end=(25, 14, 42, 28),
                              hold_seconds=2 / 24)
    project = Project(settings=settings, selected_sequences=(SequenceRef.of(seq),))
    logs = []
    movie = rendering.render_project(project, [seq], tmp_path / 'movie', FFmpegRunner(), tmp_path / 'cache', log=logs.append)
    assert movie.success, (movie, logs)
    target = tmp_path / 'photos'
    result = render_photos(project, [seq], target, FFmpegRunner(), tmp_path / 'cache', log=logs.append)
    assert result.success, (result, logs)
    assert np.array_equal(pixels(target / '0001/frame-%08d.png', 84, 56), pixels(movie.completed[0], 84, 56))


@pytest.mark.parametrize('alpha', [254, 255])
def test_native_numbered_png_rejects_transparency_without_rejecting_opaque_rgba(native_binary, tmp_path, alpha):
    image = pytest.importorskip('PIL.Image')
    rgba = image.new('RGBA', (32, 32), (60, 80, 100, 255))
    rgba.putpixel((31, 31), (60, 80, 100, alpha))
    rgba.save(tmp_path / 'A001.png')
    seq, = find_sequences(tmp_path)
    project = Project(selected_sequences=(SequenceRef.of(seq),))
    target = tmp_path / 'photos'
    logs = []
    result = render_photos(project, [seq], target, FFmpegRunner(), tmp_path / 'cache', log=logs.append)
    assert result.success is (alpha == 255), (result, logs)
    assert target.exists() is result.success
    if alpha != 255:
        assert 'opaque' in '\n'.join(logs)


@pytest.mark.parametrize('damage', ['overwrite', 'count', 'compression'])
def test_native_numbered_png_fails_closed(rgb16_sequence, tmp_path, damage):
    seq, _ = rgb16_sequence
    target = tmp_path / 'photos'
    command = native.native_command(seq, RenderSettings(), target, [], numbered_png=True)
    key, value = {'overwrite': ('--overwrite', '1'), 'count': ('--numbered-png', '5'),
                  'compression': ('compression_level', '0')}[damage]
    command[command.index(key) + 1] = value
    logs = []
    assert FFmpegRunner().run(command, on_log=logs.append) != 0, logs
    assert not target.exists() and not list(tmp_path.glob('.ptm-job-*'))


def test_cli_photo_review_and_export(native_binary, tmp_path, capsys):
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'S001.png').write_bytes(_png())
    sequence, = find_sequences(source)
    project = Project(str(source), settings=RenderSettings(hold_seconds=.25), selected_sequences=(SequenceRef.of(sequence),))
    path, target = tmp_path / 'test.tlmaker', tmp_path / 'photos'
    save_project(project, path)
    command = ['export-photos', str(path), '--output', str(target), '--mode', 'retained', '--json']
    assert cli.main([*command, '--validate-only']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['photos']['clips'][0]['ticks'] == 7 and result['photos']['count'] == 1
    assert not target.exists()
    assert cli.main(command) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['success'] and result['completed'] == [str(target)]
    assert (target / '0001/frame-00000001.png').exists()


@pytest.mark.parametrize('change', [
    {'temporal_effects': (('blend', 3, 0.6),)},
    {'gap_repairs': ((3, 'next', 4, 4),)},
])
def test_retained_requires_ticks_for_synthetic_samples_with_manifest_provenance(snapshot, tmp_path, change):
    project, clips = snapshot
    project = replace(project, settings=replace(project.settings, **change))
    target = tmp_path / 'photos'
    with pytest.raises(ValueError, match='output ticks'):
        review_photos(project, clips, target, mode='retained')
    review = review_photos(project, clips, target, mode='ticks')
    assert review.count == 18
    result = render_photos(project, clips, target, Runner(), tmp_path / 'cache', review=review)
    assert result.success, result.message
    for item in json.loads((target / 'manifest.json').read_text())['clips']:
        if 'gap_repairs' in change:
            assert item['photo_replacements'] == [dict(source_index=3, method='next', inputs=[4])]
        else:
            assert item['temporal_effects'] == [dict(effect='blend', window=3, strength=.6)]


def test_disabled_temporal_effect_can_still_write_kept_photos(snapshot, tmp_path):
    project, clips = snapshot
    settings = replace(project.settings, temporal_effects=(('average', 3, 0.),))
    review = review_photos(replace(project, settings=settings), clips, tmp_path / 'photos', mode='retained')
    assert review.count == 6


def test_dpx_preflight_checks_whole_batch_space_before_writing(snapshot, tmp_path, monkeypatch):
    from timelapse_maker import size_estimate
    from types import SimpleNamespace
    project, clips = snapshot
    monkeypatch.setattr(size_estimate.shutil, 'disk_usage', lambda directory: SimpleNamespace(
        free=size_estimate.OUTPUT_RESERVE_BYTES + 1024))
    runner = Runner()
    target = tmp_path / 'dpx-out'
    result = render_photos(project, clips, target, runner, tmp_path / 'cache', format='dpx')
    assert not result.success and 'DPX' in result.message and '5 GiB' in result.message
    assert all('--preflight' in command for command in runner.commands)
    assert not target.exists()
