"""Review evidence and source-frame decisions shared by the desktop and headless adapters.

A decision is anchored to a stable edit and zero-based source index. Only the existing
cuts, markers and correction tools affect the viewer and exports.
"""
from __future__ import annotations

from dataclasses import dataclass, replace


RULES = {
    'numbering': 'Missing numbers',
    'duplicate': 'Duplicate content',
    'interval': 'Capture interval',
    'exposure': 'Exposure change',
    'colour': 'Colour change',
    'motion': 'Sudden motion',
    'blur': 'Loss of detail',
    'obstruction': 'Obstruction',
    'shadow': 'Passing shadow',
    'dust': 'Persistent dark spot',
    'hot_pixel': 'Persistent bright spot',
}
ACTIONS = ('keep', 'mark', 'exclude', 'restore', 'spot', 'keyframe')
MAX_DECISIONS = 100_000


@dataclass(frozen=True)
class ReviewDecision:
    clip_id: str
    source_index: int
    rules: tuple[str, ...]
    action: str
    note: str = ''

    def __post_init__(self):
        if (not isinstance(self.clip_id, str) or type(self.source_index) is not int or self.source_index < 0
                or not isinstance(self.rules, tuple) or not 1 <= len(self.rules) <= len(RULES)
                or any(not isinstance(rule, str) or rule not in RULES for rule in self.rules)
                or len(set(self.rules)) != len(self.rules) or self.action not in ACTIONS
                or not isinstance(self.note, str) or len(self.note) > 400
                or any(not char.isprintable() for char in self.note)):
            raise ValueError('Invalid photo review decision.')


def validate_decisions(values, clips):
    if not isinstance(values, tuple) or len(values) > MAX_DECISIONS:
        raise ValueError('Store up to 100,000 photo review decisions in a project.')
    if not values:
        return
    by_id = {clip.id: clip for clip in clips}
    seen = set()
    for item in values:
        if not isinstance(item, ReviewDecision):
            raise ValueError('Invalid photo review decision.')
        clip = by_id.get(item.clip_id)
        key = item.clip_id, item.source_index
        if key in seen or not clip or clip.source and item.source_index >= len(clip.source.frames):
            raise ValueError('Review decisions require a unique, existing source photo in each edit.')
        seen.add(key)


def decode_decisions(raw, clips):
    if not isinstance(raw, (tuple, list)) or len(raw) > MAX_DECISIONS:
        raise ValueError('Invalid photo review history.')
    decisions = []
    for row in raw:
        if (not isinstance(row, dict) or set(row) - ReviewDecision.__dataclass_fields__.keys()
                or not {'clip_id', 'source_index', 'action', 'rules'} <= row.keys()
                or not isinstance(row['rules'], (tuple, list))):
            raise ValueError('Invalid photo review entry.')
        decisions.append(ReviewDecision(**dict(row, rules=tuple(row['rules']))))
    values = tuple(decisions)
    validate_decisions(values, clips)
    return values


def duplicate_decisions(values, original, duplicate):
    return values + tuple(replace(row, clip_id=duplicate) for row in values if row.clip_id == original)


WORKFLOWS = {
    'artwork': ('Artwork', 'Check the canvas, passing shadows, obstructions and drawing progress.',
                ('lock', 'reference', 'progress')),
    'landscape': ('Landscape', 'Retain gradual light changes and smooth moving water or sky.',
                  ('light', 'smooth')),
    'construction': ('Long-term construction', 'Check missing photos, capture intervals, alignment and outliers.',
                     ('lock', 'interval')),
}
FEATURES = {
    'lock': ('Lock the camera', 'Enable Stabilize in Lock mode. Existing tracking areas are preserved.'),
    'reference': ('Mark the comparison photo', 'Add a marker at the chosen reference, or the final photograph.'),
    'progress': ('Pace by visible progress', 'Replace the speed curve using changes between adjacent previews.'),
    'light': ('Protect natural light changes', 'Set Deflicker to nine photos at 45% and reject moving areas.'),
    'smooth': ('Smooth water and sky', 'Average three adjacent photos at 35% across the frame. Check for moving subjects.'),
    'interval': ('Normalize capture intervals', 'Replace the speed curve using strictly increasing camera times.'),
}
DEFAULT_RULES = {
    'artwork': tuple(RULES),
    'landscape': ('numbering', 'duplicate', 'interval', 'exposure', 'colour', 'motion', 'blur', 'dust', 'hot_pixel'),
    'construction': ('numbering', 'duplicate', 'interval', 'motion', 'exposure', 'colour', 'blur', 'obstruction'),
}


