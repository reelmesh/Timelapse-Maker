"""Sequential native combined export; one encoder, no intermediate video files."""
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
import os
import shutil
import struct
import tempfile

from .engine import CODECS, TimingMap, _safe_slug, trimmed_sequence
from .native import native_command
from .project import SequenceRef
from .runner import _filter_files
from .deflicker import HEADER, GAIN, ExposureSession, _signature, with_exposure
from .playback import DECODE_LOCK

PLAN_LIMIT = 64 * 1024**2
CURVE_LIMIT = 5 * 1024**3


def combined_path(project, directory):
    settings = project.settings
    name = _safe_slug(settings.output_basename or Path(project.input_folder).name or 'timelapse')
    return Path(directory) / f'{name}_combined_{settings.codec_id}_{settings.output_fps:g}fps{CODECS[settings.codec_id].extension}'


def render_combined(project, sequences, directory, runner, cache_root, *, status=None, log=None):
    ordered = project.ordered_sequences(sequences)
    if not 1 <= len(ordered) <= 10000:
        raise ValueError('Combined export requires 1–10,000 selected sequences.')
    total_output = sum(TimingMap(project.settings_for(SequenceRef.of(seq)), seq.frame_count).output_frames for seq in ordered)
    if total_output > 10000000:
        raise ValueError('Combined export supports at most ten million output frames.')
    total_input = sum(TimingMap(project.settings_for(SequenceRef.of(seq)), seq.frame_count).trimmed_count for seq in ordered)
    destination = combined_path(project, directory)
    destination.parent.mkdir(parents=True, exist_ok=True)
    root = Path(cache_root); root.mkdir(parents=True, exist_ok=True)
    def check_cancel():
        if runner._cancelled.is_set(): raise ValueError('Combined export cancelled.')
    def report(phase, name, frame=0, total=None):
        if status: status(phase, name, frame, total)
    first = native_command(ordered[0], replace(project.settings_for(SequenceRef.of(ordered[0])), deflicker_enabled=False), destination, [])
    if not first: raise ValueError('Combined export requires the native renderer.')
    keys = ('--backend', '--memory-mib', '--vram-mib', '--gpu-dir', '--output', '--temporary', '--overwrite')
    common = {key: first[first.index(key)+1] for key in keys}
    with tempfile.TemporaryDirectory(prefix='combined-', dir=root) as scratch:
        manifest = Path(scratch)/'clips.ptm'
        command = [first[0], '--combined', str(manifest), '--ptm-native=1']
        for key, value in common.items(): command.extend((key, value))
        curves, signatures = {}, []
        def write_plan(stack):
            plan_bytes = 0
            with manifest.open('wb') as output:
                output.write(b'PTMCMB01')
                for index, seq in enumerate(ordered):
                    check_cancel()
                    settings = project.settings_for(SequenceRef.of(seq))
                    clip = native_command(seq, replace(settings, deflicker_enabled=False), destination, [])
                    for key, value in common.items(): clip[clip.index(key)+1] = value
                    if index in curves: clip = with_exposure(clip, curves[index])
                    plan_bytes += sum(len(os.fsencode(arg))+1 for arg in clip)
                    if plan_bytes > PLAN_LIMIT: raise ValueError('Combined processing plan exceeds 64 MiB.')
                    clip = stack.enter_context(_filter_files(clip))
                    payload = b''.join(os.fsencode(arg)+b'\0' for arg in clip[1:])
                    if len(payload)>65536 or len(clip)>128 or any(not arg or '\0' in arg for arg in clip[1:]):
                        raise ValueError('Combined clip exceeds the native argument limit.')
                    output.write(struct.pack('<I',len(payload))); output.write(payload)
        # Validate every clip's output contract before any expensive correction pass.
        with ExitStack() as graphs:
            write_plan(graphs)
            report('Checking', destination.name)
            with DECODE_LOCK:
                code = runner.run([*command, '--preflight', '1'], on_log=log)
            if code: return code
        curve_bytes = 0
        for index, seq in enumerate(ordered):
            check_cancel()
            settings = project.settings_for(SequenceRef.of(seq))
            if not settings.deflicker_enabled or not settings.deflicker_strength: continue
            expected = HEADER.size + TimingMap(settings,seq.frame_count).trimmed_count*GAIN.size
            if curve_bytes + expected > CURVE_LIMIT or shutil.disk_usage(root).free < CURVE_LIMIT + expected:
                raise ValueError('Insufficient bounded scratch space for combined Deflicker curves (5 GiB budget/reserve).')
            exposure = ExposureSession()
            try:
                report('Analyzing', seq.frames[0].stem)
                exposure.prepare(seq,settings,root,runner,lambda frame,total:report('Analyzing',seq.frames[0].stem,frame,total))
                exposure.verify(runner)
                path = Path(scratch)/f'curve-{index}.ptm'
                shutil.copyfile(exposure.curve,path)
                curve_bytes += path.stat().st_size
                if curve_bytes > CURVE_LIMIT: raise ValueError('Combined correction curves exceed the 5 GiB scratch budget.')
                curves[index] = path
                signatures.append((seq,settings,exposure.analysis.source_signature))
            finally:
                exposure.close()
        for source, settings, signature in signatures:
            if _signature(trimmed_sequence(source,settings),runner._cancelled.is_set) != signature:
                raise ValueError('Source files changed after combined analysis; rescan before exporting.')
        with ExitStack() as graphs:
            write_plan(graphs)
            report('Rendering',destination.name)
            with DECODE_LOCK:
                return runner.run(command,total_input,lambda frame,total:report('Rendering',destination.name,frame,total),log)
