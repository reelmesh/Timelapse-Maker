"""Compare lossless preview PNG transport on six supplied JPEGs; verify exact RGB48 equality."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import time

from timelapse_maker.native import still_preview_command
from timelapse_maker.runner import FFmpegRunner


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--renderer', type=Path, required=True, help='Installed worker or disposable stage-profile build')
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    if source == output or source in output.parents or output in source.parents:
        parser.error('Output must be separate from the source photographs')
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    for number in (1290001, 1290023, 1290046, 1290069, 1290092, 1290115):
        frame = source / f'P{number}.JPG'
        expected = None
        for level in (None, 0, 1, 3):
            target = output / 'frame.png'
            command = still_preview_command(frame, target)
            command[0] = str(args.renderer.resolve())
            # Restore encoder defaults for the baseline even after the production planner changes.
            while '--option' in command:
                index = command.index('--option')
                del command[index:index + 3]
            if level is not None:
                command += ['--option', 'compression_level', str(level)]
            logs = []
            start = time.monotonic()
            assert FFmpegRunner().run(command, on_log=logs.append) == 0, logs
            elapsed = time.monotonic() - start
            # FFmpeg CLI is only the independent pixel verifier, not the application's render path.
            raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(target), '-f', 'rawvideo',
                                  '-pix_fmt', 'rgb48le', 'pipe:1'], capture_output=True, check=True, timeout=30).stdout
            digest = hashlib.sha256(raw).hexdigest()
            if expected is None:
                expected = digest
            assert raw and digest == expected, (frame, level)
            stages = {}
            for line in '\n'.join(logs).splitlines():
                if line.startswith('stage_'):
                    key, value = line.split('=')
                    stages[key] = float(value)
            row = {'frame': frame.name, 'compression': level, 'seconds': elapsed,
                   'bytes': target.stat().st_size, 'rgb48_sha256': digest, 'stages': stages}
            rows.append(row)
            print(json.dumps(row), flush=True)
            target.unlink()
    (output / 'results.json').write_text(json.dumps(rows, indent=2) + '\n')
    for level in (None, 0, 1, 3):
        print('median', level, statistics.median(row['seconds'] for row in rows if row['compression'] == level))


if __name__ == '__main__':
    main()
