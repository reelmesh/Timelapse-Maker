"""Combined delivery admission and publication checks using simulated workers."""
from dataclasses import replace
import json
from pathlib import Path
import struct
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_rendering import Runner, native_command, publish_native, snapshot
from timelapse_maker import combined, native, rendering
from timelapse_maker.engine import RenderSettings, Sequence
from timelapse_maker.project import Project, Timing


def test_large_workflow_fits_comment_without_truncating_the_edit(tmp_path):
    cuts = tuple((n, n + 1) for n in range(1, 20000, 2))
    project = Project(settings=RenderSettings(trim_cuts=cuts), combine_sequences=True)
    clip = Sequence(tmp_path, 'Moon', '.png', 1, 5, (tmp_path / 'Moon00001.png',) * 20001)
    comment = combined.delivery_comment(project, [clip] * 36)
    assert len(comment.encode()) <= combined.COMMENT_LIMIT
    data = json.loads(comment)
    assert len(data['clips']) == 32 and data['omitted_sequences'] == 4
    for row in data['clips']:
        assert row['cuts'] == [] and row['omitted_cuts'] == len(cuts)
        assert row['output_frames'] == 10001
    assert project.settings.trim_cuts == cuts


def test_partial_workflow_keeps_exact_counts_and_valid_json(snapshot, monkeypatch):
    project, clips = snapshot
    project = replace(project, settings=replace(project.settings, trim_cuts=((1, 2),)))
    one = combined.delivery_comment(project, clips[:1])
    assert json.loads(one)['clips'][0]['cuts'] == [[1, 2]]
    monkeypatch.setattr(combined, 'COMMENT_LIMIT', len(one))
    limited = combined.delivery_comment(project, clips)
    data = json.loads(limited)
    assert len(limited) <= len(one) and data['omitted_sequences'] == 1
    assert data['clips'] == json.loads(one)['clips']


def _auto_command(*args, **kwargs):
    command = native_command(*args, **kwargs)
    command[command.index('--backend') + 1] = 'auto'
    return command


@pytest.mark.parametrize('tracked', [0, 1, None])
def test_any_subject_tracking_clip_selects_cpu_for_the_whole_worker(snapshot, tmp_path, monkeypatch, tracked):
    project, clips = snapshot
    timings = () if tracked is None else (
        (project.selected_sequences[tracked], Timing(stabilize_enabled=True, stabilize_model='similarity')),)
    project = replace(project, combine_sequences=True, timings=timings)
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'auto')
    monkeypatch.setattr(native, 'native_executable', lambda: Path('worker'))
    monkeypatch.setattr(combined, 'native_command', _auto_command)
    expected = 'auto' if tracked is None else 'cpu'

    def inspect(command):
        assert command[command.index('--backend') + 1] == expected
        with Path(command[command.index('--combined') + 1]).open('rb') as plan:
            assert plan.read(8) == b'PTMCMB01'
            for _ in clips:
                size, = struct.unpack('<I', plan.read(4))
                args = plan.read(size).decode().split('\0')
                assert args[args.index('--backend') + 1] == expected
        return 0

    runner = Runner(inspect)
    assert combined.render_combined(project, clips, tmp_path / 'out', runner, tmp_path / 'cache',
                                    validate_only=True) == 0
    assert len(runner.commands) == 1


@pytest.mark.parametrize('limit, free_after_reserve, copies', [(7, 100, 1), (100, 3, 0)])
def test_stabilize_only_reserves_each_copy_before_writing(
        snapshot, tmp_path, monkeypatch, limit, free_after_reserve, copies):
    project, clips = snapshot
    project = replace(project, combine_sequences=True, settings=replace(project.settings, stabilize_enabled=True))
    monkeypatch.setattr(combined, 'CURVE_LIMIT', limit)
    monkeypatch.setattr(combined, 'native_command', native_command)
    monkeypatch.setattr(combined, 'validate_export_backend', lambda _: 'cpu')
    monkeypatch.setattr(combined.shutil, 'disk_usage',
                        lambda _: SimpleNamespace(free=combined.OUTPUT_RESERVE_BYTES + free_after_reserve))
    written = []
    analysis = tmp_path / 'offsets.ptm'
    analysis.write_bytes(b'1234')

    def motion():
        session = Mock(path=analysis)
        def copy(destination):
            written.append(destination)
            destination.write_bytes(analysis.read_bytes())
            return SimpleNamespace(path=destination)
        session.plan.side_effect = copy
        return session

    monkeypatch.setattr(combined, 'StabilizeSession', motion)
    cache = tmp_path / 'cache'
    previous = combined.combined_path(project, tmp_path)
    previous.write_bytes(b'old master')
    runner = Runner()
    with pytest.raises(ValueError, match='5 GiB'):
        combined.render_combined(project, clips, tmp_path, runner, cache)
    assert len(written) == copies and not list(cache.iterdir())
    assert previous.read_bytes() == b'old master'
    assert len(runner.commands) == 1 and '--preflight' in runner.commands[0]


@pytest.mark.parametrize('combined_mode', [False, True])
def test_checkpoint_rechecks_all_originals_even_when_a_photo_is_repaired(
        snapshot, tmp_path, monkeypatch, combined_mode):
    project, clips = snapshot
    edits = replace(project.settings, gap_repairs=((1, 'previous', 0, 0),))
    project = replace(project, combine_sequences=combined_mode, settings=edits)
    monkeypatch.setattr(combined, 'native_command', native_command)
    monkeypatch.setattr(rendering, 'native_command', native_command)
    output = rendering.planned_outputs(project, clips, tmp_path)[0]
    output.write_bytes(b'original')
    repaired = clips[1].frames[1]

    def redirect(stage, destination):
        assert stage.read_bytes() == b'finished' and destination == output
        repaired.unlink()
        repaired.symlink_to(output)

    checkpoint = Mock()
    checkpoint.before_publish.side_effect = redirect
    with rendering.publication_checkpoint(checkpoint):
        result = rendering.render_project(project, clips, tmp_path, Runner(publish_native),
                                          tmp_path / 'cache', overwrite=True)
    assert not result.success and not result.completed and 'source frame' in result.message
    checkpoint.published.assert_not_called()
    assert output.read_bytes() == repaired.read_bytes() == b'original'
    assert not list(tmp_path.glob('.ptm-job-*'))
