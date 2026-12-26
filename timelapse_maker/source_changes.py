"""Review numbered photo changes and explicitly extend verified, contiguous sources."""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path

from .engine import Sequence, TimingMap, find_sequences
from .project import serialized_project_text
from .relink import _candidate, _check, _stamp, capture_sources


def _family(item):
    return str(item.directory), item.prefix, item.suffix, item.digits


def _boundaries(project, cancelled, check_path):
    """Read each directory once and stop an extension before a separately recorded clip."""
    starts = defaultdict(list)
    for clip in project.clips:
        ref = clip.reference
        if not ref.instance_id:
            starts[_family(ref)].append(ref.first_number)
    intervals = defaultdict(list)
    for folder in sorted({family[0] for family in starts}):
        _check(cancelled)
        if check_path:
            check_path(folder)
        for sequence in find_sequences(folder, cancelled):
            family = _family(sequence)
            if family in starts:
                intervals[family].append((sequence.first_number, sequence.first_number + sequence.frame_count))
    for values in starts.values():
        values.sort()
    return starts, intervals


def _extension(ref, count, starts, intervals):
    family = _family(ref)
    existing = starts[family]
    index = bisect_right(existing, ref.first_number)
    boundary = existing[index] if index < len(existing) else None
    expected = ref.first_number + count
    batches = intervals[family]
    index = bisect_right(batches, expected, key=lambda span: span[1])
    cursor, appended, gaps = expected, 0, []
    while index < len(batches):
        start, stop = batches[index]
        if boundary is not None:
            if start >= boundary:
                break
            stop = min(stop, boundary)
        if start > cursor:
            gaps.append((cursor, start - 1))
        elif cursor == expected:
            appended = max(0, stop - expected)
        cursor = stop
        index += 1
    if boundary is not None and cursor < boundary:
        gaps.append((cursor, boundary - 1))
    return appended, gaps


def _effect(project, clip, count, added, output=None):
    settings = project.settings_for(clip.reference)
    before, after = TimingMap(settings, count), TimingMap(settings, count + added)
    retained = bool(output and output.kind == 'photos' and output.mode == 'retained')
    hold = 0 if retained else after.hold_frames
    return {
        'clip_id': clip.id, 'output_frames': before.trimmed_count if retained else before.output_frames,
        'new_output_frames': after.trimmed_count if retained else after.output_frames,
        'last_source': before.last_source, 'new_last_source': after.last_source,
        'retained': retained, 'hold_frames': hold,
        # A hold repeats the final output tick. Cuts and rate conversion can
        # put that tick on a different photograph from the source Out point.
        'hold_source': before.source_index(before.output_frames - 1) if hold else None,
        'new_hold_source': after.source_index(after.output_frames - 1) if hold else None,
        'fixed_out': settings.trim_end is not None, 'cuts': len(settings.trim_cuts),
        'splits': len(settings.trim_splits), 'animated': settings.pan_zoom_enabled,
        'source_nodes': len(settings.ramp_nodes) + len(settings.color_drift_nodes)
                        + len(settings.color_drift_tint_nodes) + len(settings.stabilize_nodes),
        'retime_nodes': len(settings.retime_nodes),
    }


def _preview_outputs(project, pending, cancelled):
    """Keep distinct impacts for differently framed or timed variants. Project one output at a time."""
    if not pending:
        return
    if not project.variants:
        for row, clips in pending:
            row['effects'] = [_effect(project, clip, row['count'], row['appended']) for clip in clips]
        return
    from .variants import select
    seen = {}
    for output in sorted(project.variants, key=lambda variant: variant.id != project.active_variant):
        _check(cancelled)
        candidate = select(project, output.id)
        for row, clips in pending:
            _check(cancelled)
            for clip in clips:
                effect = _effect(candidate, clip, row['count'], row['appended'], output)
                key = tuple(effect.values())
                if key not in seen:
                    effect['outputs'] = []
                    row['effects'].append(effect)
                    seen[key] = effect
                seen[key]['outputs'].append(output.name)


