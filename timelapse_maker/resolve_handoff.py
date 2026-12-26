"""Review and publish an independent, relocatable folder for Resolve. No Resolve API is used."""
from __future__ import annotations

from concurrent.futures import CancelledError
from dataclasses import dataclass, replace
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
from types import SimpleNamespace

from ._scratch import _MARKER, staged_output
from ._storage import OUTPUT_RESERVE_BYTES, _sync_directory, check_output_storage
from .delivery_options import ENCODER_FIELDS
from .engine import CODECS, RenderSettings, TimingMap
from .metadata import inspect_file
from .native import native_executable
from .package import _destination
from .persistent_queue import _PREFERENCES, _catalog, _digest, _encode, _selected_originals, _signature
from .photo_export import render_photos, review_photos
from .preferences import runtime_values, use_runtime_preferences
from .preview import output_size
from .project import PROJECT_VERSION, Project, SequenceRef, project_payload
from .relink import _check, capture_sources
from .rendering import (OutputReview, RenderResult, _output_identity, _run_destination, _source_frames, protect_project_files,
                        render_project, review_outputs, validate_project_sources)
from .resolve_interchange import Clock, FORMATS, write_interchange
from .size_estimate import estimate_bytes
from .temporal import active_repairs
from .variants import _proxy_scale, active, select


PROFILES = {'prores': ('prores_mov', 'prores_proxy_mov'), 'dnxhr': ('dnxhr_hqx_mov', 'dnxhr_lb_mov')}
EDITIONS = ('free', 'studio')


def _handoff_source(project):
    # A linked proxy's size is an encoding choice, not a crop or master canvas.
    parent = active(project).parent
    return select(project, parent) if parent else project


def delivery_project(project, profile, *, proxy=False):
    """Derive a single output from the independent edit without changing the live selection."""
    if not isinstance(profile, str) or profile not in PROFILES or type(proxy) is not bool:
        raise ValueError('Choose a ProRes or DNxHR handoff profile.')
    project = _handoff_source(project)
    source = project.settings
    defaults = RenderSettings()
    options = {key: getattr(defaults, key) for key in ENCODER_FIELDS}
    if not source.rate and source.output_fps not in (24, 25, 30, 48, 50, 60):
        raise ValueError('Choose a supported MOV clock first. Use an exact broadcast rate for fractional FPS. '
                         'Decimal rates such as 23.976 are preserved in your project.')
    if proxy:
        # Keep either orientation within a 1920-pixel long edge. A custom crop
        # or padded canvas must retain its exact aspect and scaling policy.
        options.update(scale='custom', custom_width=1920, custom_height=1920)
        if source.scale == 'custom' and source.custom_width and source.custom_height:
            options.update(custom_width=min(1920, source.custom_width), custom_height=min(1920, source.custom_height))
        else:
            options.update(scale_policy='limit')
        options.update(_proxy_scale(vars(source), options))
    elif source.scale != 'custom':
        options.update(scale='original', custom_width=None, custom_height=None, scale_policy='legacy')
    settings = replace(source, codec_id=PROFILES[profile][int(proxy)], crf=defaults.crf, output_basename='Timelapse',
                       timecode=source.timecode or '00:00:00:00', metadata_mode='none', metadata_comment='', **options)
    return replace(project, settings=settings, variants=(), active_variant='master')


@dataclass(frozen=True)
class HandoffPlan:
    project: Project
    sequences: tuple
    location: OutputReview
    profile: str
    edition: str
    proxies: bool
    photos: bool
    formats: tuple
    revision: int
    full_verification: bool
    preferences: tuple
    signature: tuple
    document: bytes
    token: str

    @property
    def destination(self):
        return self.location.paths[0]

    def summary(self):
        data = json.loads(self.document)
        count = len(data['assets'])
        master_sizes = sorted({tuple(a['size']) for a in data['assets']})
        proxy_sizes = sorted({tuple(a['proxy_size']) for a in data['assets'] if a['proxy_size']})
        statuses = dict.fromkeys(('mapped', 'excluded', 'ambiguous'), 0)
        for marker in data['markers']:
            statuses[marker['status']] += 1
        return dict(profile=self.profile, edition=self.edition, clips=len(data['clips']), frames=data['frames'],
                    rate=data['rate'], timecode=data['timecode'], masters=count, proxies=count if self.proxies else 0,
                    mode=data['mode'], master_codec=data['master_codec'], proxy_codec=data['proxy_codec'],
                    output_colour=data['output_colour'], sample_assets=data['assets'][:3], marker_status=statuses,
                    master_sizes=list(map(list, master_sizes[:3])), master_size_count=len(master_sizes),
                    proxy_sizes=list(map(list, proxy_sizes[:3])), proxy_size_count=len(proxy_sizes),
                    photos=data['frames'] if self.photos else 0, formats=data['formats'], warnings=data['warnings'],
                    markers=len(data['markers']), estimated_bytes=data['estimated_bytes'], token=self.token,
                    verification=data['verification'])


