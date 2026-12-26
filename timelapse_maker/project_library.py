"""Small project library, path-free templates and views that preserve export inclusion."""
from __future__ import annotations

import base64
from dataclasses import asdict, dataclass, replace
import hashlib
import json
from pathlib import Path
import threading

from . import presets
from ._storage import atomic_write_bytes
from .engine import RenderSettings, TimingMap, render_settings_from_dict
from .metadata import inspect_file
from .project import SequenceRef, TAG_COLOURS, serialized_project_text
from .relink import _check, _stamp, recorded_source_matches
from .tool_settings import ALL_TOOLS, ToolSnapshot, modified_values, review_transfer
from .versions import recovery_root


_RECENT_MAX = 20
_RECENT_LOCK = threading.Lock()
_TEMPLATE_KEYS = {'input_fps', *presets.EXPORT_FIELDS} - {'metadata_mode', 'metadata_comment'}
SORTS = {'order': 'Project order', 'label': 'Label', 'folder': 'Folder', 'photos': 'Most photos', 'colour': 'Colour'}
FILTERS = {'all': 'All sequences', 'selected': 'Included', 'excluded': 'Excluded', 'offline': 'Offline',
           'unlabelled': 'Unlabelled', 'untagged': 'No colour',
           **{key: key.capitalize() for key in TAG_COLOURS if key}}


@dataclass(frozen=True)
class LibraryRow:
    ref: SequenceRef
    clip_id: str
    label: str
    colour: str
    filename: str
    original_count: int
    included: bool
    offline: bool
    edit_number: int = 1

    @property
    def edit_title(self):
        return ' · '.join(filter(None, (f'Edit {self.edit_number}', self.label, self.colour.capitalize())))

    @property
    def title(self):
        return ' · '.join(filter(None, (self.label, self.colour.capitalize(), self.filename,
                                        f'Edit {self.edit_number}' if self.ref.instance_id else '')))

    @property
    def summary(self):
        return ' · '.join(filter(None, (Path(self.ref.directory).name, f'{self.original_count:,} photos',
                                        'Included' if self.included else 'Excluded', 'Offline' if self.offline else '')))


def library_rows(project, sequences):
    available = {SequenceRef.of(item): item.frame_count for item in sequences}
    included = set(project.selected_sequences)
    identities = {clip.reference: clip for clip in project.clips}
    # Match the edit suffix in Sequences even when the display order changes.
    counts, numbers = {}, {}
    for ref in identities:
        if ref.instance_id:
            original = ref.source_ref
            counts[original] = numbers[ref] = counts.get(original, 1) + 1
    for ref in project.display_order:
        clip = identities[ref]
        name = f'{ref.prefix}{ref.first_number:0{ref.digits}d}{ref.suffix}'
        count = available.get(ref, len(clip.source.frames) if clip.source else 0)
        yield LibraryRow(ref, clip.id, *project.label_for(ref), name, count, ref in included, ref not in available,
                         numbers.get(ref, 1))


def filter_rows(rows, search='', category='all', order='order'):
    if not isinstance(search, str) or category not in FILTERS or order not in SORTS:
        raise ValueError('Choose an available search, filter and sort order.')
    search = search.strip().casefold()
    result = []
    for row in rows:
        include = {'all': True, 'selected': row.included, 'excluded': not row.included, 'offline': row.offline,
                   'unlabelled': not row.label, 'untagged': not row.colour}.get(category, row.colour == category)
        if include and (not search or search in f'{row.title} {row.ref.directory} {row.clip_id}'.casefold()):
            result.append(row)
    if order != 'order':
        key = {'label': lambda row: (not row.label, row.label.casefold()),
               'folder': lambda row: row.ref.directory.casefold(),
               'photos': lambda row: -row.original_count,
               'colour': lambda row: (not row.colour, row.colour)}[order]
        result.sort(key=key)
    return result


@dataclass(frozen=True)
class Recent:
    path: Path
    opened_ns: int
    count: int
    pixels: bytes = b''
    width: int = 0
    height: int = 0

    def __post_init__(self):
        if (not self.path.is_absolute() or self.path.suffix != '.tlmaker' or '\x00' in str(self.path)
                or type(self.opened_ns) is not int or type(self.count) is not int or self.count < 0
                or type(self.width) is not int or type(self.height) is not int
                or not 0 <= self.width <= 160 or not 0 <= self.height <= 100
                or bool(self.width) != bool(self.height) or len(self.pixels) != self.width * self.height * 3):
            raise ValueError('Invalid recent project or thumbnail.')


def _recent_path():
    return recovery_root().parent / 'recent-projects.json'