def _unique(values, allowed, label):
    if (not isinstance(values, (tuple, list)) or any(not isinstance(item, str) or item not in allowed for item in values)
            or len(values) != len(set(values))):
        raise ValueError(f'Choose each available {label} once.')
    return tuple(values)


@dataclass(frozen=True)
class ReviewOptions:
    workflow: str
    rules: tuple[str, ...]
    reference: int
    policy: str
    automatic_rules: tuple[str, ...]
    exclude_duplicates: bool


def options(count, *, workflow='artwork', rules=None, reference=None, policy=None, automatic_rules=None,
            exclude_duplicates=None, preferences=None):
    if preferences is None:
        from .preferences import runtime_values
        preferences = runtime_values()
    if not isinstance(workflow, str) or workflow not in WORKFLOWS:
        raise ValueError('Choose Artwork, Landscape or Long-term construction.')
    rules = DEFAULT_RULES[workflow] if rules is None else _unique(rules, RULES, 'review rule')
    if not rules:
        raise ValueError('Select at least one photo review rule.')
    if reference is None:
        reference = count - 1
    if type(reference) is not int or not 0 <= reference < count:
        raise ValueError('Choose an existing comparison photo.')
    if policy is None:
        policy = preferences.get('review-policy', 'suggest')
    if policy not in ('report', 'suggest', 'automatic'):
        raise ValueError('Choose report, suggest or automatic.')
    if automatic_rules is None:
        automatic_rules = list(filter(None, preferences.get('review-automatic-rules', '').split(',')))
    automatic_rules = _unique(automatic_rules, RULES, 'automatic rule')
    if exclude_duplicates is None:
        exclude_duplicates = preferences.get('review-exclude-duplicates', False)
    if type(exclude_duplicates) is not bool:
        raise ValueError('Choose whether to exclude exact duplicates.')
    return ReviewOptions(workflow, rules, reference, policy, automatic_rules, exclude_duplicates)


def _fingerprint(value):
    import hashlib
    import json
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()).hexdigest()


def _context(project, catalog, clip_id, cancelled, check_path, *, samples=False):
    from .project import SequenceRef, project_payload
    from .relink import _check, _stamp, recorded_source_matches
    clip = next((entry for entry in project.clips if entry.id == clip_id), None)
    if not clip or not clip.source:
        raise ValueError('Choose a recorded clip with an available photo sequence.')
    sequence = next((item for item in catalog if SequenceRef.of(item) == clip.reference), None)
    if (not sequence or sequence.frame_count != len(clip.source.frames)
            or any(path != sequence.directory / name for path, (name, _) in zip(sequence.frames, clip.source.frames))):
        raise ValueError('The selected clip is offline or its original photo list changed. Relink it first.')
    stamps = []
    for path in sequence.frames:
        _check(cancelled)
        try:
            stamps.append(_stamp(path, check_path))
        except PermissionError:
            raise
        except OSError as error:
            raise ValueError(f'{path.name} is unavailable. Reconnect or relink the sequence and review it again.') from error
    if samples and not recorded_source_matches(clip, cancelled, check_path):
        raise ValueError('The original photos changed. Review sources and relink them first.')
    boundary = [(item.first_number, item.frame_count) for item in catalog
                if (item.directory, item.prefix, item.suffix, item.digits) ==
                   (sequence.directory, sequence.prefix, sequence.suffix, sequence.digits)]
    identity = _fingerprint([clip_id, project_payload(project), stamps, boundary])
    return sequence, stamps, identity


def _verify_identity(project, catalog, clip_id, expected, *, check_path=None, cancelled=None):
    _, _, identity = _context(project, catalog, clip_id, cancelled, check_path)
    if identity != expected:
        raise ValueError('The project or photos changed. Review this clip again.')


def _end_holds(project, reference, timing):
    """A shared cut can change the last tick on an output with a different rate."""
    from .engine import TimingMap
    from .variants import rows, select
    if not timing.settings.hold_seconds:
        return
    rates = set()
    for output in rows(project):
        # A proxy uses its parent's clock. Retained photo sequences omit holds.
        if output.parent or (output.kind == 'photos' and output.mode == 'retained'):
            continue
        fps = dict(output.state.options)['output_fps'] if output.state else timing.settings.output_fps
        if fps in rates:
            continue
        rates.add(fps)
        clock = timing if fps == timing.settings.output_fps else TimingMap(
            select(project, output.id).settings_for(reference), timing.source_count)
        if clock.hold_frames:
            yield clock.settings, clock.source_index(clock.moving_frames - 1)