def _marker(identifier, clip_id, source, clock, timing=None, clip=None, repairs=()):
    item = dict(id=identifier, clip_id=clip_id, source_index=source, status='excluded', reason='clip excluded',
                asset_tick=None, assembly_tick=None, duration=0, timecode=None)
    if timing is None:
        return item
    position = timing.kept_position(source)
    if position is None:
        item['reason'] = 'trimmed or cut' if source < timing.source_count else 'outside source'
        return item
    tick = timing.source_tick(position)
    if tick >= timing.moving_frames or timing.source_index(tick) != source:
        item['reason'] = 'skipped by retiming'
        return item
    end = timing.source_tick(position + 1) if position + 1 < timing.trimmed_count else timing.moving_frames
    if end >= timing.moving_frames:
        end = timing.output_frames
    denoised = timing.settings.denoise_enabled and timing.settings.denoise_strength > 0
    ambiguous = source in repairs or denoised or any(strength for _, _, strength in timing.settings.temporal_effects)
    reason = 'replacement photo' if source in repairs else 'temporal effect' if ambiguous else (
        'held or repeated' if end - tick > 1 else '')
    record = clip['assembly_tick'] + tick
    return dict(item, status='ambiguous' if ambiguous else 'mapped', reason=reason,
                asset_tick=clip['asset_tick'] + tick, assembly_tick=record, duration=end - tick,
                timecode=clock.label(record))


def movie_label(summary, *, proxy=False):
    kind, plural = ('proxy', 'proxies') if proxy else ('master', 'masters')
    count = summary[plural]
    profile = CODECS[summary[kind + '_codec']].label.removesuffix(' MOV')
    sizes = summary[kind + '_sizes']
    total = summary[kind + '_size_count']
    dimensions = ' · '.join(f'{w} × {h}' for w, h in sizes)
    if total > len(sizes):
        dimensions += f' · {total - len(sizes)} more'
    return f'{count:,} {kind if count == 1 else plural} · {profile} · {dimensions}'


