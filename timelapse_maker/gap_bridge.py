"""Join two explicitly chosen captures into a new, separately editable photo folder."""
from __future__ import annotations

from collections import defaultdict
from contextlib import nullcontext
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from ._storage import PublishedFileError, _rename_noreplace, _sync_directory
from .engine import Sequence, TimingMap, split_name_number
from .package import _Photo, _check_source, _copy_verified, _destination, _space
from .project import ClipIdentity, Project, SequenceRef, SourceIdentity, Timing, serialized_project_text
from .relink import _check, _digest, _stamp
from .sequence_facts import resolution


METHODS = ('skip', 'previous', 'next', 'blend')
MANIFEST = 'bridge.json'
# Guard against mistaking a camera numbering reset for millions of missing photographs.
_MAX_FRAMES = 100_000


@dataclass(frozen=True)
class BridgePair:
    left_id: str
    right_id: str
    last_name: str
    next_name: str
    missing: int


def bridge_pairs(project, sequences):
    """Offer adjacent, recorded originals only. An offline take still separates its neighbours."""
    online = {SequenceRef.of(item) for item in sequences}
    groups = defaultdict(list)
    for clip in project.clips:
        ref = clip.reference
        if not ref.instance_id:
            groups[ref.directory, ref.prefix, ref.suffix, ref.digits].append(clip)
    result = []
    for group in groups.values():
        group.sort(key=lambda c: c.reference.first_number)
        for left, right in zip(group, group[1:]):
            if (not left.source or not right.source or left.reference not in online
                    or right.reference not in online):
                continue
            missing = right.reference.first_number - left.reference.first_number - len(left.source.frames)
            if missing > 0:
                result.append(BridgePair(left.id, right.id, left.source.frames[-1][0], right.source.frames[0][0],
                                         missing))
    return tuple(result)


@dataclass(frozen=True)
class BridgePlan:
    project: Project
    sequences: tuple
    pair: BridgePair
    destination: Path
    parent_id: tuple
    method: str
    originals: tuple
    left_count: int
    frames: int
    required_bytes: int
    explanation: str
    token: str

    def summary(self):
        pair = self.pair
        return dict(token=self.token, left_id=pair.left_id, right_id=pair.right_id,
                    first=pair.last_name, last=pair.next_name, method=self.method, missing=pair.missing,
                    frames=self.frames, required_bytes=self.required_bytes, explanation=self.explanation,
                    manifest=str(self.destination / MANIFEST), destination=str(self.destination), included=False)


def _check_gap(ref, count, missing, cancelled, check_read):
    """A newly arrived frame inside the gap always invalidates a proposed repair."""
    folder = Path(ref.directory)
    if check_read:
        check_read(folder)
    first = ref.first_number + count
    with os.scandir(folder) as entries:
        for entry in entries:
            _check(cancelled)
            parsed = split_name_number(entry.name)
            if parsed:
                prefix, number, digits, suffix = parsed
                if ((prefix, digits, suffix) == (ref.prefix, ref.digits, ref.suffix)
                        and first <= number < first + missing):
                    raise ValueError('A photo appeared in the gap. Review the current originals before joining.')


def _explain(pair, method):
    if method == 'skip':
        return 'Omit missing numbers and shorten the take by the gap length.'
    if method in ('previous', 'next'):
        name = pair.last_name if method == 'previous' else pair.next_name
        return f'Copy {name} into each missing slot.'
    return (f'Blend {pair.last_name} and {pair.next_name} at the centre of the gap in the new edit. '
            'Other missing slots repeat the nearer neighbour. The centre photo file holds a copy of the previous '
            'photo. Preview and export apply the blend.')


