"""Opt-in Phase 6 camera workflow. Run the sample, then the long case in separate guarded scopes.

The GUI saves and renders the whole edit. The CLI and the stdio MCP service reopen that
file and return output pixels for selected ticks. Only anonymous counts enter parity.json.
Use the isolated Wayland harness with PTM_REAL_PHOTOS mounted read-only and CPU processing.
"""
import base64
from dataclasses import replace
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import anyio
from mcp import Client, StdioServerParameters
from mcp.types import ImageContent
import pytest

from benchmarks.engine.camera_guard import camera_sequence
from timelapse_maker.engine import TimingMap
from timelapse_maker.project import load_project

sys.path.insert(0, str(Path(__file__).parent))
from live_workflow import cancel, pump, settle, shoot, start, wait_preview  # noqa: E402


WIDTH, HEIGHT, FPS = 320, 180, 24
REGION = [0, 0, WIDTH, HEIGHT]
REPO = Path(__file__).resolve().parents[2]
INSTALLED = bool(os.environ.get('PTM_INSTALLED_CHECK'))
COMMAND = ['/app/bin/timelapse-maker'] if INSTALLED else [sys.executable, '-m', 'timelapse_maker']


def _inventory(originals):
    results = []
    for path in originals.frames:
        info = path.stat()
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').digest()
        results.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, digest))
    return results


def _hashes(path):
    """Keep FFmpeg's per-frame hashes in memory. Never buffer the whole uncompressed movie."""
    completed = subprocess.run([
        'ffmpeg', '-v', 'error', '-nostdin', '-xerror', '-threads', '1', '-filter_threads', '1',
        '-i', str(path), '-map', '0:v:0', '-fps_mode', 'passthrough', '-threads', '1',
        '-pix_fmt', 'rgb48le', '-f', 'framehash', '-hash', 'sha256', 'pipe:1',
    ], capture_output=True, text=True, timeout=60)
    assert completed.returncode == 0, 'Independent RGB16 decode failed'
    hashes = []
    for line in completed.stdout.splitlines():
        if line.startswith('#'):
            continue
        _, _, _, _, size, digest = line.split(',')
        assert int(size) == WIDTH * HEIGHT * 6 and len(digest.strip()) == 64
        hashes.append(digest.strip())
    return hashes


def _movie(path, timing, cut, middle):
    probe = subprocess.run([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
        'stream=codec_name,pix_fmt,width,height,avg_frame_rate,time_base:packet=pts',
        '-of', 'json', str(path),
    ], capture_output=True, text=True, timeout=20)
    assert probe.returncode == 0, 'Cannot inspect exported movie'
    report = json.loads(probe.stdout)
    video, = report['streams']
    assert video['codec_name'] == 'ffv1' and video['pix_fmt'] == 'gbrp16le'
    assert (video['width'], video['height']) == (WIDTH, HEIGHT) and Fraction(video['avg_frame_rate']) == FPS
    base = Fraction(video['time_base'])
    pts = [int(p['pts']) for p in report['packets']]
    assert len(pts) == timing.output_frames and pts[0] == 0
    assert all(a < b for a, b in zip(pts, pts[1:]))
    assert all(abs(tick * base - Fraction(i, FPS)) <= base / 2 for i, tick in enumerate(pts))
    frames = _hashes(path)
    assert len(frames) == timing.output_frames
    assert frames[cut - 1] == frames[cut - 2] and frames[cut] == frames[cut + 1]
    assert frames[cut - 1] != frames[cut]
    assert frames[middle] not in (frames[middle - 1], frames[middle + 1])
    assert len(set(frames[timing.moving_frames - 1:])) == 1
    return frames