def _manifest(project, selected, profile, edition, proxies, photos, formats, revision, full, cancelled):
    warnings = []
    if active(project).parent:
        project = _handoff_source(project)
        warnings.append('A linked proxy is selected. The handoff uses the framing and canvas of its parent output.')
    master = delivery_project(project, profile)
    proxy = delivery_project(project, profile, proxy=True) if proxies else None
    validate_project_sources(master, selected, check_files=True, cancelled=cancelled)
    clock = Clock(Fraction(master.settings.rate or str(master.settings.output_fps)), master.settings.timecode)
    if edition == 'free':
        warnings.append('For Resolve Free on Linux, use a UHD or smaller timeline. Keep the master for reframing.')
    else:
        warnings.append('Check Studio codec support and proxy linking on this installation before editing.')
    if project.settings.codec_id.startswith(('h264', 'h265', 'av1')):
        warnings.append('For H.264, H.265 or AV1 projects on Linux, use ProRes or DNxHR masters. '
                        'Decoder support depends on edition, hardware and version.')
    if project.settings.scale == 'custom':
        warnings.append('The master keeps your custom canvas and scaling policy, including vertical framing.')
    if project.settings.output_range != 'auto':
        warnings.append('The MOV profiles use automatic output range. Check levels before grading.')
    if proxies:
        warnings.append('Check linked proxy frames against the original. If linking fails, generate proxies in Resolve.')
    if photos:
        warnings.append('The PNG estimate uses uncompressed RGB48. Actual size depends on the photographs.')
    clips, assets, markers, details, sizes = [], [], [], {}, {}
    ids = {clip.reference: clip.id for clip in project.clips}
    total = estimate = 0
    overrides = master.override_maps()
    combined = project.combine_sequences
    for sequence in selected:
        _check(cancelled)
        ref = SequenceRef.of(sequence)
        settings = master.settings_for(ref, overrides=overrides)
        timing = TimingMap(settings, sequence.frame_count)
        frames = timing.output_frames
        if frames > 10_000_000 or (combined or photos) and total + frames > 10_000_000:
            raise ValueError('Choose at most ten million frames per movie or corrected photo batch.')
        first = sequence.frames[settings.trim_start]
        if first not in sizes:
            header = inspect_file(first, cancelled=cancelled)
            sizes[first] = (header['width'], header['height'])
        size = output_size(settings, sizes[first])
        proxy_settings = proxy.settings_for(ref, overrides=overrides) if proxy else None
        proxy_size = output_size(proxy_settings, sizes[first]) if proxy else None
        for options, dimensions in ((settings, size), (proxy_settings, proxy_size)):
            if not options:
                continue
            if any(n % 2 for n in dimensions):
                raise ValueError('Use an even width and height for the master and proxy canvas.')
            nominal = estimate_bytes(options, *dimensions, frames, options.output_fps)
            if nominal is None:
                raise ValueError('Choose at least 256 × 120 pixels for DNxHR or use ProRes.')
            estimate += nominal
        if photos:
            estimate += (6 * size[0] * size[1] + 4096) * frames
        if not combined or not assets:
            stem = 'assembly' if combined else f'{len(assets)+1:04}-{ids[ref][:8]}'
            assets.append(dict(reel=f'T{len(assets)+1:07}', master=f'Masters/{stem}.mov', size=size, frames=0,
                               proxy=f'Proxies/{stem}.mov' if proxies else None, proxy_size=proxy_size))
        asset = assets[-1]
        if asset['size'] != size or asset['proxy_size'] != proxy_size:
            raise ValueError('Combined clips need matching canvases. Set a common custom size or use separate files.')
        clip = dict(clip_id=ids[ref], source_id=ids[ref.source_ref], asset=len(assets) - 1, asset_tick=asset['frames'],
                    assembly_tick=total, frames=frames, moving=timing.moving_frames, holds=timing.hold_frames,
                    source_frames=sequence.frame_count, input_fps=settings.input_fps, pieces=timing.pieces)
        clips.append(clip)
        details[ref] = (timing, clip, {row[0] for row in active_repairs(timing)})
        asset['frames'] += frames
        total += frames
    if len({a['size'] for a in assets}) > 1:
        warnings.append('Masters have different canvases. FCPXML uses the first size. Check timeline scaling after import.')
    if proxies and any(a['proxy_size'][0] * a['size'][1] != a['size'][0] * a['proxy_size'][1] for a in assets):
        warnings.append('Proxy dimensions round to even pixels. Check the edges before using proxies for framing.')
    if proxies and any(max(a['proxy_size']) >= max(a['size']) for a in assets):
        warnings.append('Some proxies keep the master dimensions. Check storage needs before continuing.')
    for ref, sources in project.markers:
        for source in sources:
            _check(cancelled)
            markers.append(_marker(f'M{len(markers)+1:04}', ids[ref], source, clock, *details.get(ref, ())))
    for state in ('excluded', 'ambiguous'):
        count = sum(marker['status'] == state for marker in markers)
        if count:
            warnings.append(f'{count} {state} marker(s) are listed in markers.csv and omitted from timeline markers.')
    if 'edl' in formats and (len(clips) > 999 or int(clock.label(total).split(':')[0]) >= 24):
        warnings.append('EDL omitted because this assembly exceeds 999 events or crosses the 24-hour clock.')
        formats = tuple(k for k in formats if k != 'edl')
    if 'edl' in formats and clock.rate > 30:
        warnings.append('High-frame-rate EDL support varies. Verify timecode or use FCPXML or OTIO.')
    if formats:
        warnings.append('Interchange files describe a trial video-only assembly. Check clip order and marker positions.')
    return dict(version=1, project_schema=PROJECT_VERSION, revision=revision, profile=profile, edition=edition,
                mode='combined' if combined else 'separate', rate=str(clock.rate), timecode=clock.timecode,
                master_codec=master.settings.codec_id, proxy_codec=proxy.settings.codec_id if proxy else None,
                output_colour=master.settings.output_colour, frames=total, clips=clips, assets=assets, markers=markers,
                photos='Photographs/manifest.json' if photos else None, marker_map='markers.csv', formats=formats,
                verification='full' if full else 'representative', estimated_bytes=estimate, warnings=warnings)


