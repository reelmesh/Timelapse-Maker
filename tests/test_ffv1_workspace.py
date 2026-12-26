"""Opt-in CPU qualification for the packaged FFV1 v3 encoder at camera resolution."""
import hashlib
import os
from pathlib import Path
from shutil import disk_usage
import struct
import subprocess
import zlib

import pytest

from test_metadata import chunk
from timelapse_maker._storage import OUTPUT_RESERVE_BYTES
from timelapse_maker.engine import RenderSettings, find_sequences
from timelapse_maker.native import native_command
from timelapse_maker.resources import MIB, read_memory
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.video_inspect import verify_video


WIDTH, HEIGHT = 4592, 2584


def _write_source(path, index):
    """Hash the original RGB48BE rows as we write PNG. No full-size image buffer."""
    digest = hashlib.sha256()
    compressor = zlib.compressobj(1)
    with path.open('xb') as stream:
        stream.write(b'\x89PNG\r\n\x1a\n')
        stream.write(chunk(b'IHDR', struct.pack('>IIBBBBB', WIDTH, HEIGHT, 16, 2, 0, 0, 0)))
        stream.write(chunk(b'sRGB', b'\0'))
        for y in range(HEIGHT):
            # Vary low bits independently across all channels, rows and both frames.
            tile = b''.join(struct.pack('>HHH', (x * 509 + y * 31 + index * 257) & 65535,
                                       (65535 - x * 83 - y * 211 - index * 17) & 65535,
                                       (x * 571 + y * 13 + index * 4097) & 65535) for x in range(128))
            row = (tile * ((WIDTH + 127) // 128))[:WIDTH * 6]
            digest.update(row)
            if block := compressor.compress(b'\0' + row):
                stream.write(chunk(b'IDAT', block))
        stream.write(chunk(b'IDAT', compressor.flush()))
        stream.write(chunk(b'IEND', b''))
    return digest.hexdigest()


@pytest.mark.skipif(os.environ.get('PTM_TEST_FFV1_WORKSPACE') != '1',
                    reason='Requires the guarded full-resolution FFV1 qualification')
def test_ffv1_v3_two_camera_sized_rgb16_frames(tmp_path):
    memory = read_memory()
    if not (memory.contained and memory.cgroup_high == 1280 * MIB and memory.cgroup_max == 2048 * MIB):
        pytest.fail('Use the guarded 1280/2048 MiB cgroup with no swap and group OOM containment.')
    renderer = os.environ.get('PTM_TEST_RENDERER')
    if (not renderer or not Path(renderer).is_file() or not os.access(renderer, os.X_OK)
            or os.environ.get('TIMELAPSE_RENDERER') != renderer or os.environ.get('TIMELAPSE_BACKEND') != 'cpu'
            or os.environ.get('TIMELAPSE_MEMORY_MIB') != '2048'):
        pytest.fail('Use the matching native CPU renderer and 2048 MiB worker budget.')
    if disk_usage(tmp_path).free < OUTPUT_RESERVE_BYTES:
        pytest.fail('Keep 5 GiB free in the isolated scratch area.')

    photos = tmp_path / 'photos'
    photos.mkdir()
    expected = [_write_source(photos / f'A{i + 1:04d}.png', i) for i in range(2)]
    assert expected[0] != expected[1]
    sequence, = find_sequences(photos)
    settings = RenderSettings(codec_id='ffv1_mkv')
    output = tmp_path / 'archive.mkv'
    command = native_command(sequence, settings, output, [])
    assert command[command.index('--backend') + 1] == 'cpu'
    options = {command[i + 1]: command[i + 2] for i, flag in enumerate(command) if flag == '--option'}
    assert options == {'level': '3', 'coder': '1', 'context': '1', 'slicecrc': '1'}
    logs = []
    assert FFmpegRunner().run(command, 2, on_log=logs.append) == 0, logs[-8:]
    assert not list(tmp_path.glob('.ptm-job-*'))
    verify_video(output, settings, WIDTH, HEIGHT, 2, full=True, timeout=90,
                 expected_tags={'color_transfer': 'iec61966-2-1', 'color_primaries': 'bt709', 'color_space': 'gbr'})

    # Independent decoder. Only the two packed RGB frame hashes cross the pipe.
    decoded = subprocess.run([
        'ffmpeg', '-v', 'error', '-nostdin', '-xerror', '-threads', '1', '-filter_threads', '1',
        '-i', str(output), '-map', '0:v:0', '-fps_mode', 'passthrough', '-threads', '1',
        '-pix_fmt', 'rgb48be', '-f', 'framehash', '-hash', 'sha256', 'pipe:1',
    ], capture_output=True, text=True, timeout=90)
    assert decoded.returncode == 0, decoded.stderr
    actual = []
    for line in decoded.stdout.splitlines():
        if not line.startswith('#'):
            _, _, _, _, size, digest = line.split(',')
            assert int(size) == WIDTH * HEIGHT * 6
            actual.append(digest.strip())
    assert actual == expected