def review_sources(project, cancelled=None, *, check_path=None, for_watch=False):
    """Report differences, never recapturing a manifest or changing the project's frame boundaries."""
    _check(cancelled)
    starts, intervals = _boundaries(project, cancelled, check_path)
    edits = defaultdict(list)
    for clip in project.clips:
        edits[clip.reference.source_ref].append(clip)
    # A watch token only deduplicates notifications. It cannot authorize edits,
    # and adjusting the project must not announce the same files a second time.
    digest = hashlib.sha256(b'watch' if for_watch else serialized_project_text(project).encode())
    rows, pending = [], []
    for clip in project.clips:
        _check(cancelled)
        ref = clip.reference
        if ref.instance_id:
            continue
        row = dict(clip_id=clip.id, reference=asdict(ref), count=0, appended=0, missing=[], changed=[],
                   gaps=[], effects=[])
        if clip.source is None:
            rows.append(dict(row, status='unverified'))
            continue
        folder = Path(ref.directory)
        count = row['count'] = len(clip.source.frames)
        candidate = _candidate(clip, folder, cancelled, check_path)
        if candidate is None:
            rows.append(dict(row, status='offline', missing=[name for name, _ in clip.source.frames]))
            continue
        row['missing'] = candidate['missing']
        row['changed'] = candidate['mismatched'] + candidate['sample_mismatch']
        digest.update(candidate['signature'].encode())
        appended, gaps = _extension(ref, count, starts, intervals)
        row['appended'], row['gaps'] = appended, gaps
        if row['missing'] or row['changed']:
            row['status'] = 'changed'
        elif appended:
            row['status'] = 'append'
            first = ref.first_number + count
            for number in range(first, first + appended):
                _check(cancelled)
                path = folder / f'{ref.prefix}{number:0{ref.digits}d}{ref.suffix}'
                stamp = _stamp(path, check_path)
                if not stamp[2]:
                    row['status'] = 'pending'
                digest.update(repr(stamp).encode())
            if row['status'] == 'append' and not for_watch:
                pending.append((row, edits[ref]))
        elif gaps:
            row['status'] = 'gap'
        else:
            continue
        if not for_watch or row['status'] != 'pending':
            rows.append(row)
    _preview_outputs(project, pending, cancelled)
    for chunk in json.JSONEncoder(sort_keys=True, separators=(',', ':')).iterencode(rows):
        digest.update(chunk.encode())
    return {'clips': rows, 'token': digest.hexdigest()}


def extend_sources(project, review, clip_ids, cancelled=None, *, check_path=None):
    """Approve whole source extensions, including all independent edits of each selected source."""
    if (not isinstance(review, dict) or not isinstance(review.get('token'), str)
            or not isinstance(clip_ids, (list, tuple)) or not clip_ids
            or any(not isinstance(item, str) for item in clip_ids) or len(set(clip_ids)) != len(clip_ids)):
        raise ValueError('Choose at least one verified source from a photo review.')
    current = review_sources(project, cancelled, check_path=check_path)
    if current['token'] != review['token']:
        raise ValueError('Photo review is stale. Review the current files and edits again.')
    approved = {row['clip_id']: row for row in current['clips'] if row['status'] == 'append'}
    ids = set(clip_ids)
    if not ids <= approved.keys():
        raise ValueError('Only a verified contiguous extension can be applied.')
    selected, sequences = set(), []
    for clip in project.clips:
        if clip.id not in ids:
            continue
        ref, row = clip.reference, approved[clip.id]
        folder = Path(ref.directory)
        first = ref.first_number
        frames = tuple(folder / f'{ref.prefix}{number:0{ref.digits}d}{ref.suffix}'
                       for number in range(first, first + row['count'] + row['appended']))
        sequences.append(Sequence(folder, ref.prefix, ref.suffix, first, ref.digits, frames))
        selected.add(ref)
    cleared = replace(project, clips=tuple(replace(clip, source=None)
                                          if clip.reference.source_ref in selected else clip
                                          for clip in project.clips))
    updated = capture_sources(cleared, sequences, cancelled, check_path)
    # A camera may still have been writing while the new sample hashes were being recorded.
    if review_sources(project, cancelled, check_path=check_path)['token'] != current['token']:
        raise ValueError('Photos changed during extension. The original boundaries were kept.')
    return updated
