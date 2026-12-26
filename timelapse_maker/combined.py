"""Sequential native combined export; one encoder, no intermediate video files."""
from contextlib import ExitStack
from pathlib import Path
import os
import json
import shutil
import struct

from .preferences import freeze_runtime_preferences
from ._scratch import scratch_directory
from ._storage import OUTPUT_RESERVE_BYTES, check_output_storage
from .engine import CODECS, TimingMap, _safe_slug, trimmed_sequence
from .native import analysis_free, exposure_correcting, native_command, stabilize_active, validate_export_backend
from .stabilize import StabilizeSession
from .project import SequenceRef
from .runner import _filter_files
from .deflicker import HEADER, GAIN3, ExposureSession, _signature, with_exposure
from .playback import DECODE_LOCK

PLAN_LIMIT = 64 * 1024**2
CURVE_LIMIT = 5 * 1024**3
COMMENT_LIMIT = 65535


def delivery_comment(project, sequences):
    """Bounded workflow provenance without source paths or private camera metadata."""
    from . import APP_NAME, VERSION
    settings = project.settings_for(SequenceRef.of(sequences[0])) if sequences else project.settings
    if settings.metadata_mode == "none":
        return ""
    if settings.metadata_mode == "custom":
        return settings.metadata_comment
    def compact(data):
        return json.dumps(data, ensure_ascii=True, separators=(',', ':'))

    clips = []
    workflow = dict(application=APP_NAME, version=VERSION,
                    mode='combined' if project.combine_sequences else 'separate',
                    sequence_count=len(sequences), omitted_sequences=len(sequences), clips=clips)
    remaining = COMMENT_LIMIT - len(compact(workflow))
    for sequence in sequences[:32]:
        settings = project.settings_for(SequenceRef.of(sequence))
        timing = TimingMap(settings, sequence.frame_count)
        clip = dict(name=sequence.frames[0].stem[:128], source_frames=sequence.frame_count,
            trim=[settings.trim_start, timing.last_source], cuts=settings.trim_cuts, output_frames=timing.output_frames,
            input_fps=settings.input_fps, output_fps=settings.output_fps, hold_seconds=settings.hold_seconds,
            speed=settings.retime_speed if settings.retime_enabled else 1,
            crop=[settings.crop_x, settings.crop_y, settings.crop_width, settings.crop_height] if settings.crop_enabled else None,
            effects=[name for name, enabled in (
                ('lens', settings.lens_profile is not None or settings.lens_manual_enabled),
                ('crop', settings.crop_enabled), ('straighten', settings.straighten_enabled), ('transform', settings.transform_enabled),
                ('pan_zoom', settings.pan_zoom_enabled), ('warp', settings.warp_enabled),
                ('retime', settings.retime_enabled), ('deflicker', settings.deflicker_enabled),
                ('exposure_ramp', settings.ramp_enabled), ('color_drift', settings.color_drift_enabled),
                ('spots', settings.spots_enabled), ('stabilize', settings.stabilize_enabled),
                ('denoise', settings.denoise_enabled)) if enabled])
        clip['effects'].extend(key for key, _, strength in settings.temporal_effects if strength)
        if settings.gap_repairs:
            from .temporal import active_repairs
            clip['replacements'] = len(active_repairs(timing))
        if settings.rate:
            clip['rate'] = settings.rate
        if settings.timecode:
            clip['timecode'] = settings.timecode
        # ASCII JSON has at least six bytes per cut including a separator.
        # Bound the metadata copy independently of the complete processing plan.
        available = remaining - bool(clips)
        if clip['cuts'] and (len(clip['cuts']) * 6 > available or len(compact(clip)) > available):
            clip['omitted_cuts'] = len(clip['cuts'])
            clip['cuts'] = ()
        size = len(compact(clip))
        if size > available:
            break
        clips.append(clip)
        remaining = available - size
    workflow['omitted_sequences'] -= len(clips)
    return compact(workflow)


def combined_path(project, directory, name_template=None):
    """One master file named by the prefix (or "Combined"); LEGACY_TEMPLATE keeps the old name."""
    from .naming import LEGACY_TEMPLATE, resolve_template, _render
    settings = project.settings
    if resolve_template(name_template) != LEGACY_TEMPLATE:
        return Path(directory) / f"{_render('{prefix}', {'prefix': settings.output_basename}, 'Combined')}{CODECS[settings.codec_id].extension}"
    name = _safe_slug(settings.output_basename or Path(project.input_folder).name or 'timelapse')
    return Path(directory) / f'{name}_combined_{settings.codec_id}_{settings.output_fps:g}fps{CODECS[settings.codec_id].extension}'


