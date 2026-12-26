"""Large timeline options share the existing private, bounded filter-file lifecycle."""
from pathlib import Path
import struct

import pytest

from test_cleanup_native import command, run, uniform, write_frames
from test_native import native_binary
from test_rendering import Runner, native_command, snapshot
from timelapse_maker import combined
from timelapse_maker.runner import _filter_files


def large_plan():
    return {
        '--denoise-breaks': ','.join(map(str, range(1, 20001))),
        '--replace-frames': ';'.join(f'{i},previous' for i in range(50000, 54096)),
        '--shutter': '3' * 100000,
    }


@pytest.mark.parametrize('cancel', (False, True))
def test_combined_manifest_references_private_fields_until_worker_returns(
        snapshot, tmp_path, monkeypatch, cancel):
    project, clips = snapshot
    fields = large_plan()
    def build(*args, **kwargs):
        return native_command(*args, **kwargs) + [item for pair in fields.items() for item in pair]
    monkeypatch.setattr(combined, 'native_command', build)
    paths = []
    def read(command):
        manifest = Path(command[command.index('--combined') + 1])
        with manifest.open('rb') as file:
            assert file.read(8) == b'PTMCMB01'
            for _ in clips:
                size, = struct.unpack('<I', file.read(4))
                assert 0 < size < 65536
                args = file.read(size).decode().split('\0')
                for key, data in fields.items():
                    path = Path(args[args.index(key + '-file') + 1])
                    assert path.is_relative_to(manifest.parent) and path not in paths
                    assert path.read_text() == data and key not in args
                    paths.append(path)
            assert not file.read()
        return -15 if cancel else 0
    result = combined.render_combined(project, clips, tmp_path / 'out', Runner(read), tmp_path / 'cache',
                                      validate_only=True)
    assert result == (-15 if cancel else 0)
    assert len(paths) == len(fields) * len(clips)
    assert not any(path.exists() for path in paths) and not list((tmp_path / 'cache').iterdir())


def test_combined_bound_counts_offloaded_bytes(snapshot, tmp_path, monkeypatch):
    project, clips = snapshot
    monkeypatch.setattr(combined, 'PLAN_LIMIT', 80000)
    monkeypatch.setattr(combined, 'native_command', lambda *a, **k: native_command(*a, **k) + ['--shutter', '2'*70000])
    runner = Runner()
    with pytest.raises(ValueError, match='64 MiB'):
        combined.render_combined(project, clips, tmp_path / 'out', runner, tmp_path / 'cache', validate_only=True)
    assert not runner.commands and not list((tmp_path / 'cache').iterdir())


def test_medium_fields_jointly_exceeding_limit_and_cleanup(tmp_path):
    command = ['worker']
    for key in ('--filter', '--gpu-filter', '--geometry-pieces', '--denoise-breaks', '--spots'):
        command.extend((key, '1' * 15000))
    with _filter_files(command, root=tmp_path) as prepared:
        assert sum(len(s) + 1 for s in prepared) < 65536
        assert all(Path(path).read_text() == '1' * 15000 for path in prepared[2::2])
    assert not list(tmp_path.iterdir())
    with pytest.raises(ValueError, match='100,000-byte'):
        with _filter_files([*command, '--shutter', '2' * 100001], root=tmp_path):
            pytest.fail('oversize field reached the worker')
    assert not list(tmp_path.iterdir())


def test_large_temporal_options_survive_real_worker_preflight(tmp_path, native_binary):
    # Preflight reads one image only. No high-volume decode or render is needed to validate a long plan.
    pattern = write_frames(tmp_path / 'source', [uniform(100)])
    output = tmp_path / 'out' / 'test.mkv'
    options = large_plan()
    options['--temporal'] = 'blur,3,.5'
    repairs = ';'.join(f'{i},previous' for i in range(1000000, 1004096))
    assert len(repairs) > 65536
    for count, fields in ((100000, options), (1005000, {'--replace-frames': repairs})):
        args = command(native_binary, pattern, output, count, '--preflight', '1',
                       '--denoise-frames', '3', '--denoise-strength', '0')
        args.extend(item for pair in fields.items() for item in pair)
        with _filter_files(args) as prepared:
            assert 'preflight=ok' in run(prepared).stdout
        assert not output.exists()


@pytest.mark.parametrize('damage', ('conflict', 'empty', 'nul', 'excess', 'symlink', 'invalid', 'directory'))
def test_worker_rejects_bad_temporal_files_before_writing(tmp_path, native_binary, damage):
    pattern = write_frames(tmp_path / 'source', [uniform(100)])
    output = tmp_path / 'out' / 'test.mkv'
    path = tmp_path / 'data'
    if damage == 'symlink':
        (tmp_path / 'original').write_bytes(b'3')
        path.symlink_to(tmp_path / 'original')
    elif damage == 'directory':
        path.mkdir()
    else:
        path.write_bytes({'empty': b'', 'nul': b'3\0', 'excess': b'2' * 100001, 'invalid': b'9'}.get(damage, b'3'))
    args = command(native_binary, pattern, output, 1, '--denoise-frames', '3', '--denoise-strength', '0',
                   '--temporal', 'blur,3,.5', '--shutter-file', str(path))
    if damage == 'conflict':
        args += ['--shutter', '3']
    run(args, ok=False)
    assert not output.exists()