def _source_signature(project, cancelled, check_read, *, samples=False):
    scope = SimpleNamespace(read=check_read) if check_read else None
    return tuple(sorted(_signature(_selected_originals(project).values(), cancelled, scope, samples=samples).items()))


def review_handoff(project, sequences, destination, *, profile='prores', edition='free', proxies=True, photos=False,
                   formats=FORMATS, revision=0, project_path=None, full_verification=False, check_read=None,
                   check_write=None, cancelled=None):
    """Capture immutable project, original identities, outputs, timing and execution policy. No files are created."""
    _check(cancelled)
    if (edition not in EDITIONS or any(type(v) is not bool for v in (proxies, photos, full_verification))
            or type(revision) is not int or revision < 0):
        raise ValueError('Choose a supported edition, revision and handoff options.')
    if (not isinstance(formats, (tuple, list)) or any(k not in FORMATS for k in formats)
            or len(set(formats)) != len(formats)):
        raise ValueError('Choose each of EDL, FCPXML and OTIO at most once.')
    formats = tuple(formats)
    destination, parent_id = _destination(destination, check_write)
    path = Path(project_path).expanduser().resolve() if project_path else None
    if path and check_read:
        check_read(path)
    protect_project_files((destination,), path)
    location = OutputReview('', (destination,), (_output_identity(destination),), destination.parent, parent_id, path)
    if location.existing:
        raise FileExistsError('Choose an unused handoff folder.')
    selected = tuple(project.ordered_sequences(sequences))
    if not 1 <= len(selected) <= 10000:
        raise ValueError('Select between 1 and 10,000 clips for the handoff.')
    if sum(len(frames) for _, frames in project.markers) > 100_000:
        raise ValueError('Use at most 100,000 markers in one handoff.')
    if check_read:
        for sequence in selected:
            for frame in sequence.frames:
                _check(cancelled)
                check_read(frame)
    frozen = capture_sources(project, selected, cancelled, check_read)
    ids = {clip.reference: clip.id for clip in frozen.clips}
    catalog = _catalog(frozen, [ids[SequenceRef.of(item)] for item in selected])
    if catalog != selected:
        raise ValueError('The selected source photos differ from the saved edits. Relink or rescan first.')
    signature = _source_signature(frozen, cancelled, check_read, samples=True)
    data = _manifest(frozen, catalog, profile, edition, proxies, photos, formats, revision, full_verification, cancelled)
    snapshot = runtime_values()
    preferences = tuple((key, snapshot[key]) for key in _PREFERENCES)
    body = _encode(data)
    token = _digest(_encode([project_payload(frozen), signature, str(path), str(destination), parent_id,
                             preferences, formats, _digest(body)]))
    location.check(0)
    _check(cancelled)
    return HandoffPlan(frozen, catalog, location, profile, edition, proxies, photos, formats, revision,
                       full_verification, preferences, signature, body, token)


def _file_digest(path, cancelled, *, sync=True):
    """Hash the already verified file in bounded chunks for post-transfer comparison."""
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size < 1:
        raise ValueError('Handoff requires a verified private movie file.')
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise ValueError('The staged movie changed before transfer.')
        while block := stream.read(1024**2):
            _check(cancelled)
            digest.update(block)
        if sync:
            os.fsync(stream.fileno())
    after = path.lstat()
    if (not os.path.samestat(before, after) or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns or before.st_ctime_ns != after.st_ctime_ns):
        raise ValueError('The staged movie changed during transfer.')
    return digest.hexdigest(), before.st_size