def _check_still(metadata, image, position, frames):
    tick = position['output_frame']
    assert metadata['timeline_position'] == position
    assert metadata['source_index'] == position['source_index'] and metadata['output_frame'] == tick
    assert (metadata['source_width'], metadata['source_height']) == (4592, 2584)
    assert (metadata['width'], metadata['height'], metadata['bit_depth']) == (WIDTH, HEIGHT, 16)
    assert metadata['sampling'] == 'output-pixels' and metadata['region'] == REGION
    assert image.stat().st_size == metadata['bytes']
    matches = _hashes(image) == [frames[tick]]
    assert matches, f'RGB16 output pixels differ at tick {tick}'


def _cli(saved, env, positions, frames):
    for position in positions:
        tick = position['output_frame']
        image = saved.parent / f'cli-{tick}.png'
        result = subprocess.run([
            *COMMAND, 'frame-preview', str(saved), '--timeline',
            '--output-frame', str(tick), '--region', *map(str, REGION), '--output', str(image),
            '--cache-dir', str(saved.parent / 'cli-cache'), '--json',
        ], cwd=saved.parent if INSTALLED else REPO, env=env, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, f'CLI preview failed at tick {tick}'
        _check_still(json.loads(result.stdout), image, position, frames)


async def _mcp(saved, env, positions, frames):
    server = StdioServerParameters(command=COMMAND[0], cwd=str(saved.parent if INSTALLED else REPO), env=env, args=[
        *COMMAND[1:], 'mcp', '--read-root', os.environ['PTM_REAL_PHOTOS'],
        '--write-root', str(saved.parent), '--cache-dir', str(saved.parent / 'mcp-cache')])
    async with Client(server, mode='auto', read_timeout_seconds=30) as client:
        async def call(tool, **params):
            reply = await client.call_tool(tool, params)
            assert not reply.is_error, f'MCP {tool} failed'
            return reply

        opened = (await call('project_open', path=str(saved))).structured_content
        for position in positions:
            tick = position['output_frame']
            job = (await call('frame_preview', session_id=opened['session_id'], expected_revision=opened['revision'],
                              output_frame=tick, timeline=True, region=REGION)).structured_content
            with anyio.fail_after(30):
                while True:
                    reply = await call('job_status', job_id=job['id'])
                    state = reply.structured_content
                    if state['state'] != 'running':
                        break
                    await anyio.sleep(.03)
            assert state['state'] == 'succeeded', f'MCP preview failed at tick {tick}'
            payload, = [part for part in reply.content if isinstance(part, ImageContent)]
            assert payload.mime_type == 'image/png'
            image = saved.parent / f'mcp-{tick}.png'
            image.write_bytes(base64.b64decode(payload.data, validate=True))
            await anyio.to_thread.run_sync(_check_still, state['result'], image, position, frames)


@pytest.mark.parametrize('count', [40, 2000], ids=['sample', 'long'])
def test_sequence_parity(tmp_path, monkeypatch, count):
    originals = camera_sequence(tmp_path, desktop=True, cpu_preview=True)
    monkeypatch.setenv('TIMELAPSE_HW_DECODE', '0')
    before = _inventory(originals)
    saved = tmp_path / 'take.tlmaker'
    output = tmp_path / 'export'
    output.mkdir()
    cut, moving, total = count // 2 - 10, count - 8, count - 2
    middle = total // 2
    ticks = [0, cut - 2, cut - 1, cut, cut + 1, middle - 1, middle, middle + 1, moving - 1, moving, total - 1]
    repairs = ((cut - 1, 'previous', cut - 2, cut - 2), (cut + 8, 'next', cut + 9, cut + 9),
               (middle + 8, 'blend', middle + 7, middle + 9))
    report = dict(photos=count, unique=min(115, count), input=[4592, 2584], output=[WIDTH, HEIGHT],
                  fps=FPS, cut_photos=8, held_frames=6, replacements=len(repairs), sample_ticks=ticks)
    try:
        with shoot(tmp_path, monkeypatch, count, 'exclusive') as (window, trace, _):
            window._select_edit_tool('crop')
            window._scrub_fill()
            assert pump(lambda: bool(window._scrub_cache) and window._scrub_cache.ready(window.active_ref, 0, 1), 45)
            seek = window.timeline_editor.seek
            for tick in (1, 0):
                first = len(trace.events)
                assert trace.measure('cache', lambda: seek(tick), tick, 'crop', timeout=8)
                assert any(row[1] == '_show_scrub_frame' for row in trace.events[first:])
                assert not any(row[1] == 'decode' and row[2] == (0, tick) for row in trace.events[first:])
            report['cached_seeks'] = 2
            window.output_entry.set_text(str(output))
            window._set_timing_settings(replace(window._settings(), input_fps=FPS, output_fps=FPS,
                codec_id='ffv1_mkv', scale='custom', custom_width=WIDTH, custom_height=HEIGHT, lens_profile=None,
                trim_cuts=((cut, cut + 8),), gap_repairs=repairs, hold_seconds=.25))
            wait_preview(window)
            writes = []
            window._write_project(saved, completion=lambda result, error: writes.append(error))
            assert pump(lambda: bool(writes), 30) and writes == [None]
            project = load_project(saved)
            settings = project.settings_for(window.active_ref)
            assert settings.gap_repairs == repairs and settings.trim_cuts == ((cut, cut + 8),)
            timing = TimingMap(settings, count)
            assert (timing.moving_frames, timing.output_frames, timing.hold_frames) == (moving, total, 6)
            positions = []
            for tick in ticks:
                expected = min(count - 1, tick + (8 if tick >= cut else 0))
                assert trace.measure('identity', lambda: seek(tick), tick, 'crop', timeout=10)
                position = window.timeline_editor.timeline.locate(tick)
                assert position.source_index == timing.source_index(tick) == expected
                assert position.local_frame == tick and position.hold == (tick >= moving)
                assert window._shown_path == window._preview_frames[expected]
                positions.append(dict(output_frame=tick, output_frames=total, clip_id=position.span.clip_id,
                                      local_frame=tick, source_index=expected, hold=position.hold))
            report['gui_frame_identities'] = len(positions)
            window.tabs['Export'].set_active(True)
            settle()
            report['cancel_ms'] = round(cancel(window, trace, start(window, 'exclusive')), 2)
            assert not list(output.iterdir()) and not list(tmp_path.rglob('.ptm-job-*'))
            started = time.monotonic()
            result = start(window, 'exclusive')
            assert pump(lambda: bool(result), 660), 'GUI export did not finish in time'
            (summary, error), = result
            assert error is None and summary['success'] and not summary['cancelled']
            assert not window._playing and not window._rendering and window.play_button.is_sensitive()
            movie, = map(Path, summary['completed'])
            assert movie.parent == output and movie.suffix == '.mkv'
            report['render_seconds'] = round(time.monotonic() - started, 2)
        saved_bytes = saved.read_bytes()
        frames = _movie(movie, timing, cut, middle)
        report['decoded_rgb16_frames'] = report['timestamps_checked'] = len(frames)
        report['rgb16_sha256'] = hashlib.sha256(bytes.fromhex(''.join(frames))).hexdigest()
        env = {key: value for key, value in os.environ.items()
               if key.startswith(('TIMELAPSE_', 'XDG_')) or key in {
                   'PTM_TEST_RENDERER', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'PATH', 'DBUS_SESSION_BUS_ADDRESS',
                   'GSETTINGS_BACKEND', 'GSETTINGS_SCHEMA_DIR'}}
        env.pop('TIMELAPSE_GUI_SOCKET', None)
        if INSTALLED:
            env.pop('PYTHONPATH', None)
        _cli(saved, env, positions, frames)
        report['cli_pixel_matches'] = len(positions)
        anyio.run(_mcp, saved, env, positions, frames)
        report['mcp_pixel_matches'] = len(positions)
        assert saved_bytes == saved.read_bytes() and not list(tmp_path.rglob('.ptm-job-*'))
    finally:
        report['unchanged_originals'] = _inventory(originals) == before
        (tmp_path / 'parity.json').write_text(json.dumps(report, indent=2) + '\n')
        assert report['unchanged_originals']