@dataclass(frozen=True)
class Review:
    clip_id: str
    options: ReviewOptions
    identity: str
    token: str
    names: tuple[str, ...]
    findings: tuple
    samples: tuple
    changes: tuple[float, ...]
    timestamps: tuple
    warnings: tuple[str, ...]

    def features(self):
        items = []
        for feature in WORKFLOWS[self.options.workflow][2]:
            title, effect = FEATURES[feature]
            reason = ''
            if feature == 'reference':
                effect = f'Add a marker on {self.names[self.options.reference]}.'
            if feature == 'progress' and (not self.changes or not any(self.changes)):
                reason = 'Requires visible change between photographs. Include a visual review rule.'
            if feature == 'interval' and (len(self.timestamps) < 2 or None in self.timestamps
                    or any(b <= a for a, b in zip(self.timestamps, self.timestamps[1:]))):
                reason = 'Requires reliable increasing camera times. Include the capture interval rule.'
            items.append(dict(id=feature, title=title, effect=effect, unavailable=reason))
        return items

    def summary(self, *, offset=0, limit=None):
        from dataclasses import asdict
        if type(offset) is not int or offset < 0 or limit is not None and (type(limit) is not int or limit < 1):
            raise ValueError('Choose a non-negative review offset and positive limit.')
        rows = []
        for row in self.findings[offset:None if limit is None else offset + limit]:
            i = row.source_index
            rows.append(dict(asdict(row), name=self.names[i], previous=self.names[i-1] if i else None,
                             following=self.names[i+1] if i + 1 < len(self.names) else None))
        return dict(clip_id=self.clip_id, token=self.token, options=asdict(self.options), frames=len(self.names),
                    finding_count=len(self.findings), offset=offset, findings=rows, features=self.features(),
                    warnings=list(self.warnings))

    def verify(self, project, catalog, *, check_path=None, cancelled=None):
        _verify_identity(project, catalog, self.clip_id, self.identity, check_path=check_path, cancelled=cancelled)

    def automatic_choices(self, project):
        from .engine import TimingMap
        if self.options.policy != 'automatic' or not self.options.automatic_rules:
            raise ValueError('Automatic review requires explicit automatic mode and chosen rules.')
        clip = next(item for item in project.clips if item.id == self.clip_id)
        settings = project.settings_for(clip.reference)
        timing = TimingMap(settings, len(self.names))
        handled = {item.source_index for item in project.review_decisions if item.clip_id == self.clip_id}
        protected = set(project.markers_for(clip.reference))
        if self.options.workflow == 'artwork':
            protected.add(self.options.reference)
        holds = tuple(_end_holds(project, clip.reference, timing))
        protected.update(held for _, held in holds)
        protected.update((settings.stabilize_reference, settings.color_drift_reference))
        for nodes in (settings.ramp_nodes, settings.color_drift_nodes,
                      settings.color_drift_tint_nodes, settings.stabilize_nodes):
            protected.update(node[0] for node in nodes)
        for target, _, left, right in settings.gap_repairs:
            protected.update((target, left, right))
        decisions = {}
        for row in self.findings:
            i = row.source_index
            if (i in handled or row.rule not in self.options.automatic_rules or row.confidence < .8
                    or timing.kept_position(i) is None):
                continue
            action = 'mark'
            if (row.rule == 'duplicate' and row.confidence == 1 and self.options.exclude_duplicates
                    and i not in protected and row.match_index is not None and timing.kept_position(row.match_index) is not None):
                action = 'exclude'
            if i not in decisions or action == 'exclude':
                decisions[i] = dict(source_index=i, rule=row.rule, action=action)
        if holds:
            # At different frame rates, cutting even an earlier duplicate can move
            # a different photo onto the last output tick. Leave those cuts for review.
            cuts = {i for i, choice in decisions.items() if choice['action'] == 'exclude'}
            if cuts:
                changes, _, edited = _cuts(settings, len(self.names), cuts, set())
                for output, held in holds:
                    after = edited if output is settings else TimingMap(replace(output, **changes), len(self.names))
                    if after.source_index(after.moving_frames - 1) != held:
                        for i in cuts:
                            decisions[i]['action'] = 'mark'
                        break
        return list(decisions.values())