class _HandoffStage:
    """Keep cleanup ownership separate from the revision checks needed for publication."""

    def __init__(self, cancelled):
        self.cancelled = cancelled
        self.root = None
        self.owned = {}
        self.verified = {}
        self.photos = None

    def remember(self, path, *, directory=False):
        info = path.lstat()
        valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        if not valid or not os.path.samestat(self.owned.setdefault(path, info), info):
            raise ValueError('A handoff file or folder changed during delivery.')

    def check(self, *paths):
        for path in paths:
            if not os.path.samestat(path.lstat(), self.owned[path]):
                raise ValueError('A handoff file or folder changed during delivery.')

    def mkdir(self, path):
        self.check(path.parent)
        path.mkdir(mode=0o700)
        self.remember(path, directory=True)

    def validate(self, folder):
        """Run after the last callback, immediately before the no-replace rename."""
        self.check(folder.parent, folder, folder.parent / _MARKER)
        for path, identity in self.verified.items():
            _check(self.cancelled)
            if _output_identity(path) != identity:
                raise ValueError('A staged output changed during delivery.')
        if self.photos:
            path, review, fingerprints = self.photos
            if _photo_identity(path, review, self.cancelled) != fingerprints:
                raise ValueError('A staged photograph changed during delivery.')

    def cleanup_safe(self, directory_fd):
        """A swapped or added file must survive cancellation and the next scratch sweep."""
        def known(directory, original):
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = original / entry.name
                    info = entry.stat(follow_symlinks=False)
                    if path not in self.owned or not os.path.samestat(info, self.owned[path]):
                        return False
                    if self.photos and path == self.photos[0]:
                        # A single digest covers all PNG identities, even for long sequences.
                        _, review, fingerprints = self.photos
                        if _photo_identity(Path(entry.path), review, None)[1] != fingerprints[1]:
                            return False
                    elif stat.S_ISDIR(info.st_mode) and not known(entry.path, path):
                        return False
            return True

        try:
            return self.root is not None and known(f'/proc/self/fd/{directory_fd}', self.root)
        except ValueError:
            return False


def _render_movies(plan, data, project, folder, work, runner, status, log, stage, *, proxy):
    from ._storage import publish_file
    group = 'Proxies' if proxy else 'Masters'
    key = 'proxy' if proxy else 'master'
    directory = work / group
    stage.mkdir(directory)
    target = folder / group
    stage.mkdir(target)
    completed = {}

    def record(path):
        if path not in completed:
            stage.remember(path)
            completed[path] = _output_identity(path)

    def progress(phase, index, *args):
        if phase == 'Completed':
            record(review.paths[index - 1])
        if status:
            status(phase, index, *args)

    _check(runner._cancelled.is_set)
    with staged_output(directory):
        review = review_outputs(project, plan.sequences, directory, '{prefix}')
        if review.existing or len(review.paths) != len(data['assets']):
            raise ValueError('Unexpected master or proxy outputs. Review the project before retrying.')
        result = render_project(project, plan.sequences, directory, runner, work / 'analysis', review=review,
                                name_template=review.template, full_verification=plan.full_verification,
                                status=progress, log=log)
    if result.completed == review.paths[:len(result.completed)]:
        for path in result.completed:
            record(path)
    _check(runner._cancelled.is_set)
    if not result.success or result.completed != review.paths:
        raise ValueError(result.message if not result.success else 'The renderer did not finish every movie.')
    for index, (source, asset) in enumerate(zip(result.completed, data['assets']), 1):
        _check(runner._cancelled.is_set)
        path = folder / asset[key]
        if status:
            status('Verifying', index, len(data['assets']), path.name, 0, None)
        _check(runner._cancelled.is_set)
        stage.check(folder.parent, work, directory, folder, target)
        if _output_identity(source) != completed[source]:
            raise ValueError('A verified movie changed before transfer.')
        publish_file(source, path, overwrite=False)
        # A same-volume move must keep the original verified inode.
        stage.owned[path] = stage.owned.pop(source)
        stage.remember(path)
        stage.verified[path] = _output_identity(path)
        asset[key + '_sha256'], asset[key + '_bytes'] = _file_digest(path, runner._cancelled.is_set)
    _sync_directory(target)


