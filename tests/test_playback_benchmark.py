"""Diagnostic accounting with fake files; no allocation-pressure probes."""
import importlib
from pathlib import Path

import pytest


def reader(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'benchmarks/engine'))
    return importlib.import_module('prepared_playback_benchmark').charged_memory


def test_charged_memory_preserves_categories_without_double_counting(monkeypatch, tmp_path):
    read = reader(monkeypatch)
    (tmp_path/'memory.stat').write_text('file 600\npgfault 9000\nshmem 100\nkernel 50\nanon 300\nfile_mapped 120\n')
    result = read(tmp_path, 960, 1100)
    assert result == {'current_bytes': 960, 'kernel_peak_bytes': 1100,
                      'stat_bytes': {'anon': 300, 'file': 600, 'kernel': 50,
                                     'shmem': 100, 'file_mapped': 120}}


@pytest.mark.parametrize('stat', ['file 10\nanon 20\n', 'anon -1\nfile 10\nkernel 2\n',
                                 'anon invalid\nfile 10\nkernel 2\n'])
def test_charged_memory_rejects_unusable_accounting(monkeypatch, tmp_path, stat):
    read = reader(monkeypatch)
    (tmp_path/'memory.stat').write_text(stat)
    with pytest.raises(ValueError):
        read(tmp_path, 30, 40)


def test_charged_memory_does_not_hide_missing_monitor(monkeypatch, tmp_path):
    with pytest.raises(FileNotFoundError):
        reader(monkeypatch)(tmp_path, 30, 40)


@pytest.mark.parametrize('high,event,value,accepted', [
    ('max', 'high', 0, True), ('1073741824', 'high', 42, True),
    ('1342177280', 'high', 42, True),
    ('max', 'high', 1, False), ('0', 'high', 1, False), ('1610612736', 'high', 1, False),
    ('1073741824', 'max', 1, False), ('1073741824', 'oom', 1, False),
    ('1073741824', 'oom_kill', 1, False), ('1073741824', 'oom_group_kill', 1, False),
    ('1073741824', 'high', -1, False), ('1073741824', 'low', 1, False),
])
def test_memory_events_allow_only_configured_soft_reclaim(monkeypatch, high, event, value, accepted):
    reader(monkeypatch)
    delta = importlib.import_module('prepared_playback_benchmark').memory_events_delta
    values = dict.fromkeys(['low', 'high', 'max', 'oom', 'oom_kill', 'oom_group_kill'], 0)
    before = ''.join(f'{k} {v}\n' for k, v in values.items())
    values[event] = value
    after = ''.join(f'{k} {v}\n' for k, v in reversed(values.items()))
    if accepted:
        assert delta(before, after, high) == values
    else:
        with pytest.raises(ValueError):
            delta(before, after, high)


@pytest.mark.parametrize('before,after', [('high 0\n', 'high 0\n'),
                                        ('high invalid\n', 'high 0\n')])
def test_memory_events_reject_incomplete_or_invalid_accounting(monkeypatch, before, after):
    reader(monkeypatch)
    with pytest.raises(ValueError):
        importlib.import_module('prepared_playback_benchmark').memory_events_delta(before, after, '1073741824')


def test_concurrent_preview_reference_uses_recorded_backend(monkeypatch, tmp_path):
    import hashlib
    from timelapse_maker import deflicker, engine, native, playback
    reader(monkeypatch)
    verify = importlib.import_module('verify_concurrent_workload').verify_preview
    sequence = engine.Sequence(tmp_path, 'P', '.JPG', 1290001, 7,
                               tuple(tmp_path/f'P{1290001+i}.JPG' for i in range(115)))
    pixels = bytes(range(12))
    sample = dict(width=2, height=2, rowstride=6, sha256=hashlib.sha256(pixels).hexdigest())
    report = dict(source=str(tmp_path), preview_backend='cuda',
                  preview_pixel_samples={key: sample for key in ('0','57','114')})
    monkeypatch.setattr(engine, 'scan_tree', lambda source: [sequence])
    monkeypatch.setattr(native, 'playback_cache_command',
                        lambda sequence, path: ['renderer', '--backend', 'cpu', '--output', str(path)])
    monkeypatch.setattr(deflicker, 'with_exposure', lambda command, curve, start: command)

    class ReferenceRunner:
        def run(self, command, on_log):
            assert command[command.index('--backend')+1] == 'cuda'
            path = Path(command[command.index('--output')+1])
            path.write_bytes(playback.HEADER.pack(b'PTMCACHE', 1, 4592, 2584, 2, 2, 1)+pixels)
            return 0

    result = verify(report, tmp_path/'curve.ptm', tmp_path, ReferenceRunner())
    assert [row['index'] for row in result] == [0,57,114]
    assert all(row['pixels_equal'] for row in result)
