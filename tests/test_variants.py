"""Named deliveries never duplicate or rewrite the source catalog."""
from dataclasses import replace
import json

import pytest

from timelapse_maker.access import FileScope
from timelapse_maker.engine import BROADCAST_RATES, RenderSettings, TimingMap
from timelapse_maker.operations import ProjectSession, apply_edit
from timelapse_maker.project import (Crop, PanZoom, Project, SequenceRef, Timing, Transform,
                                     project_from_payload, project_payload)
from timelapse_maker.variants import active, clear_destinations, describe, edit_variant, rows, select


@pytest.fixture
def master(tmp_path):
    ref = SequenceRef(str(tmp_path), 'A', '.png', 1, 3)
    settings = RenderSettings(codec_id='prores_mov', output_basename='Dawn', timecode='01:00:00:00',
                              rate='24000/1001', output_fps=BROADCAST_RATES['24000/1001'])
    return Project(str(tmp_path), str(tmp_path / 'Masters'), settings, (ref,), active_sequence=ref,
                   timings=((ref, Timing(trim_cuts=((10, 12),), retime_enabled=True, retime_speed=2.,
                                         hold_seconds=.25)),), markers=((ref, (2, 22)),))


def edit(project, action, **opts):
    return edit_variant(project, dict(action=action, **opts))


def reopen(project):
    return project_from_payload(json.loads(json.dumps(project_payload(project))))


def test_keep_v24_unchanged_activation_and_history(master):
    legacy = project_payload(master)
    legacy.update(version=24)
    original = project_from_payload(legacy)
    assert rows(original)[0].name == 'Master' and original == master
    session = ProjectSession(original)
    portrait = apply_edit(session, {'variant': dict(action='duplicate', name='Portrait')})
    assert portrait.clips is original.clips and len(rows(portrait)) == 2
    assert session.undo() == original
    assert session.redo() == portrait == reopen(portrait)
    assert select(portrait, 'master').settings == master.settings


def test_independent_animated_crop_and_shared_cuts_hold_and_corrections(master):
    ref = master.active_sequence
    v = edit(master, 'duplicate', name='Portrait')
    v = replace(v, crops=((ref, Crop(True, 40, 0, 1080, 1920, (9, 16))),),
                transforms=((ref, Transform(transform_enabled=True, transform_rotation=2.)),),
                pan_zooms=((ref, PanZoom(True, (0, 0, 1080, 1920), (90, 160, 900, 1600))),))
    original = select(reopen(v), 'master')
    assert original.settings_for(ref) == master.settings_for(ref)
    assert not original.pan_zooms and not original.crops and not original.transforms
    timing = replace(original.timings[0][1], deflicker_enabled=True, deflicker_strength=.44)
    v2 = select(reopen(replace(original, timings=((ref, timing),))), v.active_variant)
    assert replace(v2, timings=v.timings) == v
    assert v2.settings_for(ref).deflicker_strength == .44
    clock = TimingMap(v2.settings_for(ref), 100)
    expected = TimingMap(master.settings_for(ref), 100)
    assert clock.output_frames == expected.output_frames
    assert [clock.source_index(i) for i in range(clock.output_frames)] == [
        expected.source_index(i) for i in range(expected.output_frames)]
    assert clock.source_index(clock.output_frames - 1) == 99
    assert not edit(v2, 'reset').crops and not edit(v2, 'reset').pan_zooms
    duplicate = reopen(original.duplicate_edit(ref))
    assert select(duplicate, v.active_variant).settings_for(duplicate.active_sequence) == v.settings_for(ref)


def test_proxy_follows_master_and_rejects_divergence(master):
    ref = master.active_sequence
    proxy = edit(master, 'proxy', name='Proxy')
    assert active(proxy).parent == 'master' and proxy.settings.codec_id == 'prores_proxy_mov'
    with pytest.raises(ValueError, match='detach'):
        replace(proxy, settings=replace(proxy.settings, output_basename='Mismatch'))
    with pytest.raises(ValueError, match='detach'):
        replace(proxy, crops=((ref, Crop(True, 0, 0, 800, 600)),))
    with pytest.raises(ValueError):
        edit(proxy, 'remove', id='master')
    full = select(proxy, 'master')
    full = replace(full, settings=replace(full.settings, output_fps=25., rate='', output_basename='Late'),
                   crops=((ref, Crop(True, 0, 0, 800, 600)),))
    linked = select(reopen(full), proxy.active_variant)
    assert linked.settings.output_fps == 25. and linked.settings.output_basename == 'Late'
    assert linked.settings.scale == 'custom' and linked.settings.scale_policy == 'limit'
    assert linked.crops == full.crops
    from timelapse_maker.preview import output_size
    assert output_size(linked.settings_for(ref), (4592, 2584)) == (800, 600)
    assert output_size(linked.settings, (2584, 4592)) == (1080, 1920)
    assert output_size(linked.settings, (4592, 2584)) == (1920, 1080)
    assert linked.markers == master.markers and linked.settings.timecode == master.settings.timecode
    assert linked == reopen(linked)
    independent = edit(linked, 'detach')
    assert not active(independent).parent
    assert not edit(independent, 'reset').crops
    assert select(edit(independent, 'reset'), 'master').crops == full.crops


def test_photos_reorder_rename_and_scope(master, tmp_path):
    p = edit(master, 'duplicate', name='Corrected')
    p = edit(p, 'configure', kind='photos', format='tiff', mode='retained', enabled=False)
    p = edit(p, 'move', index=0)
    p = edit(p, 'rename', name='TIFF')
    assert describe(p)[0]['name'] == 'TIFF' and not active(p).enabled
    assert active(reopen(p)).format == 'tiff'
    p = select(replace(p, output_folder=str(tmp_path.parent)), 'master')
    scope = FileScope([], [tmp_path])
    with pytest.raises(PermissionError):
        scope.project(p)
    scope.project(clear_destinations(p))
    assert all(not row['output_folder'] for row in describe(clear_destinations(p)))
    assert len(rows(edit(p, 'remove'))) == 1


@pytest.mark.parametrize('name', [None, '', '..', 'a/b', '\n', 'MASTER', 'a' * 65, ' .hidden'])
def test_names_reject_traversal_and_aliases(master, name):
    with pytest.raises(ValueError):
        edit(master, 'duplicate', name=name)


@pytest.mark.parametrize('corrupt', ['cycle', 'inherited', 'shared', 'unknown', 'two-live', 'missing', 'older'])
def test_reject_broken_dependencies(master, corrupt):
    p = edit(master, 'proxy', name='Proxy')
    data = json.loads(json.dumps(project_payload(p)))
    outputs = data['variants']
    state = outputs[0]['state']
    if corrupt == 'cycle': outputs[1]['parent'] = outputs[1]['id']
    if corrupt == 'inherited': data['settings']['output_basename'] = 'mismatch'
    if corrupt == 'shared': state['options'].append(['input_fps', 1])
    if corrupt == 'unknown': state['crops'] = [['missing', vars(Crop())]]
    if corrupt == 'two-live': outputs[0]['state'] = None
    if corrupt == 'missing': data['active_variant'] = 'ghost'
    if corrupt == 'older': data['version'] = 24
    with pytest.raises(ValueError):
        project_from_payload(data)
