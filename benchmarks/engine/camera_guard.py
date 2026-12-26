"""Admission checks for the 115-photo fixture, in addition to the outer workload monitor."""
import os
from pathlib import Path
from shutil import disk_usage

import pytest

from timelapse_maker._storage import OUTPUT_RESERVE_BYTES
from timelapse_maker.engine import find_sequences
from timelapse_maker.resources import MIB, read_memory


def _read_only(path):
    return bool(os.statvfs(path).f_flag & os.ST_RDONLY)


def camera_sequence(tmp_path, *, desktop=False, cpu_preview=False):
    """Return the read-only camera take before any links, settings writes or media jobs."""
    photos = os.environ.get('PTM_REAL_PHOTOS')
    renderer = os.environ.get('PTM_TEST_RENDERER')
    if not photos or not renderer:
        pytest.skip('Requires the guarded read-only camera fixture and native worker')
    memory = read_memory()
    if not (memory.contained and memory.cgroup_high and
            0 < memory.cgroup_high <= 1280 * MIB and memory.cgroup_high <= memory.cgroup_max <= 2048 * MIB):
        raise RuntimeError('Camera checks require the guarded cgroup with memory.high ≤ 1280 MiB, '
                           'memory.max ≤ 2048 MiB, no swap and group OOM containment.')
    if disk_usage(tmp_path).free < OUTPUT_RESERVE_BYTES:
        raise RuntimeError('Camera checks require 5 GiB free in the isolated scratch area.')
    if (os.environ.get('TIMELAPSE_RENDERER') != renderer or not Path(renderer).is_file()
            or not os.access(renderer, os.X_OK)):
        raise RuntimeError('Select the same executable native worker for the camera harness and application.')
    if os.environ.get('TIMELAPSE_BACKEND') != 'cpu':
        raise RuntimeError('Camera checks require CPU processing.')
    if os.environ.get('GSETTINGS_BACKEND') != 'keyfile' or desktop and os.environ.get('GDK_BACKEND') != 'wayland':
        raise RuntimeError('Use isolated keyfile settings and Wayland for desktop camera checks.')
    if cpu_preview and os.environ.get('TIMELAPSE_PREVIEW_BACKEND') != 'cpu':
        raise RuntimeError('Sequence parity requires CPU previews.')

    root = Path(photos).resolve()
    if not root.is_dir() or not _read_only(root) or Path(tmp_path).resolve().is_relative_to(root):
        raise RuntimeError('Mount camera originals read-only and use separate scratch storage.')
    shoot = next((s for s in find_sequences(root) if s.frame_count == 115), None)
    if shoot is None:
        raise RuntimeError('The read-only fixture needs a 115-photo camera sequence.')
    identities = set()
    for frame in shoot.frames:
        if not frame.resolve().is_relative_to(root) or not _read_only(frame):
            raise RuntimeError('Every camera frame must stay inside the read-only mount.')
        info = frame.stat()
        identities.add((info.st_dev, info.st_ino))
    if len(identities) != shoot.frame_count:
        raise RuntimeError('The camera fixture requires 115 distinct originals.')
    return shoot