def recent_projects():
    path = _recent_path()
    if path.is_symlink():
        raise ValueError('A recent-projects list cannot be a symbolic link.')
    if not path.exists():
        return []
    if not path.is_file() or path.stat().st_size > 2 * 1024**2:
        raise ValueError('Recent projects list is too large or unreadable.')
    try:
        with path.open('rb') as stream:
            data = json.loads(stream.read(2 * 1024**2 + 1))
        if (not isinstance(data, dict) or data.get('version') != 1
                or not isinstance(data.get('items'), list) or len(data['items']) > _RECENT_MAX):
            raise ValueError('Invalid recent projects list.')
        return [Recent(Path(item['path']), item['opened_ns'], item['count'],
                       base64.b64decode(item['pixels'], validate=True), item['width'], item['height'])
                for item in data['items']]
    except (TypeError, KeyError, ValueError, RecursionError, OverflowError) as error:
        raise ValueError('The recent projects list is unreadable. Open the project file directly.') from error


def update_recent(path, *, entry=None):
    """Update or forget a single entry. Photo bytes are bounded RGB thumbnails, never source paths."""
    with _RECENT_LOCK:
        target = _recent_path()
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with presets._mutation_lock(target.parent, None):
            records = recent_projects()
            existing = next((record for record in records if record.path == path), None)
            records = [record for record in records if record.path != path]
            if entry is not None:
                if entry.path != path:
                    raise ValueError('Recent project paths disagree.')
                if existing and existing.opened_ns > entry.opened_ns:
                    return
                if existing and not entry.pixels:
                    entry = replace(entry, width=existing.width, height=existing.height, pixels=existing.pixels)
                records.append(entry)
            records.sort(key=lambda item: item.opened_ns, reverse=True)
            data = [dict(asdict(record), path=str(record.path), pixels=base64.b64encode(record.pixels).decode('ascii'))
                    for record in records[:_RECENT_MAX]]
            atomic_write_bytes(target, json.dumps(dict(version=1, items=data)).encode('utf-8'))


def _source_revision(project, sequences, targets, cancelled, check_path, *, verify=False):
    """Bind correction approval to the photos inspected, once per shared source."""
    catalog = {SequenceRef.of(item): item for item in sequences}
    clips = {clip.reference: clip for clip in project.clips}
    digest, seen = hashlib.sha256(), {}
    for ref in targets:
        _check(cancelled)
        sequence = catalog.get(ref)
        if sequence is None:
            continue  # review_transfer identifies each unavailable target.
        original = ref.source_ref
        if original in seen:
            if seen[original] != sequence.frames:
                raise ValueError('The edits of this sequence refer to different photographs. Check sources first.')
            continue
        seen[original] = sequence.frames
        clip = clips[original]
        if clip.source and (len(clip.source.frames) != sequence.frame_count
                or any(path != sequence.directory / name
                       for path, (name, _) in zip(sequence.frames, clip.source.frames))):
            raise ValueError('The sequence list changed. Check sources before using these corrections.')
        for path in sequence.frames:
            _check(cancelled)
            try:
                digest.update(repr(_stamp(path, check_path)).encode())
            except (FileNotFoundError, NotADirectoryError) as error:
                raise ValueError(f'{path.name} is offline. Locate the sequence before using these corrections.') from error
        if verify and clip.source and not recorded_source_matches(clip, cancelled, check_path):
            raise ValueError('The original photos changed. Check sources before using these corrections.')
    return digest.digest()


@dataclass(frozen=True)
class ProjectTemplate:
    settings: RenderSettings
    corrections: ToolSnapshot | None

    @classmethod
    def capture(cls, project, sequences, ref=None, *, check_path=None):
        if ref is not None and ref not in project.known_refs():
            raise ValueError('Choose a sequence in this project.')
        current = project.settings_for(ref) if ref else project.settings
        fields = {key: getattr(current, key) for key in _TEMPLATE_KEYS}
        tools = tuple(name for name in ALL_TOOLS if modified_values(current, name))
        snapshot = None
        if tools:
            row = next((seq for seq in sequences if SequenceRef.of(seq) == ref), None)
            if row is None:
                raise ValueError('Choose an online sequence to capture corrections.')
            _source_revision(project, (row,), (ref,), None, check_path, verify=True)
            info = inspect_file(row.frames[0])
            snapshot = ToolSnapshot(current, (info['width'], info['height']), row.frame_count, tools)
        return cls(render_settings_from_dict(fields), snapshot)

    def to_dict(self):
        return dict(version=1, settings={key: getattr(self.settings, key) for key in _TEMPLATE_KEYS},
                    corrections=self.corrections.to_dict() if self.corrections else None)

    @classmethod
    def from_dict(cls, data):
        if (not isinstance(data, dict) or set(data) != {'version', 'settings', 'corrections'}
                or type(data['version']) is not int or data['version'] != 1
                or not isinstance(data['settings'], dict) or set(data['settings']) != _TEMPLATE_KEYS):
            raise ValueError('Choose a version 1 project template with delivery settings and tool corrections.')
        tools = ToolSnapshot.from_dict(data['corrections']) if data['corrections'] is not None else None
        return cls(render_settings_from_dict(data['settings']), tools)


def _template_dir(directory):
    return directory if directory is not None else presets.preset_dir().parent / 'templates'


def list_templates(directory=None, *, check_path=None):
    folder = presets._directory(_template_dir(directory), check_path)
    return [path.stem for path in presets._files(folder) if not path.is_symlink() and path.is_file()]


