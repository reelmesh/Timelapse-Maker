"""Headless delivery queue controls. A review token binds exact sources and destinations."""
import argparse
import json
from pathlib import Path
import signal
import sys

from .persistent_queue import QueueStore, profile_text, verification_text
from .runner import FFmpegRunner


def add_arguments(commands):
    for action, help_text in {
        'list': 'List waiting deliveries and recent history.',
        'review': 'Check project outputs and print a token for queue-add.',
        'add': 'Add reviewed outputs without starting delivery.',
        'duplicate': 'Review a new destination or repeat with --token to queue the copy.',
        'move': 'Move a delivery to a zero-based list position.',
        'pause': 'Stop a delivery at a supported boundary.',
        'resume': 'Put a stopped delivery back on the waiting list.',
        'cancel': 'Cancel a job while preserving published outputs.',
        'remove': 'Forget a stopped or finished job. Delivered files are kept.',
        'run': 'Run one waiting delivery or the current waiting list.',
    }.items():
        command = commands.add_parser('queue-' + action, help=help_text)
        command.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
        command.add_argument('--queue-dir', type=Path, help='Dedicated queue folder. Defaults to the desktop queue.')
        if action not in ('list', 'review'):
            command.add_argument('--expected-revision', type=int, help='Queue revision returned by queue-list.')
        if action in ('review', 'add'):
            command.add_argument('path', type=Path, help='Project file (.tlmaker).')
            command.add_argument('--variant', action='append', help='Output variant ID. Repeat to queue linked variants.')
            command.add_argument('--output', type=Path, help='Override the destination for one output variant.')
            command.add_argument('--full-verification', action='store_true', help='Decode every movie frame before publication.')
            command.add_argument('--name-template', help='Movie name template. Use legacy to restore original naming.')
        elif action == 'run':
            command.add_argument('--id', dest='identifier', help='Run only this waiting delivery.')
        elif action != 'list':
            command.add_argument('identifier', help='Delivery ID from queue-list.')
        if action == 'duplicate':
            command.add_argument('--destination', required=True, type=Path)
        if action == 'move':
            command.add_argument('--index', type=int, required=True)
        if action in ('add', 'duplicate'):
            command.add_argument('--token', required=action == 'add', help='The exact token from the review.')
            command.add_argument('--overwrite', action='store_true', help='Allow only the listed replacements.')


def _run(store, args):
    def status(phase, index, count, name, frame=0, total=None):
        value = dict(phase=phase, index=index, count=count, name=name, frame=frame, total=total)
        print(json.dumps(value) if args.json else f"{phase} {index}/{count} · {name} ({frame}/{total or '?'})",
              file=sys.stderr)
    runner = FFmpegRunner()
    previous = signal.signal(signal.SIGINT, lambda *_: runner.cancel())
    try:
        return store.run(runner, identifier=args.identifier, expected_revision=args.expected_revision,
                         status=status, log=lambda text: print(text, file=sys.stderr))
    finally:
        signal.signal(signal.SIGINT, previous)


def dispatch(args, emit, session=None):
    store = QueueStore(args.queue_dir)
    action = args.command.removeprefix('queue-')
    if action == 'list':
        result = store.inspect()
    elif action == 'run':
        result = _run(store, args)
    elif action in ('review', 'add', 'duplicate'):
        if action == 'duplicate':
            batch = store.duplicate_review(args.identifier, args.destination)
        else:
            batch = store.review_session(session, variant_ids=args.variant, output_folder=args.output,
                                         full_verification=args.full_verification, name_template=args.name_template)
        result = store.submit(batch, token=getattr(args, 'token', None), overwrite=getattr(args, 'overwrite', False),
                              expected_revision=getattr(args, 'expected_revision', None))
    else:
        result = store.change(action, args.identifier, index=getattr(args, 'index', None),
                              expected_revision=args.expected_revision)
    emit(result, args.json)
    return 0 if result.get('success', True) else 130 if result.get('cancelled') else 1


def print_result(result):
    if 'revision' in result:
        print(f"Queue revision {result['revision']} · {len(result['jobs'])} deliveries")
    for row in result['jobs']:
        if 'id' in row:
            print(f"{row['id']} · {row['state']} · {row.get('name', row['message'])}")
        else:
            print(f"{row['variant']['name']} · {row['frames']:,} frames")
        if settings := row.get('settings'):
            print(profile_text(settings))
            if verification := verification_text(settings):
                print(verification)
            for note in settings.get('advice', ()):
                print(note)
        existing = set(row.get('existing', row.get('overwrite', ())))
        for path in row.get('paths', ()):
            print(('Replace · ' if path in existing else 'Output · ') + path)
    for path in result.get('completed', ()):
        print(f'Completed · {path}')
    if 'token' in result:
        print(f"Review token · {result['token']}")
    if 'message' in result:
        print(result['message'])
