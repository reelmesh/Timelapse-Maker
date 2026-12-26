"""Review moved sources against saved metadata before changing project references."""
from concurrent.futures import CancelledError
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import stat

from .project import SequenceRef, SourceIdentity, serialized_project_text


def _check(cancelled):
    if cancelled and cancelled():
        raise CancelledError()


def _path(path, check_path):
    path = Path(path)
    if check_path is not None:
        check_path(path)
    return path


def _stamp(path, check_path):
    info = _path(path, check_path).stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Source is not a regular file: {path}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _digest(path, expected_stamp, cancelled, check_path):
    digest = hashlib.sha256()
    with _path(path, check_path).open('rb') as stream:
        while True:
            _check(cancelled)
            data = stream.read(1024 * 1024)
            if not data:
                break
            digest.update(data)
    if _stamp(path, check_path) != expected_stamp:
        raise ValueError(f"Source changed while checking it: {path}")
    return digest.hexdigest()


def recorded_source_matches(clip, cancelled=None, check_path=None):
    """Verify recorded boundaries, sizes and first/middle/last bytes without admitting extra frames."""
    directory = Path(clip.reference.directory)
    samples = dict(clip.source.samples)
    for name, size in clip.source.frames:
        _check(cancelled)
        path = directory / name
        if check_path is not None:
            check_path(path)
        try:
            stamp = _stamp(path, None)
            if stamp[2] != size:
                return False
            if name in samples and _digest(path, stamp, cancelled, check_path) != samples[name]:
                return False
        except (OSError, ValueError):
            return False  # deleted, unreadable, irregular or modified during sampling
    return True


