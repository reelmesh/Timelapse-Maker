"""Review moved sources against saved metadata before changing project references."""
from concurrent.futures import CancelledError
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import stat

from .project import Project, SequenceRef, SourceIdentity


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


def capture_sources(project, sequences, cancelled=None, check_path=None):
    """Capture absent baselines once; never bless changed files during a rescan."""
    sequences = tuple(sequences)
    project = project.with_clips(SequenceRef.of(sequence) for sequence in sequences)
    available = {SequenceRef.of(sequence): sequence for sequence in sequences}
    clips = []
    for clip in project.clips:
        _check(cancelled)
        sequence = available.get(clip.reference)
        if clip.source is not None or sequence is None:
            clips.append(clip)
            continue
        observations = []
        for frame in sequence.frames:
            _check(cancelled)
            observations.append(_stamp(frame, check_path))
        if not observations:
            raise ValueError("Cannot record an empty source sequence.")
        frames = tuple((frame.name, stamp[2]) for frame, stamp in zip(sequence.frames, observations))
        samples = tuple((sequence.frames[index].name,
                         _digest(sequence.frames[index], observations[index], cancelled, check_path))
                        for index in sorted({0, len(frames) // 2, len(frames) - 1}))
        for frame, stamp in zip(sequence.frames, observations):
            _check(cancelled)
            if _stamp(frame, check_path) != stamp:
                raise ValueError(f"Source changed while recording identity: {frame}")
        clips.append(replace(clip, source=SourceIdentity(frames, samples)))
    return replace(project, clips=tuple(clips))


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
    affected = [clip for clip in project.clips if _absolute(clip.reference.directory).is_relative_to(old)]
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
    rows = []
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
    report = {'old_path': str(old), 'new_path': str(new), 'clips': rows}
    encoded = json.dumps({'project': asdict(project), 'report': report}, sort_keys=True, separators=(',', ':'))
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
    rows = {row['clip_id']: row for row in current['clips']}
    relocations = {}
    for identifier, directory in choices.items():
        _check(cancelled)
        row = rows.get(identifier)
        if row is None or not any(candidate['directory'] == directory and candidate['status'] == 'complete'
                                  for candidate in row['candidates']):
            raise ValueError("Choose a complete verified candidate for each selected clip.")
        clip = next(clip for clip in project.clips if clip.id == identifier)
        relocations[clip.reference] = replace(clip.reference, directory=directory)
    resulting = [relocations.get(clip.reference, clip.reference) for clip in project.clips]
    known_refs = set(resulting)
    if len(known_refs) != len(resulting):
        raise ValueError("Relink would merge existing clips; choose different replacements.")
    def relocated(ref):
        return relocations.get(ref, ref)
    input_folder = project.input_folder
    if input_folder and Path(input_folder).is_relative_to(current['old_path']):
        root = Path(input_folder)
        root_refs = {clip.reference for clip in project.clips if Path(clip.reference.directory).is_relative_to(root)}
        if root_refs and root_refs <= relocations.keys():
            roots = set()
            for ref in root_refs:
                relative = Path(ref.directory).relative_to(root).parts
                directory = Path(relocated(ref).directory)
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
    return replace(project, input_folder=input_folder,
                   clips=tuple(replace(clip, reference=relocated(clip.reference)) for clip in project.clips),
                   selected_sequences=tuple(map(relocated, project.selected_sequences)),
                   sequence_order=tuple(map(relocated, project.sequence_order)),
                   active_sequence=relocated(project.active_sequence),
                   crops=tuple((relocated(ref), crop) for ref, crop in project.crops),
                   timings=tuple((relocated(ref), timing) for ref, timing in project.timings),
                   pan_zooms=tuple((relocated(ref), pan_zoom) for ref, pan_zoom in project.pan_zooms),
                   straightens=tuple((relocated(ref), straighten) for ref, straighten in project.straightens),
                   transforms=tuple((relocated(ref), transform) for ref, transform in project.transforms),
                   warps=tuple((relocated(ref), warp) for ref, warp in project.warps),
                   lenses=tuple((relocated(ref), lens) for ref, lens in project.lenses))