@freeze_runtime_preferences
def render_combined(project, sequences, directory, runner, cache_root, *, status=None, log=None, overwrite=True,
                    validate_only=False, name_template=None, check_destination=None):
    if type(validate_only) is not bool:
        raise ValueError('Validation mode must be true or false.')
    if type(overwrite) is not bool:
        raise ValueError('Overwrite permission must be true or false.')
    ordered = project.ordered_sequences(sequences)
    if not 1 <= len(ordered) <= 10000:
        raise ValueError('Combined export requires 1–10,000 selected sequences.')
    backends = {validate_export_backend(project.settings_for(SequenceRef.of(sequence))) for sequence in ordered}
    total_output = sum(TimingMap(project.settings_for(SequenceRef.of(seq)), seq.frame_count).output_frames for seq in ordered)
    if total_output > 10000000:
        raise ValueError('Combined export supports at most ten million output frames.')
    # Native progress counts decoded frames: the contiguous In..Out slice, cut frames included.
    total_input = sum(trimmed_sequence(seq, project.settings_for(SequenceRef.of(seq))).frame_count for seq in ordered)
    destination = combined_path(project, directory, name_template)
    destination.parent.mkdir(parents=True, exist_ok=True)
    root = Path(cache_root); root.mkdir(parents=True, exist_ok=True)
    def check_cancel():
        if runner._cancelled.is_set(): raise ValueError('Combined export cancelled.')
    def report(phase, name, frame=0, total=None):
        if status: status(phase, name, frame, total)
    first = native_command(ordered[0], analysis_free(project.settings_for(SequenceRef.of(ordered[0]))),
                           destination, [], delivery_frames=total_output)
    if not first: raise ValueError('Combined export requires the native renderer.')
    keys = ('--backend', '--memory-mib', '--vram-mib', '--gpu-dir', '--output', '--temporary', '--overwrite', '--encoder')
    common = {key: first[first.index(key)+1] for key in keys}
    # Subject tracking requires CPU sampling even when the first clip is
    # untracked. The analysis-free command cannot discover this requirement.
    if 'cpu' in backends:
        common['--backend'] = 'cpu'
    common['--overwrite'] = '1' if overwrite else '0'
    with scratch_directory(root, 'combined-') as scratch:
        manifest = Path(scratch)/'clips.ptm'
        command = [first[0], '--combined', str(manifest), '--ptm-native=1']
        if comment := delivery_comment(project, ordered):
            command.extend(('--comment', comment))
        for key, value in common.items(): command.extend((key, value))
        curves, motions, signatures = {}, {}, []
        def write_plan(stack):
            plan_bytes = 0
            with manifest.open('wb') as output:
                output.write(b'PTMCMB01')
                for index, seq in enumerate(ordered):
                    check_cancel()
                    settings = project.settings_for(SequenceRef.of(seq))
                    clip = native_command(seq, analysis_free(settings, keep_stabilize=index in motions), destination, [],
                                          stabilize=motions.get(index), delivery_frames=total_output)
                    for key, value in common.items(): clip[clip.index(key)+1] = value
                    if index in curves: clip = with_exposure(clip, curves[index])
                    plan_bytes += sum(len(os.fsencode(arg))+1 for arg in clip)
                    if plan_bytes > PLAN_LIMIT: raise ValueError('Combined processing plan exceeds 64 MiB.')
                    clip = stack.enter_context(_filter_files(clip, root=scratch))
                    payload = b''.join(os.fsencode(arg)+b'\0' for arg in clip[1:])
                    if len(payload) > 65536:
                        raise ValueError(f'Clip {index + 1} still exceeds 64 KiB after moving its processing data '
                                         'to temporary files. Shorten paths or simplify the edit.')
                    if len(clip) > 128 or any(not arg or '\0' in arg for arg in clip[1:]):
                        raise ValueError(f'Clip {index + 1} requires at most 128 nonempty processing arguments.')
                    output.write(struct.pack('<I',len(payload))); output.write(payload)
        # Validate every clip's output contract before any expensive correction pass.
        with ExitStack() as graphs:
            write_plan(graphs)
            report('Checking', destination.name)
            with DECODE_LOCK:
                code = runner.run([*command, '--preflight', '1'], on_log=log)
            if code: return code
        check_cancel()
        if validate_only:
            return 0
        if check_destination:
            check_destination()
        check_output_storage(directory)
        curve_bytes = 0

        def reserve_curve(size):
            if curve_bytes + size > CURVE_LIMIT:
                raise ValueError('Combined correction curves exceed the 5 GiB scratch budget.')
            if shutil.disk_usage(root).free < OUTPUT_RESERVE_BYTES + size:
                raise ValueError('Combined correction curves need at least 5 GiB of free space after copying.')

        for index, seq in enumerate(ordered):
            check_cancel()
            settings = project.settings_for(SequenceRef.of(seq))
            if stabilize_active(settings):
                motion = StabilizeSession()
                try:
                    report('Analyzing', seq.frames[0].stem)
                    motion.prepare(seq,settings,root,runner,lambda frame,total:report('Analyzing',seq.frames[0].stem,frame,total))
                    motion.verify(runner)
                    size = motion.path.stat().st_size
                    reserve_curve(size)
                    motions[index] = motion.plan(Path(scratch)/f'motion-{index}.ptm')
                    if motions[index].path.stat().st_size != size:
                        raise ValueError('Stabilize data changed while preparing the combined export.')
                    curve_bytes += size
                    signatures.append((seq,settings,motion.analysis.source_signature))
                finally:
                    motion.close()
            if not exposure_correcting(settings): continue
            expected = HEADER.size + trimmed_sequence(seq,settings).frame_count*GAIN3.size
            reserve_curve(expected)
            exposure = ExposureSession()
            try:
                report('Analyzing', seq.frames[0].stem)
                exposure.prepare(seq,settings,root,runner,lambda frame,total:report('Analyzing',seq.frames[0].stem,frame,total))
                exposure.verify(runner)
                path = Path(scratch)/f'curve-{index}.ptm'
                size = exposure.curve.stat().st_size
                reserve_curve(size)
                shutil.copyfile(exposure.curve,path)
                if path.stat().st_size != size:
                    raise ValueError('Exposure data changed while preparing the combined export.')
                curve_bytes += size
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
            if check_destination:
                check_destination()
            with DECODE_LOCK:
                return runner.run(command,total_input,lambda frame,total:report('Rendering',destination.name,frame,total),log)
