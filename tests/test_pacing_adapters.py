"""Dry runs and reviewed edits use the same timing application and variant framing."""
from dataclasses import replace
import json

import pytest

from timelapse_maker import cli
from timelapse_maker.automation import AutomationService
from timelapse_maker.operations import apply_edit, apply_pacing, pacing_plan
from timelapse_maker.project import load_project
from timelapse_maker.variants import select
from test_project_sources import saved_shoot


def test_pacing_keeps_piece_overrides_on_active_and_inactive_outputs(saved_shoot):
    session, _, _ = saved_shoot
    apply_edit(session, {'clip': 1, 'transform': {'transform_enabled': True,
        'transform_pieces': [[0, .1, 0., 1., 1., 0., False, False, False]]}})
    variant = apply_edit(session, {'variant': {'action': 'duplicate', 'name': 'Second'}})
    clip = variant.clips[0]
    proposed = apply_pacing(variant, session.sequences, clip.id, mode='adaptive', changes=[0, 1, 10, 2, 1], keep=3)
    assert session.current == variant
    for target in (proposed, select(proposed, 'master')):
        settings = target.settings_for(clip.reference)
        assert settings.trim_cuts == ((1, 2), (3, 4))
        assert [row[0] for row in settings.transform_pieces] == [0, 1, 2]


def test_freshness_guards_and_retime_node_projection(saved_shoot):
    session, root, _ = saved_shoot
    clip = session.current.clips[0]
    initial = session.current
    kwargs = dict(mode='interval', changes=[10, 14, 18, 19, 20], effects=[['median', 3, .25]])
    preview = pacing_plan(session, clip.id, **kwargs)
    assert preview['after']['effects'] == ['median'] and preview['adjustments']['retime_nodes']
    assert session.current == initial
    with pytest.raises(ValueError, match='changed'):
        pacing_plan(session, clip.id, **dict(kwargs, effects=[]), token=preview['token'])
    (root / 'A002.png').write_bytes(b'z' * 50)
    with pytest.raises(ValueError, match='changed'):
        pacing_plan(session, clip.id, **kwargs, token=preview['token'])
    assert session.current == initial
    latest = pacing_plan(session, clip.id, **kwargs)
    assert pacing_plan(session, clip.id, **kwargs, token=latest['token']) is None
    assert session.current.settings_for(clip.reference).temporal_effects == (('median', 3, .25),)
    assert session.undo() == initial


def test_cli_mcp_same_gap_repair_and_effects(saved_shoot, tmp_path, capsys):
    session, _, path = saved_shoot
    clip = session.current.clips[0]
    effects = [['average', 3, .5]]
    args = ['pace', str(path), '--clip', clip.id, '--mode', 'repair', '--frame', '2',
            '--method', 'blend', '--effects', json.dumps(effects), '--json']
    assert cli.main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview['before']['replaced'] == 0 and preview['after']['replaced'] == 1
    assert preview['before']['retained'] == preview['after']['retained']
    copy = tmp_path / 'copy.tlmaker'
    assert cli.main([*args, '--token', preview['token'], '--save-as', str(copy)]) == 0
    stored = load_project(copy)
    assert stored.settings_for(clip.reference).gap_repairs == ((2, 'blend', 1, 3),)
    service = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        opened = service.project_open(path)
        fields = dict(session_id=opened['session_id'], expected_revision=opened['revision'], clip_id=clip.id,
                      mode='repair', method='blend', frame=2, effects=effects)
        report = service.project_pacing(**fields)
        assert report['token'] == preview['token']
        service.project_pacing(**fields, token=report['token'])
        assert service.sessions[opened['session_id']].current == stored
    finally:
        service.close()