def review_bridge(project, sequences, left_id, right_id, destination, *, method, cancelled=None,
                  check_read=None, check_write=None):
    """Bind the plan to the current project, gap, source stamps and destination parent."""
    _check(cancelled)
    sequences = tuple(sequences)
    if method not in METHODS:
        raise ValueError('Choose skip, previous, next or blend.')
    catalog = {SequenceRef.of(sequence): sequence for sequence in sequences}
    if len(catalog) != len(sequences) or not catalog.keys() <= set(project.known_refs()):
        raise ValueError('Review the current project catalog before joining takes.')
    pair = next((p for p in bridge_pairs(project, sequences) if (p.left_id, p.right_id) == (left_id, right_id)), None)
    if not pair:
        raise ValueError('Choose two consecutive online takes from the same numbering pattern with a gap between them.')
    clips = {clip.id: clip for clip in project.clips}
    left, right = clips[left_id], clips[right_id]
    count = len(left.source.frames)
    frames = count + len(right.source.frames) + (0 if method == 'skip' else pair.missing)
    if frames > _MAX_FRAMES or len(project.clips) >= 10000:
        raise ValueError('A joined take supports up to 100,000 photos in a project with room for one more edit.')
    destination, parent_id = _destination(destination, check_write)
    roots = {item.reference.directory for item in project.clips}
    if project.input_folder:
        roots.add(project.input_folder)
    if any(destination.is_relative_to(Path(root).resolve()) for root in roots):
        raise ValueError('Choose a new folder outside the project’s original photo folders.')
    _check_gap(left.reference, count, pair.missing, cancelled, check_read)
    if check_write:
        check_write(destination / MANIFEST)
    digest = hashlib.sha256(serialized_project_text(project).encode())
    digest.update(repr((pair, method, destination, parent_id)).encode())
    originals = []
    sizes = set()
    for clip in (left, right):
        sequence = catalog[clip.reference]
        if len(clip.source.frames) != sequence.frame_count:
            raise ValueError('A recorded take changed length. Review the originals before joining.')
        samples = dict(clip.source.samples)
        for frame, (name, size) in zip(sequence.frames, clip.source.frames):
            _check(cancelled)
            if frame != Path(clip.reference.directory) / name:
                raise ValueError('The selected photos differ from the recorded take.')
            stamp = _stamp(frame, check_read)
            sample = samples.get(name)
            if (frame.is_symlink() or not size or stamp[2] != size or not os.access(frame, os.R_OK)
                    or sample and _digest(frame, stamp, cancelled, check_read) != sample):
                raise ValueError(f'Locate a matching, readable original without links. {name}')
            originals.append(_Photo(frame, name, stamp, sample))
            digest.update(repr((frame, stamp)).encode())
        if size := resolution(sequence):
            sizes.add(size)
    if len(sizes) > 1:
        raise ValueError('The takes have different photo dimensions. Choose matching takes.')
    # Each file is an independent copy. Include directory entries, the mapping and the storage reserve.
    required = 8192 * (frames + 1) + sum(photo.stamp[2] for photo in originals)
    if method != 'skip':
        previous = pair.missing if method == 'previous' else 0 if method == 'next' else pair.missing // 2 + 1
        required += originals[count - 1].stamp[2] * previous + originals[count].stamp[2] * (pair.missing - previous)
    _space(destination.parent, required)
    return BridgePlan(project, sequences, pair, destination, parent_id, method, tuple(originals), count, frames,
                      required, _explain(pair, method), digest.hexdigest())


def _mapping(plan):
    """Indices into the immutable originals and the action used for each new numbered file."""
    for index in range(plan.left_count):
        yield index, 'original'
    if plan.method != 'skip':
        for offset in range(plan.pair.missing):
            action = plan.method
            if action == 'blend':
                centre = plan.pair.missing // 2
                action = 'previous' if offset < centre else 'next' if offset > centre else 'blend'
            yield plan.left_count - (action != 'next'), action
    for index in range(plan.left_count, len(plan.originals)):
        yield index, 'original'


def _candidate(plan, frames, samples):
    suffix = plan.originals[0].source.suffix
    sequence = Sequence(plan.destination, 'Bridge_', suffix, 1, 6, tuple(plan.destination / name for name, _ in frames))
    ref = SequenceRef.of(sequence)
    clip = ClipIdentity(str(uuid4()), ref, SourceIdentity(tuple(frames), tuple(samples)))
    timing = Timing(input_fps=plan.project.settings.input_fps)
    if plan.method == 'blend':
        index = plan.left_count + plan.pair.missing // 2
        timing = replace(timing, gap_repairs=((index, 'blend', index - 1, index + 1),))
    project = replace(plan.project, clips=(*plan.project.clips, clip),
                      sequence_order=(*plan.project.display_order, ref), timings=(*plan.project.timings, (ref, timing)))
    TimingMap(project.settings_for(ref), plan.frames).output_frames
    return project, (*plan.sequences, sequence)


