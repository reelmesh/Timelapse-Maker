"""Reject native-incompatible frame numbers at shared scan admission."""
import json

import pytest

from timelapse_maker import cli
from timelapse_maker.automation import AutomationService
from timelapse_maker.engine import find_sequences, split_name_number
from timelapse_maker.operations import scan_project
from timelapse_maker.project import Project


@pytest.mark.parametrize('number', ['0', '2147483647', '00002147483647'])
def test_frame_number_boundary_preserves_padding(number):
    assert split_name_number(f'IMG_{number}.JPG') == ('IMG_', int(number), len(number), '.JPG')


@pytest.mark.parametrize('number', ['2147483648', '20231105123045', '9' * 240])
def test_frame_number_above_native_limit_is_clear(number):
    with pytest.raises(ValueError, match='Frame number.*maximum 2147483647'):
        split_name_number(f'IMG_{number}.jpg')
    assert split_name_number(f'IMG_{number}.txt') is None


def test_scanning_ignores_numbered_directories(tmp_path):
    (tmp_path / 'IMG_2147483648.jpg').mkdir()
    (tmp_path / 'IMG_2147483647.jpg').write_bytes(b'scan fixture')
    assert find_sequences(tmp_path)[0].first_number == 2147483647


def test_gui_operation_cli_and_mcp_service_reject_same_scan(tmp_path, capsys):
    source = tmp_path / 'photos'; source.mkdir()
    (source / 'IMG_20231105123045.jpg').write_bytes(b'scan fixture; never decoded')
    with pytest.raises(ValueError, match='maximum 2147483647'):
        scan_project(Project(input_folder=str(source)))
    target = tmp_path / 'project.tlmaker'
    assert cli.main(['create', str(target), '--input', str(source), '--json']) == 1
    assert 'maximum 2147483647' in json.loads(capsys.readouterr().out)['error']['message']
    assert not target.exists()
    service = AutomationService([tmp_path], [tmp_path], tmp_path / 'cache')
    try:
        with pytest.raises(ValueError, match='maximum 2147483647'):
            service.call('project_create', {'input_folder': str(source)})
        assert not service.sessions
    finally:
        service.close()