def analyze(project, catalog, clip_id, *, runner, root=None, progress=None, check_path=None, **settings):
    from dataclasses import asdict
    from .review_analysis import measure
    from .relink import _check
    cancelled = runner._cancelled.is_set
    catalog = tuple(catalog)
    sequence, stamps, identity = _context(project, catalog, clip_id, cancelled, check_path, samples=True)
    opts = options(sequence.frame_count, **settings)
    def advance(phase, index):
        _check(cancelled)
        if progress:
            progress(phase, index, sequence.frame_count)
    rows, samples, changes, times, warnings = measure(sequence, catalog, stamps, opts.rules, opts.workflow,
                                                      runner, root, advance, check_path)
    _check(cancelled)
    token = _fingerprint([1, identity, asdict(opts), [asdict(row) for row in rows], changes, times])
    review = Review(clip_id, opts, identity, token, tuple(path.name for path in sequence.frames),
                    rows, samples, changes, times, warnings)
    review.verify(project, catalog, check_path=check_path, cancelled=cancelled)
    return review


def remap_variants(project, clip_id, old, updated):
    """Prepare a tool transfer that supplies the active framing separately."""
    from .cuts import piece_mapping
    from .operations import remap_outputs
    return replace(project, variants=remap_outputs(project, {clip_id: piece_mapping(old, updated)}))


def _cuts(settings, count, exclude, restore):
    """Preserve neighbouring cuts, surviving blade boundaries and piece-specific transforms."""
    from .engine import TimingMap
    old = TimingMap(settings, count)
    first, last = settings.trim_start, old.last_source
    if any(not first <= i <= last for i in exclude | restore):
        raise ValueError('Only photos inside the trimmed range can be excluded or restored.')
    removed = {i for start, end in settings.trim_cuts for i in range(start, end)}
    if not restore <= removed or exclude & removed:
        raise ValueError('Exclude a kept photo or restore a cut photo. Check the current trim.')
    removed = (removed | exclude) - restore
    ranges = []
    for i in sorted(removed):
        if ranges and ranges[-1][1] == i:
            ranges[-1] = ranges[-1][0], i + 1
        else:
            ranges.append((i, i + 1))
    # Separate restored material so it never inherits an unrelated piece override.
    splits = {*settings.trim_splits, *(edge for pair in settings.trim_cuts for edge in pair)}
    splits = tuple(sorted(i for i in splits if first < i <= last and i not in removed and i - 1 not in removed))
    proposed = replace(settings, trim_cuts=tuple(ranges), trim_splits=splits)
    updated = TimingMap(proposed, count)
    return dict(trim_cuts=tuple(ranges), trim_splits=splits), old, updated


def _apply_workflow(settings, count, review, features, changes, markers):
    allowed = {entry['id']: entry for entry in review.features()}
    for key in _unique(features, allowed, 'workflow setting'):
        if allowed[key]['unavailable']:
            raise ValueError(allowed[key]['unavailable'])
        if key == 'lock':
            changes.update(stabilize_enabled=True, stabilize_smoothing=0)
        elif key == 'reference':
            markers.add(review.options.reference)
        elif key == 'light':
            changes.update(deflicker_enabled=True, deflicker_window=9, deflicker_strength=.45, deflicker_reject_motion=True)
        elif key == 'smooth':
            if 'temporal_effects' not in settings.__dataclass_fields__:
                raise ValueError('Temporal smoothing requires a worker with temporal effects.')
            effects = {item[0]: item for item in settings.temporal_effects}
            effects['average'] = ('average', 3, .35)
            changes.update(temporal_effects=tuple(effects.values()))
        elif key in ('progress', 'interval'):
            from .pacing import paced_timing
            paced = paced_timing(replace(settings, **changes), count,
                                 review.changes if key == 'progress' else review.timestamps, mode=key)
            for field in ('retime_enabled', 'retime_preset', 'retime_nodes', 'retime_speed'):
                changes[field] = getattr(paced, field)


def _suggest_node(settings, changes, row):
    from .deflicker import ev_anchors
    from .stabilize import node_delta
    field, amount = row.curve
    original = getattr(settings, field)
    nodes = dict(changes.get(field, original))
    i = row.source_index
    if i in dict(original):
        raise ValueError('A keyframe already exists here. Adjust it in the curve editor.')
    # Preserve the old curve on both sides, including between existing manual
    # nodes. Adjacent suggestions must all start from the same unmodified curve.
    start = settings.trim_start
    count = settings.trim_end - start + 1
    anchors = ev_anchors(original, start, count)
    nodes[i] = node_delta(anchors, 0, i - start, count) + amount
    for anchor in (i - 1, i + 1):
        if start <= anchor <= settings.trim_end:
            nodes.setdefault(anchor, node_delta(anchors, 0, anchor - start, count))
    changes[field] = tuple(sorted(nodes.items()))
    changes['ramp_enabled' if field == 'ramp_nodes' else 'color_drift_enabled'] = True