def _stage(plan, stage, cancelled, progress, check_read, check_write):
    frames, samples, identities = [], [], []
    sample_indices = {0, plan.frames // 2, plan.frames - 1}
    suffix = plan.originals[0].source.suffix
    remaining = plan.required_bytes
    header = dict(version=1, method=plan.method, explanation=plan.explanation, missing=plan.pair.missing,
                  previous=plan.pair.last_name, next=plan.pair.next_name, left_id=plan.pair.left_id,
                  right_id=plan.pair.right_id, frames=plan.frames)
    with (stage / MANIFEST).open('x', encoding='utf-8') as stream:
        stream.write(json.dumps(header, indent=2)[:-2] + ',\n  "mapping": [\n')
        for index, (source_index, action) in enumerate(_mapping(plan)):
            _check(cancelled)
            photo = plan.originals[source_index]
            name = f'Bridge_{index+1:06d}{suffix}'
            if check_write:
                check_write(plan.destination / name)
            _space(stage, remaining)
            _check_source(photo, check_read)
            digest = _copy_verified(photo, stage / name, cancelled, check_read)
            size = photo.stamp[2]
            remaining -= size + 8192
            identities.append(_stamp(stage / name, None))
            frames.append((name, size))
            if index in sample_indices:
                samples.append((name, digest))
            row = dict(number=index+1, file=name, original=photo.name, original_number=split_name_number(photo.name)[1],
                       decision=action, sha256=digest)
            if action == 'blend':
                row['blend_with'] = plan.pair.next_name
            stream.write(('    ' if not index else ',\n    ') + json.dumps(row))
            if progress:
                progress(index + 1, plan.frames)
        stream.write('\n  ]\n}\n')
        stream.flush()
        os.fsync(stream.fileno())
    _sync_directory(stage)
    for (name, _), stamp in zip(frames, identities):
        _check(cancelled)
        if (stage / name).is_symlink() or _stamp(stage / name, None) != stamp:
            raise ValueError('A verified copy changed before publication.')
    return _candidate(plan, frames, samples)


def publish_bridge(plan, *, cancelled=None, progress=None, check_read=None, check_write=None, publication=None):
    """Create the new take with one no-replace rename. The caller publishes one project edit."""
    _check(cancelled)
    if not isinstance(plan, BridgePlan):
        raise ValueError('Review the two takes and destination first.')
    fresh = review_bridge(plan.project, plan.sequences, plan.pair.left_id, plan.pair.right_id, plan.destination,
                          method=plan.method, cancelled=cancelled, check_read=check_read, check_write=check_write)
    if fresh != plan:
        raise ValueError('The take review changed. Review sources and destination again.')
    destination = plan.destination
    descriptor = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if (info.st_dev, info.st_ino) != plan.parent_id:
            raise ValueError('The destination folder changed after review.')
        with TemporaryDirectory(prefix='.timelapse-bridge-', dir=f'/proc/self/fd/{descriptor}') as directory:
            stage = Path(directory) / 'take'
            stage.mkdir(mode=0o700)
            result = _stage(plan, stage, cancelled, progress, check_read, check_write)
            for photo in plan.originals:
                _check(cancelled)
                _check_source(photo, check_read)
            left = next(clip for clip in plan.project.clips if clip.id == plan.pair.left_id)
            _check_gap(left.reference, plan.left_count, plan.pair.missing, cancelled, check_read)
            _space(stage, 0)
            with publication(*result) if publication else nullcontext():
                if _destination(destination, check_write)[1] != plan.parent_id:
                    raise ValueError('The destination folder changed during copying.')
                _check(cancelled)
                if not _rename_noreplace(Path(directory).name + '/take', destination.name, descriptor):
                    raise OSError('This filesystem cannot publish a joined take safely.')
                try:
                    os.fsync(descriptor)
                except OSError as error:
                    raise PublishedFileError(error.errno, 'Joined take published, but durability is unconfirmed. '
                                             'Verify the new folder before retrying.', str(destination)) from error
    finally:
        os.close(descriptor)
    return result
