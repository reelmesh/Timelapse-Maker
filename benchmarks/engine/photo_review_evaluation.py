"""Score fully labelled rules against a complete review without opening or editing the photographs."""
import argparse
import json
from pathlib import Path

from timelapse_maker.engine import Sequence
from timelapse_maker.frame_review import DEFAULT_RULES, RULES, WORKFLOWS
from timelapse_maker.review_analysis import Sample, _numbering, _timestamps, _visual


def _counts(expected, observed):
    return dict(expected=len(expected), matches=len(expected & observed), misses=len(expected - observed),
                false_alarms=len(observed - expected))


def score(review, labels):
    """Score only exhaustively labelled rules. A frame can have several independent findings."""
    if not isinstance(review, dict) or not isinstance(labels, dict) or not isinstance(review.get('options'), dict):
        raise ValueError('Provide a review and a label document.')
    options = review['options']
    workflow, frames = options.get('workflow'), review.get('frames')
    if (not isinstance(workflow, str) or workflow not in WORKFLOWS or type(frames) is not int or frames < 1
            or not isinstance(review.get('clip_id'), str) or not review['clip_id']
            or labels.get('clip_id') != review['clip_id'] or labels.get('workflow') != workflow
            or type(labels.get('frames')) is not int or labels['frames'] != frames
            or 'token' in labels and (not isinstance(labels['token'], str) or labels['token'] != review.get('token'))):
        raise ValueError('The labels must match the reviewed clip, workflow, frame count and any supplied token.')
    findings, reviewed = review.get('findings'), options.get('rules')
    if (not isinstance(findings, list) or type(review.get('finding_count')) is not int
            or review.get('offset') != 0 or len(findings) != review['finding_count']
            or not isinstance(reviewed, (tuple, list)) or not reviewed
            or any(not isinstance(rule, str) or rule not in RULES for rule in reviewed)):
        raise ValueError('Use the complete review, including all findings, from review-photos --json.')
    rules = labels.get('rules')
    if not isinstance(rules, dict) or not rules or not rules.keys() <= set(reviewed):
        raise ValueError('Provide labels for at least one rule selected in the review.')
    def index(value):
        if type(value) is not int or not 0 <= value < frames:
            raise ValueError('Choose a zero-based source index within the reviewed clip.')
        return value
    expected, observed = set(), set()
    for rule, indices in rules.items():
        if not isinstance(indices, list) or len(indices) != len({index(i) for i in indices}):
            raise ValueError('Supply a list of distinct photo indices per labelled rule.')
        expected.update((i, rule) for i in indices)
    for item in findings:
        if not isinstance(item, dict) or item.get('rule') not in reviewed:
            raise ValueError('The report includes a finding outside the reviewed rules.')
        i = index(item.get('source_index'))
        if item['rule'] in rules:
            observed.add((i, item['rule']))
    def examples(rows):
        return [dict(source_index=i, rule=rule) for i, rule in sorted(rows)[:50]]
    by_rule = {rule: _counts({i for i, key in expected if key == rule}, {i for i, key in observed if key == rule})
               for rule in sorted(rules)}
    return dict(workflow=workflow, frames=frames, **_counts(expected, observed), by_rule=by_rule,
                missed_examples=examples(expected - observed), false_alarm_examples=examples(observed - expected))


def _sample(level, patch=None):
    rgb = bytes([level] * 3) if isinstance(level, int) else bytes(level)
    pixels = bytearray(rgb * (32 * 18))
    if patch:
        for y in range(5, 13):
            for x in range(11, 19):
                position = 3 * (32 * y + x)
                pixels[position:position + 3] = bytes(patch)
    return Sample(bytes(pixels), 32, 18, (32, 18))


def _fixture(workflow, samples, labels, extra=()):
    rules = DEFAULT_RULES[workflow]
    evidence, _ = _visual(samples, set(rules), workflow, None)
    rows = [dict(rule=row.rule, source_index=row.source_index) for row in (*evidence, *extra)]
    source = dict(clip_id='synthetic', frames=len(samples))
    review = dict(**source, options=dict(workflow=workflow, rules=rules), offset=0,
                  findings=rows, finding_count=len(rows))
    return score(review, dict(**source, workflow=workflow, rules=labels))


def synthetic():
    """Pre-labelled evidence checks using reduced RGB inputs and known camera events."""
    artwork = [_sample(180)] * 13
    artwork[1] = _sample(180, (100, 100, 100))  # passing neutral shadow
    artwork[4] = _sample(180, (230, 60, 30))    # temporary coloured obstruction
    artwork[7] = _sample(180, (160, 160, 160))  # deliberately faint shadow
    artwork[10:] = [_sample(180, (40, 40, 40))] * 3  # permanent paint
    landscape = [_sample(90 + 3 * i) for i in range(15)]
    landscape[3] = _sample(155)                 # accidental flash
    landscape[7] = _sample((170, 104, 65))     # incorrect colour balance
    landscape[11] = _sample(78)                 # genuine brief cloud, keep it
    # A bright wall moves to the opposite half of the frame with unchanged mean exposure.
    def wall(left, right):
        return Sample((bytes([left] * 48) + bytes([right] * 48)) * 18, 32, 18, (32, 18))
    construction = [wall(60, 180)] * 4 + [wall(180, 60)] * 6
    clock = _timestamps((0, 5, 10, 15, 20, 45, 50, 55, 49, 54))
    def take(first, count):
        names = tuple(Path(f'IMG{i:04}.png') for i in range(first, first + count))
        return Sequence(Path('.'), 'IMG', '.png', first, 4, names)
    current = take(8, len(construction))
    gaps = _numbering(current, (take(1, 6), current))
    return [_fixture('artwork', artwork, dict(shadow=[1, 7], obstruction=[4])),
            _fixture('landscape', landscape, dict(exposure=[3], colour=[7])),
            _fixture('construction', construction, dict(motion=[4], interval=[5, 8], numbering=[0]),
                     (*clock, *gaps))]


def _read(path):
    limit = 32 * 1024**2
    if not path.is_file():
        raise ValueError('Choose a regular local JSON file.')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('Use UTF-8 JSON files up to 32 MiB each.')
    return json.loads(raw)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--synthetic', action='store_true', help='Run three labelled, low-resolution fixtures.')
    source.add_argument('--review', type=Path, help='Complete review-photos JSON report.')
    parser.add_argument('--labels', type=Path, help='Human labels for the same clip and rules.')
    args = parser.parse_args(argv)
    if bool(args.review) != bool(args.labels):
        parser.error('Use --review and --labels together.')
    try:
        results = synthetic() if args.synthetic else [score(_read(args.review), _read(args.labels))]
    except (ValueError, OSError, RecursionError) as error:
        parser.error(str(error))
    print(json.dumps(dict(synthetic=args.synthetic, results=results), indent=2))


if __name__ == '__main__':
    main()