def _readme(data):
    lines = ['Timelapse Maker • Resolve file handoff', '',
             f"{data['frames']:,} frames at {data['rate']} fps. Start timecode {data['timecode']}.",
             'Create a timeline at the same rate. Import the MOV files in Masters first.',
             'The following list gives the clip order and each half-open range within its master.', '']
    for i, clip in enumerate(data['clips'], 1):
        start = clip['asset_tick']
        path = data['assets'][clip['asset']]['master']
        lines.append(f"{i:04}   {path}   [{start}, {start+clip['frames']})")
    lines += ['', 'Keep this folder together when moving media. Use manifest.json for hashes and frame counts.',
              'In markers.csv all frame indices are zero-based. Timecode refers to the assembly.',
              'Excluded markers have no output frame. Ambiguous markers identify replaced or mixed photographs.',
              'Change the original project to revise baked-in corrections, cuts, timing or framing.']
    if data['proxy_codec']:
        lines.append('Link files in Proxies to matching master names and check first, middle and last frames.')
    if data['photos']:
        lines.append('Photographs contains corrected PNG files for every output frame, including holds.')
    if data['formats']:
        lines += ['Import a single assembly file at a time into a test timeline. Relink to Masters if prompted.',
                  'EDL describes cuts only. FCPXML and OTIO include mapped markers. Audio and effects are omitted.']
    return '\n'.join([*lines, '', *data['warnings'], ''])


def _photo_identity(root, review, cancelled):
    """Detect changes to verified PNGs without retaining one record per output tick."""
    digest, owners = hashlib.sha256(), hashlib.sha256()
    def fingerprint(path, directory=False):
        _check(cancelled)
        info = path.lstat()
        valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        if not valid:
            raise ValueError('A staged photograph or folder changed during delivery.')
        digest.update(_encode([info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]))
        owners.update(_encode([info.st_dev, info.st_ino]))
    fingerprint(root, directory=True)
    if {entry.name for entry in root.iterdir()} != {'frames.csv', 'manifest.json', *(c.directory for c in review.clips)}:
        raise ValueError('Unexpected files appeared in the corrected photographs.')
    fingerprint(root / 'frames.csv')
    fingerprint(root / 'manifest.json')
    for clip in review.clips:
        directory = root / clip.directory
        fingerprint(directory, directory=True)
        with os.scandir(directory) as files:
            for number, _ in enumerate(files):
                _check(cancelled)
                if number >= clip.count:
                    raise ValueError('Unexpected files appeared in a corrected photograph sequence.')
        pattern = clip.pattern('png')
        for number in range(1, clip.count + 1):
            fingerprint(root / (pattern % number))
    return digest.digest(), owners.digest()


