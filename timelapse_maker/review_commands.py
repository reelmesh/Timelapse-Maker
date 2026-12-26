"""Headless review shares evidence, policy and the one-step project edit with the desktop."""
from concurrent.futures import CancelledError
import argparse
import json
import os
from pathlib import Path
import signal
import sys

from .frame_review import FEATURES, RULES, WORKFLOWS, analyze, candidate
from .runner import StillRunner


def add_arguments(commands):
    pace = commands.add_parser('pace', help='Review timing changes. Repeat with --token to save the reviewed edit.')
    pace.add_argument('path', type=Path)
    pace.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
    pace.add_argument('--clip', required=True, help='Clip UUID from inspect --json.')
    pace.add_argument('--mode', choices=('manual', 'progress', 'interval', 'adaptive', 'repair'), default='manual')
    pace.add_argument('--target-seconds', type=float, help='Total target duration, including the fixed hold.')
    pace.add_argument('--keep', type=int, help='Number of photographs to retain for adaptive pacing.')
    pace.add_argument('--frame', type=int, help='Zero-based source frame to repair.')
    pace.add_argument('--method', choices=('previous', 'next', 'blend', 'skip', 'restore'))
    pace.add_argument('--changes', type=Path, help='Optional JSON file of per-frame changes or absolute camera times.')
    pace.add_argument('--effects', help='JSON array of [name, window, strength] effects. Use [] to clear.')
    pace.add_argument('--token', help='Confirmation token from the preview with these same settings.')
    pace.add_argument('--cache-dir', type=Path)
    pace.add_argument('--save-as', type=Path)
    pace.add_argument('--allow-upgrade', action='store_true')
    for name in ('review-photos', 'review-apply'):
        applying = name == 'review-apply'
        command = commands.add_parser(name, help='Apply reviewed photo decisions and workflow settings.'
                                      if applying else 'Check one clip for suspect photographs without editing it.')
        command.add_argument('path', type=Path)
        command.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
        command.add_argument('--clip', required=True, help='Clip UUID from inspect --json.')
        command.add_argument('--workflow', choices=tuple(WORKFLOWS), default='artwork')
        command.add_argument('--rule', choices=tuple(RULES), action='append', help='Repeat for each rule to check.')
        command.add_argument('--reference', type=int, help='Zero-based comparison photo. Defaults to the last photo.')
        command.add_argument('--policy', choices=('report', 'suggest', 'automatic'), help='Defaults to Preferences.')
        command.add_argument('--automatic-rule', choices=tuple(RULES), action='append',
                             help='Choose a rule for explicit automatic marking. Repeat as needed.')
        command.add_argument('--exclude-duplicates', action=argparse.BooleanOptionalAction, default=None,
                             help='When automatic duplicate checks are selected, exclude exact repeats instead of marking.')
        command.add_argument('--cache-dir', type=Path, help='Directory for reduced photo measurements.')
        if applying:
            command.add_argument('--token', required=True, help='Token from review-photos with identical options.')
            command.add_argument('--choices', type=Path, help='JSON array of source_index, action, optional rule and note.')
            command.add_argument('--feature', action='append', choices=tuple(FEATURES), help='Apply a reviewed workflow setting.')
            command.add_argument('--automatic', action='store_true', help='Apply only selected automatic rules.')
            command.add_argument('--save-as', type=Path)
            command.add_argument('--allow-upgrade', action='store_true', help='Keep an older-format backup before replacing.')


def dispatch(args, session, emit):
    root = args.cache_dir or Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'timelapse-maker' / 'analyses'
    runner = StillRunner()
    def progress(phase, index, count):
        if index in (1, count) or index % 100 == 0:
            row = dict(phase=phase, frame=index, total=count)
            print(json.dumps(row) if args.json else f'{phase} · {index}/{count}', file=sys.stderr)
    previous = signal.signal(signal.SIGINT, lambda *_: runner.cancel())
    try:
        if args.command == 'pace':
            from .operations import pacing_plan
            changes = ()
            if args.changes is not None:
                with args.changes.expanduser().open('rb') as handle:
                    raw = handle.read(4 * 1024**2 + 1)
                if len(raw) > 4 * 1024**2:
                    raise ValueError('The source measurement file exceeds 4 MiB.')
                changes = json.loads(raw)
            elif args.mode in ('progress', 'adaptive', 'interval'):
                evidence = analyze(session.current, session.sequences, args.clip, runner=runner, root=root.expanduser(),
                                   rules=['interval' if args.mode == 'interval' else 'motion'], policy='report',
                                   progress=progress)
                changes = evidence.timestamps if args.mode == 'interval' else evidence.changes
            result = pacing_plan(session, args.clip, token=args.token, mode=args.mode, changes=changes,
                                 target_seconds=args.target_seconds, keep=args.keep, frame=args.frame,
                                 method=args.method, effects=json.loads(args.effects) if args.effects is not None else None)
            if result is None:
                if runner._cancelled.is_set():
                    raise KeyboardInterrupt
                if args.save_as is not None and args.save_as.expanduser().resolve() == session.file.path:
                    raise ValueError('Choose a different file for Save As.')
                session.save(args.save_as, allow_upgrade=args.allow_upgrade)
                result = session.inspect()
            emit(result, args.json)
            return 0
        review = analyze(session.current, session.sequences, args.clip, runner=runner, root=root.expanduser(),
                         workflow=args.workflow, rules=args.rule, reference=args.reference, policy=args.policy,
                         automatic_rules=args.automatic_rule, exclude_duplicates=args.exclude_duplicates,
                         progress=progress)
        if args.command == 'review-photos':
            emit(review.summary(), args.json)
            return 0
        if review.token != args.token:
            raise ValueError('The project, photos or review settings changed. Run review-photos again.')
        choices = []
        if args.choices is not None:
            with args.choices.expanduser().open('rb') as handle:
                raw = handle.read(2 * 1024**2 + 1)
            if len(raw) > 2 * 1024**2:
                raise ValueError('Photo choices exceed the 2 MiB limit.')
            choices = json.loads(raw)
        result = candidate(session.current, session.sequences, review, choices, features=args.feature or (),
                           automatic=args.automatic, cancelled=runner._cancelled.is_set)
        if runner._cancelled.is_set():
            raise KeyboardInterrupt
        if args.save_as is not None and args.save_as.expanduser().resolve() == session.file.path:
            raise ValueError('Choose a different file for Save As.')
        if result != session.current or args.save_as:
            session.commit(result)
            session.save(args.save_as, allow_upgrade=args.allow_upgrade)
        emit(session.inspect(), args.json)
        return 0
    except CancelledError:
        raise KeyboardInterrupt from None
    finally:
        signal.signal(signal.SIGINT, previous)


def print_result(result):
    if 'adjustments' in result:
        for key in ('before', 'after'):
            item = result[key]
            print(f"{key.title()} · {item['frames']} frames · {item['seconds']:.3f} s · {item['hold_frames']} held · "
                  f"{item['excluded']} excluded · {item['dropped']} dropped · {item['repeated']} repeated · "
                  f"{item['replaced']} replaced · effects {', '.join(item['effects']) or 'none'}")
        print(f"Review token · {result['token']}")
        return
    print(f"{result['finding_count']} findings in {result['frames']} photos")
    for item in result['findings']:
        print(f"{item['source_index']} · {item['name']} · {item['rule']} · {item['confidence']:.0%} · {item['reason']}")
    for item in result['features']:
        print(f"{item['id']} · {item['title']} · {item['unavailable'] or item['effect']}")
    for note in result['warnings']:
        print(note)
    print(f"Review token · {result['token']}")