def capture_sources(project, sequences, cancelled=None, check_path=None):
    """Capture absent baselines once; never bless changed files during a rescan."""
    sequences = tuple(sequences)
    project = project.with_clips(SequenceRef.of(sequence) for sequence in sequences)
    available = {SequenceRef.of(sequence).source_ref: sequence for sequence in sequences}
    sources, hashes = {}, {}
    for clip in project.clips:
        _check(cancelled)
        if clip.reference.instance_id:
            continue
        sequence = available.get(clip.reference)
        if clip.source is not None or sequence is None:
            continue
        observations = []
        for frame in sequence.frames:
            _check(cancelled)
            observations.append(_stamp(frame, check_path))
        if not observations:
            raise ValueError("Cannot record an empty source sequence.")
        frames = tuple((frame.name, stamp[2]) for frame, stamp in zip(sequence.frames, observations))
        samples = []
        for index in sorted({0, len(frames) // 2, len(frames) - 1}):
            path, stamp = sequence.frames[index], observations[index]
            if stamp not in hashes:
                if len(hashes) >= 512:
                    hashes.clear()
                hashes[stamp] = _digest(path, stamp, cancelled, check_path)
            samples.append((path.name, hashes[stamp]))
        for frame, stamp in zip(sequence.frames, observations):
            _check(cancelled)
            if _stamp(frame, check_path) != stamp:
                raise ValueError(f"Source changed while recording identity: {frame}")
        sources[clip.reference] = SourceIdentity(frames, tuple(samples))
    if not sources:
        return project
    return replace(project, clips=tuple(
        replace(clip, source=sources[ref]) if (ref := clip.reference.source_ref) in sources else clip
        for clip in project.clips))


def _absolute(value):
    if not isinstance(value, str) or not value.strip() or not Path(value).expanduser().is_absolute():
        raise ValueError("Relink paths must be non-empty absolute paths.")
    return Path(os.path.abspath(Path(value).expanduser()))


def _candidate(clip, directory, cancelled, check_path):
    source = clip.source
    ref = clip.reference
    if source is None:
        name = f'{ref.prefix}{ref.first_number:0{ref.digits}d}{ref.suffix}'
        if not name or name in {'.', '..'} or any(char in name for char in ('/', '\\', '\0')):
            raise ValueError("Clip filenames must not contain paths.")
        first = directory / name
        try:
            observed = _stamp(first, check_path)
        except (FileNotFoundError, NotADirectoryError):
            return None
        return {'directory': str(directory), 'status': 'unverified', 'matched': 1, 'expected': None,
                'missing': [], 'mismatched': [], 'sample_mismatch': [],
                'signature': hashlib.sha256(repr(observed).encode()).hexdigest()}
    observations, missing, mismatched, sample_mismatch = [], [], [], []
    matching = {}
    for name, size in source.frames:
        _check(cancelled)
        path = directory / name
        try:
            observed = _stamp(path, check_path)
        except (FileNotFoundError, NotADirectoryError):
            observed = None
            missing.append(name)
        if observed is not None:
            if observed[2] == size:
                matching[name] = observed
            else:
                mismatched.append(name)
        observations.append((name, observed))
    if not matching and not mismatched:
        return None
    for name, expected in source.samples:
        _check(cancelled)
        if name in matching and _digest(directory / name, matching[name], cancelled, check_path) != expected:
            sample_mismatch.append(name)
    # An adjacent added frame would change the scanner's sequence boundary after relinking.
    extra = []
    for number in (ref.first_number - 1, ref.first_number + len(source.frames)):
        path = directory / f'{ref.prefix}{number:0{ref.digits}d}{ref.suffix}'
        try:
            observed = _stamp(path, check_path)
        except (FileNotFoundError, NotADirectoryError):
            observed = None
        observations.append((path.name, observed))
        if observed is not None:
            extra.append(path.name)
    status = 'complete' if not (missing or mismatched or sample_mismatch or extra) else 'partial'
    return {'directory': str(directory), 'status': status, 'matched': len(matching),
            'expected': len(source.frames), 'missing': missing, 'mismatched': mismatched,
            'sample_mismatch': sample_mismatch, 'extra': extra,
            'signature': hashlib.sha256(repr(observations).encode()).hexdigest()}


def review_relink(project, old_path, new_path, cancelled=None, check_path=None):
    """Find complete/partial/ambiguous matches without changing the project."""
    old, new = _absolute(old_path), _absolute(new_path)
    _check(cancelled)
    if not _path(new, check_path).is_dir():
        raise ValueError("Choose an existing replacement folder.")
    affected = [clip for clip in project.clips if not clip.reference.instance_id
                and _absolute(clip.reference.directory).is_relative_to(old)]
    if not affected:
        raise ValueError("The old folder does not contain any project clips.")
    directories = {new}
    for entry in sorted(new.iterdir()):
        _check(cancelled)
        if _path(entry, check_path).is_dir():
            directories.add(entry)
    for clip in affected:
        _check(cancelled)
        relative = _absolute(clip.reference.directory).relative_to(old)
        path = new / relative
        if _path(path, check_path).is_dir():
            directories.add(path)
    rows, instances = [], {}
    for clip in project.clips:
        if clip.reference.instance_id:
            instances.setdefault(clip.reference.source_ref, []).append(clip.id)
    for clip in affected:
        _check(cancelled)
        candidates = []
        for directory in sorted(directories):
            _check(cancelled)
            candidate = _candidate(clip, directory, cancelled, check_path)
            if candidate is not None:
                candidates.append(candidate)
        complete = sum(candidate['status'] == 'complete' for candidate in candidates)
        status = ('ambiguous' if complete > 1 else 'complete' if complete else
                  'unverified' if candidates and clip.source is None else 'partial' if candidates else 'missing')
        rows.append({'clip_id': clip.id, 'reference': asdict(clip.reference), 'status': status, 'candidates': candidates})
        if clip.reference in instances:
            rows[-1]['shared_edits'] = instances[clip.reference]
    report = {'old_path': str(old), 'new_path': str(new), 'clips': rows}
    encoded = json.dumps({'project': serialized_project_text(project), 'report': report}, sort_keys=True,
                         separators=(',', ':'))
    report['token'] = hashlib.sha256(encoded.encode()).hexdigest()
    return report


def apply_relink(project, review, choices, cancelled=None, check_path=None):
    """Recheck the reviewed files and apply only explicitly chosen complete clips."""
    if (not isinstance(review, dict) or not isinstance(review.get('token'), str)
            or not isinstance(choices, dict) or not choices
            or any(not isinstance(key, str) or not isinstance(value, str) for key, value in choices.items())):
        raise ValueError("Relinking requires a review and a non-empty clip-to-folder selection.")
    current = review_relink(project, review.get('old_path'), review.get('new_path'), cancelled, check_path)
    if current['token'] != review['token']:
        raise ValueError("Relink review is stale; review the current project and replacement files again.")
    rows = {key: row for row in current['clips'] for key in (row['clip_id'], *row.get('shared_edits', ()))}
    chosen = {}
    for identifier, directory in choices.items():
        _check(cancelled)
        row = rows.get(identifier)
        if row is None or not any(candidate['directory'] == directory and candidate['status'] == 'complete'
                                  for candidate in row['candidates']):
            raise ValueError("Choose a complete verified candidate for each selected clip.")
        ref = SequenceRef(**row['reference'])
        if chosen.setdefault(ref, directory) != directory:
            raise ValueError("Shared edits must use the same source folder.")
    relocations = {clip.reference: replace(clip.reference, directory=chosen[base]) for clip in project.clips
                   if (base := clip.reference.source_ref) in chosen}
    resulting = [relocations.get(clip.reference, clip.reference) for clip in project.clips]
    known_refs = set(resulting)
    # Distinct spellings of one folder must not turn two original clips into
    # independent owners of the same photos. Explicit edit instances still share.
    folders, originals = {}, {}
    for clip, ref in zip(project.clips, resulting):
        _check(cancelled)
        if ref.instance_id:
            continue
        if ref.directory not in folders:
            folders[ref.directory] = str(_path(ref.directory, check_path).resolve())
        key = replace(ref, directory=folders[ref.directory])
        previous = originals.setdefault(key, clip.reference)
        if previous != clip.reference and (previous in relocations or clip.reference in relocations):
            raise ValueError("Relink would merge existing clips. Choose different replacements.")
    input_folder = project.input_folder
    if input_folder and Path(input_folder).is_relative_to(current['old_path']):
        root = Path(input_folder)
        root_refs = {clip.reference for clip in project.clips if Path(clip.reference.directory).is_relative_to(root)}
        if root_refs and root_refs <= relocations.keys():
            roots = set()
            for ref in root_refs:
                relative = Path(ref.directory).relative_to(root).parts
                directory = Path(relocations[ref].directory)
                if relative and directory.parts[-len(relative):] != relative:
                    roots.clear()
                    break
                for _ in relative:
                    directory = directory.parent
                roots.add(str(directory))
            # A search folder may contain rejected copies; only retain a root implied by the choices.
            input_folder = roots.pop() if len(roots) == 1 else ''
            if input_folder and not Path(input_folder).is_relative_to(current['new_path']):
                input_folder = ''
            if input_folder:
                root = Path(input_folder)
                for row in current['clips']:
                    _check(cancelled)
                    ref = SequenceRef(**row['reference'])
                    for candidate in row['candidates']:
                        directory = Path(candidate['directory'])
                        if ((directory == root or directory.parent == root)
                                and replace(ref, directory=str(directory)) not in known_refs):
                            input_folder = ''
                            break
    elif (input_folder and any(Path(ref.directory).is_relative_to(input_folder) for ref in relocations)
          and not any(Path(ref.directory).is_relative_to(input_folder) for ref in resulting)):
        # The last child folder was located independently. Keep the chosen folders,
        # without reopening the abandoned root or guessing a new common ancestor.
        input_folder = ''
    return relocate_references(project, relocations, input_folder)


def relocate_references(project, relocations, input_folder):
    """Rebase all reference-bearing fields as one edit after source or package verification."""
    def relocated(ref):
        return relocations.get(ref, ref)
    return replace(project, input_folder=input_folder,
                   clips=tuple(replace(clip, reference=relocated(clip.reference)) for clip in project.clips),
                   selected_sequences=tuple(map(relocated, project.selected_sequences)),
                   sequence_order=tuple(map(relocated, project.sequence_order)),
                   active_sequence=relocated(project.active_sequence),
                   markers=tuple((relocated(ref), frames) for ref, frames in project.markers),
                   clip_labels=tuple((relocated(ref), label, colour) for ref, label, colour in project.clip_labels),
                   crops=tuple((relocated(ref), crop) for ref, crop in project.crops),
                   timings=tuple((relocated(ref), timing) for ref, timing in project.timings),
                   pan_zooms=tuple((relocated(ref), pan_zoom) for ref, pan_zoom in project.pan_zooms),
                   straightens=tuple((relocated(ref), straighten) for ref, straighten in project.straightens),
                   transforms=tuple((relocated(ref), transform) for ref, transform in project.transforms),
                   warps=tuple((relocated(ref), warp) for ref, warp in project.warps),
                   lenses=tuple((relocated(ref), lens) for ref, lens in project.lenses))