def _assemble(plan, folder, runner, status, log, check_read, check_write, stage):
    import tempfile
    cancelled = runner._cancelled.is_set
    data = json.loads(plan.document)
    stage.root = folder.parent
    stage.remember(stage.root, directory=True)
    stage.remember(stage.root / _MARKER)
    stage.mkdir(folder)
    work = Path(tempfile.mkdtemp(prefix='render-', dir=folder.parent))  # Owned by the outer scratch lease.
    stage.remember(work, directory=True)
    stage.mkdir(work / 'analysis')
    master = delivery_project(plan.project, plan.profile)
    for proxy in ((False, True) if plan.proxies else (False,)):
        _check(cancelled)
        plan.location.check(0)
        project = delivery_project(plan.project, plan.profile, proxy=True) if proxy else master
        _render_movies(plan, data, project, folder, work, runner, status, log, stage, proxy=proxy)
    if plan.photos:
        _check(cancelled)
        plan.location.check(0)
        destination = folder / 'Photographs'
        stage.check(stage.root, folder, work, work / 'analysis')
        with staged_output(folder):
            review = review_photos(master, plan.sequences, destination)
            result = render_photos(master, plan.sequences, destination, runner, work / 'analysis', review=review,
                                   status=status, log=log)
        if not result.success or result.completed != review.paths or review.count != data['frames']:
            raise ValueError(result.message if not result.success else 'The corrected photographs are incomplete.')
        stage.check(stage.root, folder)
        stage.remember(destination, directory=True)
        # Account for the nested job's complete tree before honoring a late cancel.
        stage.photos = destination, review, _photo_identity(destination, review, None)
        _check(cancelled)
        for name in ('manifest.json', 'frames.csv'):
            path = destination / name
            data['photo_' + path.stem + '_sha256'] = _file_digest(path, cancelled, sync=False)[0]
        _sync_directory(destination)
    stage.check(stage.root, folder)
    documents = {'markers.csv', *('assembly.' + f for f in data['formats'])}
    if any(os.path.lexists(folder / name) for name in documents):
        raise ValueError('Unexpected interchange files appeared in the handoff folder.')
    try:
        write_interchange(folder, data, cancelled)
    finally:
        # A cancelled writer can leave a partly filled CSV or assembly file.
        for name in documents:
            if os.path.lexists(folder / name):
                stage.remember(folder / name)
    with (folder / 'manifest.json').open('x', encoding='utf-8') as stream:
        stage.remember(folder / 'manifest.json')
        json.dump(data, stream, indent=2, allow_nan=False)
        stream.write('\n')
    with (folder / 'README.txt').open('x', encoding='utf-8') as stream:
        stage.remember(folder / 'README.txt')
        stream.write(_readme(data))
    expected = {'Masters', 'manifest.json', 'README.txt', *documents}
    if plan.photos:
        expected.add('Photographs')
    if plan.proxies:
        expected.add('Proxies')
    if {item.name for item in folder.iterdir()} != expected:
        raise ValueError('Unexpected files appeared in the handoff folder.')
    stage.verified[folder] = _output_identity(folder)
    for item in folder.iterdir():
        _check(cancelled)
        stage.check(item)
        stage.verified[item] = _output_identity(item)
        if item.name in ('Masters', 'Proxies', 'Photographs'):
            if not stat.S_ISDIR(item.lstat().st_mode):
                raise ValueError('A handoff directory changed during delivery.')
            if item.name != 'Photographs' and any(movie not in stage.verified for movie in item.iterdir()):
                raise ValueError('Unexpected movies appeared in the handoff folder.')
        else:
            with os.fdopen(os.open(item, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError('A handoff manifest changed during delivery.')
                os.fsync(stream.fileno())
    _sync_directory(folder)
    if status:
        status('Verifying', 1, 1, 'Handoff folder', 0, None)
    _destination(plan.destination, check_write)
    if _source_signature(plan.project, cancelled, check_read) != plan.signature:
        raise ValueError('Original photos changed during delivery. Review the handoff again.')
    plan.location.check(0)
    _check(cancelled)
    return 0


def publish_handoff(plan, runner, *, status=None, log=None, check_read=None, check_write=None):
    """Run the same reviewed and verified deliveries as Deliver, then publish the whole folder once."""
    cancelled = runner._cancelled.is_set
    destination = plan.destination
    try:
        _check(cancelled)
        if native_executable() is None:
            raise ValueError('The handoff requires the native renderer with movie verification.')
        with use_runtime_preferences(plan.preferences):
            current = review_handoff(plan.project, plan.sequences, destination, profile=plan.profile,
                                     edition=plan.edition, proxies=plan.proxies, photos=plan.photos,
                                     formats=plan.formats, revision=plan.revision, project_path=plan.location.project_path,
                                     full_verification=plan.full_verification, check_read=check_read,
                                     check_write=check_write, cancelled=cancelled)
            if current != plan:
                raise ValueError('The handoff changed after review. Review sources and destination again.')
            if shutil.disk_usage(destination.parent).free < plan.summary()['estimated_bytes'] + OUTPUT_RESERVE_BYTES:
                raise ValueError('The handoff needs room for its estimated media size and 5 GiB of free space.')
            check_output_storage(destination.parent)
            stage = _HandoffStage(cancelled)
            def execute(folder, existing):
                if existing:
                    raise FileExistsError('Use a new folder for the Resolve handoff.')
                return _assemble(plan, folder, runner, status, log, check_read, check_write, stage)
            warnings = []
            if _run_destination(plan.location, 0, runner, execute, cleanup_safe=stage.cleanup_safe,
                                validate_staged=stage.validate, warnings=warnings,
                                sources=_source_frames(plan.sequences, plan.project)):
                raise CancelledError()
    except (OSError, ValueError, RuntimeError, CancelledError) as error:
        stopped = cancelled() or isinstance(error, CancelledError)
        return RenderResult(success=False, cancelled=stopped, planned=(destination,), failed=destination,
                            message='Handoff cancelled.' if stopped else str(error))
    message = 'Handoff verified and published.'
    try:
        _sync_directory(destination.parent)
    except OSError:
        message = 'Handoff published. Directory sync failed and crash durability is unconfirmed.'
    return RenderResult(completed=(destination,), planned=(destination,), message=message + ''.join(warnings))