def save_template(name, template, directory=None, *, check_path=None):
    contents = json.dumps(template.to_dict(), sort_keys=True, allow_nan=False, indent=2)
    if len(contents.encode()) > presets.MAX_PRESET_BYTES:
        raise ValueError('Template exceeds 64 KiB. Save the settings in smaller tool presets.')
    ProjectTemplate.from_dict(json.loads(contents))
    return presets._write_export(name, contents, _template_dir(directory), False, check_path)


def load_template(name, directory=None, *, check_path=None):
    path = presets._export_path(name, _template_dir(directory), check_path)
    try:
        return ProjectTemplate.from_dict(json.loads(presets._read(path, check_path)))
    except (TypeError, KeyError, RecursionError, OverflowError) as error:
        raise ValueError('Invalid project template.') from error


def _preserved_rates(project):
    """Timing overrides keep their input rate even when a template changes the default."""
    rates = {ref: timing.input_fps for ref, timing in project.timings
             if timing.input_fps != project.settings.input_fps}
    if not rates:
        return None
    affected = [ref for ref in project.selected_sequences if ref in rates]
    if not affected:
        return None
    first = next(clip for clip in project.clips if clip.reference == affected[0])
    others = len(affected) - 1
    subject = (f"This edit and {others:,} other included edit{'s' if others != 1 else ''} keep"
               if others else 'This edit keeps')
    distinct = {rates[ref] for ref in affected}
    detail = (f'an input rate of {rates[affected[0]]:g} fps' if len(distinct) == 1
              else 'their existing input rates')
    return dict(clip_id=first.id, warning=f'{subject} {detail}.', error='')


def review_template(project, sequences, template, *, delivery_only=False, cancelled=None, check_path=None):
    """Project defaults and optional compatible corrections for the included edits. Never change inclusion."""
    if type(delivery_only) is not bool:
        raise ValueError('Delivery-only must be true or false.')
    _check(cancelled)
    sequences = tuple(sequences)
    fields = {key: getattr(template.settings, key) for key in _TEMPLATE_KEYS}
    candidate = replace(project, settings=replace(project.settings, **fields))
    for sequence in sequences:
        _check(cancelled)
        TimingMap(candidate.settings_for(SequenceRef.of(sequence)), sequence.frame_count).output_frames
    issues, changes, tools = [], [], []
    digest = hashlib.sha256(serialized_project_text(project).encode())
    if template.corrections and not delivery_only:
        if not project.selected_sequences:
            raise ValueError('Include a sequence before applying corrections, or use delivery settings only.')
        sources = _source_revision(project, sequences, project.selected_sequences, cancelled, check_path, verify=True)
        tools = list(template.corrections.tools)
        review = review_transfer(candidate, template.corrections, project.selected_sequences,
                                 tools, sequences, cancelled=cancelled)
        if _source_revision(project, sequences, project.selected_sequences, cancelled, check_path) != sources:
            raise ValueError('The photos changed while checking this template. Review it again.')
        digest.update(sources)
        candidate = review.candidate
        ids = {clip.reference: clip.id for clip in project.clips}
        for item in review.rows:
            if item.error or item.warning:
                issues.append({'clip_id': ids[item.ref], 'error': item.error, 'warning': item.warning})
            if item.changed:
                changes.append({'clip_id': ids[item.ref], 'tools': list(item.changed)})
    if candidate is not None and (warning := _preserved_rates(candidate)):
        issues.insert(0, warning)
    report = dict(compatible=candidate is not None, settings=fields, tools=tools, issues=issues, changes=changes)
    digest.update(json.dumps([template.to_dict(), report, delivery_only], sort_keys=True, allow_nan=False).encode())
    report['token'] = digest.hexdigest()
    return report, candidate


def template_action(session, action, name, directory=None, *, delivery_only=False, token=None, scope=None,
                    expected_revision=None):
    """Common CLI and automation contract. A changed project or template invalidates approval."""
    with session._lock:
        session._check_revision(expected_revision)
        if action not in ('save', 'review', 'apply'):
            raise ValueError('Choose save, review or apply for a project template.')
        if scope:
            scope.project(session.current)
            scope.sequences(session.sequences)
        if action == 'save':
            if token is not None or delivery_only:
                raise ValueError('Save a named template without a previous review.')
            ref = session.current.active_sequence or next(iter(session.current.selected_sequences), None)
            template = ProjectTemplate.capture(session.current, session.sequences, ref,
                                               check_path=scope.read if scope else None)
            save_template(name, template, directory, check_path=scope.write if scope else None)
            return {'message': f'Saved template {name}.', 'name': name}
        template = load_template(name, directory, check_path=scope.read if scope else None)
        report, candidate = review_template(session.current, session.sequences, template, delivery_only=delivery_only,
                                            check_path=scope.read if scope else None)
        if action == 'review':
            return dict(template=report, revision=session.revision)
        if not token or token != report['token'] or candidate is None:
            raise ValueError('Review this template again. Check incompatible tools or apply only the delivery settings.')
        session.commit(candidate, expected_revision=expected_revision)
        return dict(message='Applied project template.', revision=session.revision)
