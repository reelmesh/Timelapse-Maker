"""Opt-in CPU qualification of one frozen edit across six resource profiles and Automatic.

Run in the existing guarded CPU scope. No saved preferences, driver selections or process limits change.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

import pytest

from timelapse_maker import hardware, preferences, resources
from timelapse_maker._storage import OUTPUT_RESERVE_BYTES
from timelapse_maker.engine import RenderSettings, TimingMap, find_sequences
from timelapse_maker.project import Project, SequenceRef
from timelapse_maker.rendering import render_project
from timelapse_maker.runner import FFmpegRunner


PROFILES = ('balanced', 'max', 'low-power', 'interactive', 'rendering', 'custom', 'auto')
SOURCE_IDS = [0, 2, 3, 4, 5, 5]
STAGES = ('stage_thread_limit', 'analysis_decode_workers', 'denoise_threads', 'geometry_threads', 'encoder_threads')


def _guard(root):
    memory = resources.read_memory()
    mib = resources.MIB
    if not (memory.contained and memory.cgroup_high and
            0 < memory.cgroup_high <= 1280 * mib and memory.cgroup_high <= memory.cgroup_max <= 2048 * mib):
        raise RuntimeError('Use the guarded 1280/2048 MiB scope with no swap and group OOM containment.')
    renderer = os.environ['PTM_TEST_RENDERER']
    if not (os.environ.get('TIMELAPSE_RENDERER') == renderer and Path(renderer).is_file()
            and os.access(renderer, os.X_OK) and os.environ.get('TIMELAPSE_BACKEND') == 'cpu'
            and os.environ.get('TIMELAPSE_PREVIEW_BACKEND') == 'cpu' and os.environ.get('GSETTINGS_BACKEND') == 'keyfile'
            and 64 <= int(os.environ.get('TIMELAPSE_MEMORY_MIB', '0')) <= memory.cgroup_max // mib):
        raise RuntimeError('Use the same guarded CPU worker and isolated keyfile settings for every profile.')
    if resources.on_battery() or not resources.finished_window_fits(memory, resources.budgets(memory), (160, 96)):
        raise RuntimeError('Profile qualification requires mains power and available memory headroom.')
    if shutil.disk_usage(root).free < OUTPUT_RESERVE_BYTES + 64 * mib:
        raise RuntimeError('Retain the export reserve and 64 MiB of temporary storage.')
    return memory


def _shoot(root):
    # Moving colour ramps and a moving highlight, encoded once for every tested profile.
    pixels = bytes(channel for t in range(6) for y in range(96) for x in range(160)
                   for channel in ((x + 13*t) % 224, (2*y + 7*t) % 224, 240 if abs(x - 24*t) < 8 else 32))
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-threads', '1', '-filter_threads', '1',
                    '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-video_size', '160x96', '-i', 'pipe:0',
                    '-frames:v', '6', '-c:v', 'mjpeg', '-pix_fmt', 'yuvj444p', '-q:v', '2', '-threads', '1',
                    '-start_number', '0', str(root / 'take%04d.jpg')], input=pixels, check=True, timeout=30)
    take, = find_sequences(root)
    assert take.frame_count == 6
    return take


class _MeasuredRunner(FFmpegRunner):
    """Observe actual launches and native stage limits without substituting a worker."""
    def __init__(self, active):
        super().__init__()
        self.active, self.passes = active, {}

    def run(self, command, total_frames=None, on_progress=None, on_log=None):
        stage = ('check' if '--preflight' in command else
                 'analysis' if '--analyze-luminance' in command else 'render')
        assert stage not in self.passes and '--ptm-native=1' in command and '--hw-decode' not in command
        assert command[command.index('--backend') + 1] == 'cpu'
        ram = int(command[command.index('--memory-mib') + 1])
        vram = int(command[command.index('--vram-mib') + 1])
        assert ram == int(os.environ['TIMELAPSE_MEMORY_MIB'])
        assert vram >= 1 and (not self.active.vram_mib or vram <= self.active.vram_mib)
        messages = []
        def capture(message):
            messages.append(message)
            if on_log:
                on_log(message)
        code = super().run(command, total_frames, on_progress, capture)
        assert code == 0, (self.active.name, stage, code)
        arguments = self.process.args
        priority = [tool for tool in ('ionice', 'nice') if tool in arguments]
        assert priority == [tool for tool in ('ionice', 'nice') if self.active.lower_priority and shutil.which(tool)]
        text = '\n'.join(messages)
        limit = resources.worker_threads(self.active)
        measured = {}
        for key in STAGES:
            samples = [int(value) for value in re.findall(rf'\b{key}=(\d+)\b', text)]
            if samples:
                assert min(samples) >= 1 and max(samples) <= limit
                measured[key] = max(samples)
        assert measured['stage_thread_limit'] == limit
        if stage == 'analysis':
            assert measured['analysis_decode_workers'] == min(2, limit)
        elif stage == 'render':
            assert all(key in measured for key in STAGES[2:])
        self.passes[stage] = dict(ram_mib=ram, vram_limit_mib=vram, priority_tools=priority, **measured)
        return code


def _decoded(movie):
    # Compare all decoded RGB16 samples, independent of container metadata and compression choices.
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-nostdin', '-xerror', '-threads', '1',
            '-filter_threads', '1', '-i', str(movie), '-map', '0:v:0', '-fps_mode', 'passthrough',
            '-frames:v', '7', '-threads', '1', '-pix_fmt', 'rgb48le', '-f', 'rawvideo', '-'], timeout=30)
    stride = 128 * 80 * 6
    assert len(raw) == stride * len(SOURCE_IDS) and raw[::2] != raw[1::2]
    frames = [raw[i:i+stride] for i in range(0, len(raw), stride)]
    assert len(set(frames[:-1])) == 5 and frames[-2] == frames[-1]
    return raw


@pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='Requires the guarded CPU qualification runner')
def test_cpu_profiles_preserve_the_frozen_edit(tmp_path):
    _guard(tmp_path)
    assert set(resources.PROFILE_LABELS) == set(PROFILES)
    assert preferences.DEFAULTS['resource-profile'] == 'balanced'
    # Exercise fallback policy without attempting a GPU job or changing the machine's power state.
    fallback = hardware.choose((), hardware.Probe(False, 'No accelerator in fixture'), contained=True)
    assert fallback.compute == 'cpu' and fallback.reasons
    battery = resources.profile({'resource-profile': 'auto'}, battery=True)
    assert battery.name == 'low-power' and not battery.background
    results = {}
    with TemporaryDirectory(prefix='profiles-', dir=tmp_path) as directory:
        root = Path(directory)
        take = _shoot(root)
        settings = RenderSettings(codec_id='ffv1_mkv', trim_cuts=((1, 2),), hold_seconds=1 / 24,
                                  crop_enabled=True, crop_x=16, crop_y=8, crop_width=128, crop_height=80,
                                  deflicker_enabled=True, deflicker_window=3, denoise_enabled=True,
                                  transform_enabled=True, transform_rotation=1.5)
        project = Project(settings=settings, selected_sequences=(SequenceRef.of(take),))
        clock = TimingMap(settings, take.frame_count)
        assert [clock.source_index(i) for i in range(clock.output_frames)] == SOURCE_IDS
        reference = None
        for name in PROFILES:
            memory = _guard(root)
            patch = {'resource-profile': name, 'processing-backend': 'cpu'}
            if name == 'custom':
                # The lowest valid user RAM setting is still above this scope's stricter 2 GiB cap.
                patch.update({'worker-threads': 1, 'worker-priority': 'low',
                              'worker-memory-mib': resources.WORKER_FLOOR_MIB, 'worker-vram-mib': 1})
            with preferences.use_runtime_preferences(patch):
                active = resources.profile()
                assert active.name == ('balanced' if name == 'auto' else name)
                base, limits = resources.budgets(memory), resources.budgets(memory, active)
                assert limits.reserve == base.reserve and limits.ceiling == base.ceiling
                assert limits.frame_cache <= base.frame_cache and limits.worker_mib <= base.worker_mib
                assert 1 <= resources.worker_threads(active) <= min(resources.MAX_THREADS, len(os.sched_getaffinity(0)))
                assert resources.background_reason() == (None if active.background else 'profile')
                runner = _MeasuredRunner(active)
                result = render_project(project, [take], root / name, runner, root / 'scratch',
                                        name_template='{sequence}', full_verification=True)
                assert result.success and not result.unchecked, (name, result.message)
                assert list(runner.passes) == ['check', 'analysis', 'render']
                movie, = result.completed
                decoded = _decoded(movie)
                if reference is None:
                    reference = decoded
                assert decoded == reference, name
                results[name] = dict(effective=active.name, background=active.background,
                                     frame_cache_bytes=limits.frame_cache, passes=runner.passes,
                                     decoded_rgb48_sha256=hashlib.sha256(decoded).hexdigest())
    report = dict(backend='cpu', codec='ffv1', raster=[128, 80], rate='24/1', sources=SOURCE_IDS,
                  simulated_battery_auto=battery.name, simulated_no_device=fallback.compute, profiles=results)
    (tmp_path / 'profiles.json').write_text(json.dumps(report, indent=2))