def candidate(project, catalog, review, choices=(), *, features=(), automatic=False, check_path=None, cancelled=None):
    """Prepare a validated batch on an isolated session. The caller commits this candidate once."""
    from .engine import TimingMap
    from .operations import ProjectSession, apply_edit
    from .relink import _check
    if review.options.policy == 'report':
        raise ValueError('Report-only review cannot modify a project. Switch to approval mode and review again.')
    if type(automatic) is not bool or not isinstance(choices, (list, tuple)) or len(choices) > len(review.names):
        raise ValueError('Choose one decision per photo.')
    catalog = tuple(catalog)
    review.verify(project, catalog, cancelled=cancelled, check_path=check_path)
    if automatic:
        if features or choices:
            raise ValueError('Keep automatic rules separate from manual decisions and workflow settings.')
        choices = review.automatic_choices(project)
        if not choices:
            return project
    elif not choices and not features:
        raise ValueError('Choose a decision or a workflow setting to apply.')
    evidence = {}
    for item in review.findings:
        evidence.setdefault(item.source_index, {})[item.rule] = item
    clip = next(item for item in project.clips if item.id == review.clip_id)
    settings = project.settings_for(clip.reference)
    count = len(review.names)
    timing = TimingMap(settings, count)
    markers = set(project.markers_for(clip.reference))
    decisions = {(item.clip_id, item.source_index): item for item in project.review_decisions}
    exclude, restore, decided = set(), set(), set()
    changes = {}
    for value in choices:
        _check(cancelled)
        if not isinstance(value, dict) or set(value) - {'source_index', 'action', 'note', 'rule'}:
            raise ValueError('Choose a source index, action and optional rule or note.')
        index, action, rule = value.get('source_index'), value.get('action'), value.get('rule')
        if type(index) is not int or index in decided or index not in evidence or action not in ACTIONS:
            raise ValueError('Choose one supported decision per flagged photo.')
        decided.add(index)
        rows = evidence[index]
        if rule is not None and (not isinstance(rule, str) or rule not in rows):
            raise ValueError('Choose a rule detected on this photograph.')
        chosen = (rows[rule],) if rule else tuple(rows.values())
        if action in ('spot', 'keyframe'):
            proposals = tuple(item for item in chosen if (item.spot if action == 'spot' else item.curve))
            if len(proposals) > 1:
                raise ValueError('Several corrections are available for this photo. Choose the specific review rule.')
            chosen = proposals
        if action == 'exclude':
            exclude.add(index)
        elif action == 'restore':
            restore.add(index)
        elif action == 'mark':
            markers.add(index)
        elif action == 'spot':
            spot = next((item.spot for item in chosen if item.spot), None)
            if not spot:
                raise ValueError('Choose a detected spot and confirm it at full resolution.')
            spots = changes.get('spots', settings.spots)
            changes.update(spots=spots if spot in spots else (*spots, spot), spots_enabled=True)
        elif action == 'keyframe':
            node = next((item for item in chosen if item.curve), None)
            if not node or timing.kept_position(index) is None:
                raise ValueError('Choose a kept photo with a suggested exposure or colour keyframe.')
            _suggest_node(replace(settings, trim_end=timing.last_source), changes, node)
        decisions[(clip.id, index)] = ReviewDecision(clip.id, index, tuple(item.rule for item in chosen),
                                                      action, value.get('note', ''))
    patch = {'clip': clip.id}
    if exclude or restore:
        # Match Pacing's Skip and Restore. A replacement at the chosen photo
        # cannot survive the two section boundaries added when restoring it.
        chosen = exclude | restore
        repairs = tuple(row for row in settings.gap_repairs if row[0] not in chosen)
        if repairs != settings.gap_repairs:
            changes['gap_repairs'] = repairs
        cuts, _, _ = _cuts(replace(settings, gap_repairs=repairs), count, exclude, restore)
        changes.update(cuts)
    _apply_workflow(settings, count, review, features, changes, markers)
    if changes:
        patch['timing'] = changes
    if markers != set(project.markers_for(clip.reference)):
        patch['markers'] = {'set': sorted(markers)}
    temp = ProjectSession(project)
    temp.set_catalog(catalog)
    if temp.current != project:
        raise ValueError('The sequence list changed. Review the clip again before applying decisions.')
    if len(patch) > 1:
        apply_edit(temp, patch)
    proposed = replace(temp.current, review_decisions=tuple(decisions.values()))
    review.verify(project, catalog, cancelled=cancelled, check_path=check_path)
    return proposed
