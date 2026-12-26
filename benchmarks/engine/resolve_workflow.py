"""Opt-in real camera master and proxy checks. No external editor or private library is opened."""
import hashlib
import json
from fractions import Fraction
import subprocess

import pytest

from benchmarks.engine.camera_guard import camera_sequence
from timelapse_maker.engine import RenderSettings, find_sequences
from timelapse_maker.metadata import inspect_file
from timelapse_maker.project import Project, SequenceRef
from timelapse_maker.resolve_handoff import publish_handoff, review_handoff
from timelapse_maker.runner import FFmpegRunner


def _probe(movie, raster, count, tc, *, grid=(128, 72)):
    args = ['ffprobe', '-v', 'error', '-threads', '1', '-of', 'json', '-show_streams',
            '-show_entries', 'packet=pts,stream_index', str(movie)]
    data = json.loads(subprocess.check_output(args, timeout=30))
    video, track = data['streams']
    assert [video['width'], video['height']] == raster
    assert track['codec_tag_string'] == 'tmcd'
    assert video['tags']['timecode'] == track['tags']['timecode'] == tc
    assert video['avg_frame_rate'] == '24/1' and int(video['nb_frames']) == count
    times = [int(p['pts']) * Fraction(video['time_base']) for p in data['packets'] if p['stream_index'] == video['index']]
    assert times == [Fraction(t, 24) for t in range(count)]
    # Compare framing on a common luma grid. This does not certify 1:1 colour or lossy edge fidelity.
    luma = subprocess.check_output(['ffmpeg', '-v', 'error', '-threads', '1', '-filter_threads', '1',
                                    '-i', str(movie), '-vf', f'scale={grid[0]}:{grid[1]}:flags=area', '-pix_fmt', 'gray',
                                    '-threads', '1', '-f', 'rawvideo', '-'], timeout=60)
    assert len(luma) == grid[0] * grid[1] * count
    return dict(codec=video['codec_name'], profile=video['profile'], pixels=video['pix_fmt'],
                raster=raster, bytes=movie.stat().st_size, samples=len(times)), luma


@pytest.mark.parametrize('profile', ['prores', 'dnxhr'])
def test_full_size_camera_handoff(tmp_path, profile):
    shoot = camera_sequence(tmp_path)
    folder = tmp_path / 'camera'
    folder.mkdir()
    originals = shoot.frames[::20]
    for i, original in enumerate(originals):
        (folder / f'shot{i:04}.jpg').symlink_to(original)
    def digests():
        return [hashlib.sha256(path.read_bytes()).digest() for path in originals]

    before = digests()
    take, = find_sequences(folder)
    ref = SequenceRef.of(take)
    tc = '01:59:59:22'
    settings = RenderSettings(codec_id='prores_mov' if profile == 'prores' else 'dnxhr_hqx_mov',
                              timecode=tc, trim_cuts=((1, 2),), hold_seconds=2 / 24)
    project = Project(settings=settings, selected_sequences=(ref,)).with_markers(ref, (1, 5))
    plan = review_handoff(project, [take], tmp_path / 'pair', profile=profile, full_verification=True)
    logs, runner = [], FFmpegRunner()
    result = publish_handoff(plan, runner, log=logs.append)
    assert result.success, (result.message, inspect_file(take.frames[0])['format'],
                            runner.output_color_space, logs[-4:])
    moved = result.completed[0].rename(tmp_path / 'moved')
    data = json.loads((moved / 'manifest.json').read_text())
    assert data['markers'][0]['status'] == 'excluded' and data['markers'][1]['duration'] == 3
    asset, = data['assets']
    assert asset['frames'] == 7 and asset['size'] == [4592, 2584] and asset['proxy_size'] == [1920, 1080]
    master, pixels = _probe(moved / asset['master'], asset['size'], 7, tc)
    proxy, scaled = _probe(moved / asset['proxy'], asset['proxy_size'], 7, tc)
    expected = ('prores', 'HQ', 'Proxy') if profile == 'prores' else ('dnxhd', 'DNXHR HQX', 'DNXHR LB')
    assert master['codec'] == proxy['codec'] == expected[0]
    assert (master['profile'], proxy['profile']) == expected[1:]
    for key in ('master', 'proxy'):
        with (moved / asset[key]).open('rb') as stream:
            assert hashlib.file_digest(stream, 'sha256').hexdigest() == asset[key + '_sha256']
    assert digests() == before
    stride = 128 * 72
    errors = [sum(abs(a - b) for a, b in zip(pixels[i:i+stride], scaled[i:i+stride])) / stride
              for i in range(0, len(pixels), stride)]
    # Predeclared tolerance for these two lossy proxy profiles, on this workload only.
    assert max(errors) < 5
    report = dict(master=master, proxy=proxy, mean_absolute_luma_errors=errors, clock=tc,
                  rate='24/1', frames=7, cut=1, holds=2, verified_originals=len(originals))
    (tmp_path / 'pair.json').write_text(json.dumps(report, indent=2))
