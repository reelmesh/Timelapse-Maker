"""One tiny, real queue round trip across the different output families."""
import csv
from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from timelapse_maker._storage import OUTPUT_RESERVE_BYTES
from timelapse_maker.engine import RenderSettings, TimingMap, find_sequences
from timelapse_maker.operations import ProjectSession, scan_project
from timelapse_maker.persistent_queue import QueueStore
from timelapse_maker.project import Crop, PanZoom, Project, SequenceRef, Timing, save_project
from timelapse_maker.relink import capture_sources
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.variants import edit_variant, rows, select
from timelapse_maker.video_inspect import inspect_video
from test_native import _profiled_png, native_binary


def _edit(project, action, **options):
    return edit_variant(project, dict(action=action, **options))


def _prepare(tmp_path):
    np = pytest.importorskip('numpy')
    source = tmp_path / 'take'
    source.mkdir()
    # A horizontal red gradient distinguishes the two pan positions. Green
    # identifies the original, including the jump across the removed photos.
    frame = np.empty((64, 128, 3), dtype='uint16')
    frame[:, :, 0] = np.arange(128) * 320
    frame[:, :, 2] = 12345
    for i in range(240):
        frame[:, :, 1] = 1000 + i * 120
        _profiled_png(source / f'A{i:03}.png', frame, None)
    take, = find_sequences(source)
    ref = SequenceRef.of(take)
    target = tmp_path / 'deliver'
    settings = RenderSettings(codec_id='prores_mov', timecode='01:00:00:00',
                              scale='custom', custom_width=128, custom_height=64)
    master = Project(str(source), str(target), settings, (ref,), active_sequence=ref)
    master = capture_sources(master, [take])
    proxy = _edit(master, 'proxy', name='Proxy')
    proxy = replace(proxy, settings=replace(proxy.settings, custom_width=64, custom_height=32))
    portrait = _edit(select(proxy, 'master'), 'duplicate', name='Portrait')
    portrait = replace(portrait,
                       settings=replace(settings, codec_id='ffv1_mkv', scale='original',
                                        custom_width=None, custom_height=None, timecode=''),
                       crops=((ref, Crop(True, 44, 0, 36, 64, (9, 16))),),
                       pan_zooms=((ref, PanZoom(True, (44, 0, 18, 32), (62, 32, 18, 32))),))
    loop = _edit(portrait, 'duplicate', name='Loop')
    loop = _edit(loop, 'configure', kind='photos', format='apng')
    stills = _edit(select(loop, 'master'), 'duplicate', name='Stills')
    stills = _edit(stills, 'configure', kind='photos', format='png', mode='retained')
    # One shared edit after all copies exist: 216 retained, 192 moving, 48 held.
    timing = Timing(trim_cuts=((48, 72),), retime_enabled=True, retime_speed=1.125, hold_seconds=2.,
                    ramp_enabled=True, ramp_nodes=((0, 0.), (239, .25)))
    project = replace(stills, timings=((ref, timing),))
    path = tmp_path / 'edited.tlmaker'
    save_project(project, path)
    session = ProjectSession.open(path)
    session.set_catalog(scan_project(session.current))
    return session, TimingMap(project.settings_for(ref), 240)


def _rgb16(path):
    # Independent decoder. Never replay a loop or read an unbounded frame count.
    options = ['-ignore_loop', '1'] if path.suffix == '.apng' else []
    return subprocess.check_output(['ffmpeg', '-v', 'error', '-nostdin', '-threads', '1', *options,
                                    '-i', str(path), '-frames:v', '241', '-fps_mode', 'passthrough',
                                    '-pix_fmt', 'rgb48le', '-f', 'rawvideo', 'pipe:1'], timeout=20)


def test_real_queued_outputs_share_timing_but_keep_their_own_framing(native_binary, tmp_path):
    if shutil.disk_usage(tmp_path).free < OUTPUT_RESERVE_BYTES + 64 * 1024**2:
        pytest.skip('Storage reserve leaves no space for synthetic outputs.')
    session, clock = _prepare(tmp_path)
    assert clock.duration == 10 and clock.hold_frames == 48
    store = QueueStore(tmp_path / 'queue')
    batch = store.review_session(session, variant_ids=[v.id for v in rows(session.current)], full_verification=True)
    assert {job['variant']['name']: job['frames'] for job in batch.summary()['jobs']} == {
        'Master': 240, 'Proxy': 240, 'Portrait': 240, 'Loop': 240, 'Stills': 216}
    store.enqueue(batch)
    # Changing the timeline after approval must not alter any of the five jobs.
    session.commit(replace(session.current, timings=()))
    reopened = QueueStore(store.root)
    logs = []
    result = reopened.run(FFmpegRunner(), log=logs.append)
    assert result['success'], (result, logs)
    jobs = {row['name']: row for row in QueueStore(store.root).inspect()['jobs']}
    assert all(row['state'] == 'completed' and len(row['completed']) == 1 for row in jobs.values())
    assert jobs['Proxy']['dependencies'] == [jobs['Master']['id']]
    paths = {name: Path(row['completed'][0]['path']) for name, row in jobs.items()}
    assert set(map(str, paths.values())) == set(result['completed'])
    assert paths['Master'].stem == paths['Proxy'].stem
    for name, size in [('Master', (128, 64)), ('Proxy', (64, 32))]:
        video, track = inspect_video(paths[name])['streams']
        assert (video['width'], video['height']) == size
        assert (video['frames'], video['avg_rate']) == (240, '24/1')
        assert video['timecode'] == track['timecode'] == '01:00:00:00'
    for name, size in [('Stills', (128, 64)), ('Loop', (36, 64))]:
        manifest = json.loads((paths[name] / 'manifest.json').read_text())
        clip, = manifest['clips']
        assert (clip['width'], clip['height']) == size
        with (paths[name] / 'frames.csv').open() as stream:
            indices = [int(row['source_index']) for row in csv.DictReader(stream)]
        if name == 'Stills':
            assert indices == [*range(48), *range(72, 240)] and manifest['files'] == 216
        else:
            assert indices == [clock.source_index(i) for i in range(240)] and manifest['files'] == 1
            animation = paths[name] / clip['pattern']
    frames = _rgb16(paths['Portrait'])
    stride = 36 * 64 * 6
    assert frames == _rgb16(animation) and len(frames) == 240 * stride
    assert frames[:stride] != frames[-stride:]
    assert frames[-49 * stride:] == frames[-stride:] * 49
    assert not list(tmp_path.rglob('.ptm-job-*'))
