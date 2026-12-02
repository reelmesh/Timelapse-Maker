"""Discover and explicitly select portable lens profiles without hand-written calibration."""
import json
import struct
import pytest
from timelapse_maker import cli
from timelapse_maker.automation import AutomationService
from timelapse_maker.operations import lens_catalog, with_lens_selection
from timelapse_maker.project import load_project
from test_metadata import chunk

SELECTION = {'camera': 'Panasonic DMC-G7', 'lens': 'Lumix G 14mm f/2.5 Asph.', 'focal': 14}


def test_catalog_cli_and_service_share_names(tmp_path, capsys):
    service = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        cameras = service.call('lens_catalog', {})
        assert SELECTION['camera'] in [item['name'] for item in cameras['cameras']]
        expected = lens_catalog(SELECTION['camera'])
        assert SELECTION['lens'] in expected['lenses']
        assert cli.main(['lens-catalog', '--camera', SELECTION['camera'], '--json']) == 0
        assert json.loads(capsys.readouterr().out) == expected
        assert service.call('lens_catalog', {'camera': SELECTION['camera']}) == expected
    finally: service.close()


@pytest.mark.parametrize('bad', [{}, {'camera': 'unknown', 'lens': 'unknown', 'focal': 14},
    {**SELECTION, 'focal': True}, {**SELECTION, 'focal': 0}, {**SELECTION, 'extra': 1}])
def test_invalid_manual_selection_rejected(bad):
    with pytest.raises(ValueError):
        with_lens_selection({'width': 640, 'height': 360}, bad)


def test_explicit_missing_metadata_profile_is_read_only_then_apply(tmp_path, capsys):
    source = tmp_path / 'photos'; source.mkdir()
    # Header-only fixture: this check inspects metadata, never renders pixels.
    data = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 640, 360, 16, 2, 0, 0, 0)) + chunk(b'IEND', b'')
    (source / 'A001.png').write_bytes(data)
    project = tmp_path / 'project.tlmaker'
    assert cli.main(['create', str(project), '--input', str(source), '--json']) == 0
    identifier = json.loads(capsys.readouterr().out)['clips'][0]['id']
    original = project.read_bytes()
    args = ['frame-inspect', str(project), '--clip', identifier, '--json']
    assert cli.main(args) == 0
    metadata = json.loads(capsys.readouterr().out)
    assert metadata['lens_profiles'] == [] and 'selected_lens_profile' not in metadata
    assert cli.main([*args, '--camera', SELECTION['camera'], '--lens', SELECTION['lens'], '--focal', '14']) == 0
    selected = json.loads(capsys.readouterr().out)['selected_lens_profile']
    assert selected['selection'] == 'manual' and selected['geometry'] == 'center_crop'
    assert selected['size'] == [640, 360]
    assert project.read_bytes() == original
    service = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        opened = service.project_open(str(project))
        args = {'session_id': opened['session_id'], 'expected_revision': opened['revision'], 'clip_id': identifier}
        inspected = service.call('frame_inspect', {**args, 'lens_selection': SELECTION})
        assert json.loads(json.dumps(inspected['selected_lens_profile'])) == selected
        assert service.sessions[opened['session_id']].revision == opened['revision']
        args.pop('clip_id')
        edited = service.project_edit(**args, patch={'clip': identifier, 'lens': {'lens_profile': selected}})
        assert edited['revision'] == opened['revision'] + 1
    finally: service.close()
    edit = tmp_path / 'edit.json'
    edit.write_text(json.dumps({'clip': identifier, 'lens': {'lens_profile': selected}}))
    assert cli.main(['edit', str(project), '--patch', str(edit), '--json']) == 0
    saved = load_project(project)
    assert saved.settings_for(saved.clips[0].reference).lens_profile.selection == 'manual'
