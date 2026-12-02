import json

import pytest

from timelapse_maker import automation, cli, preferences
from test_preferences import settings


def test_cli_and_service_share_preferences_without_project_edits(settings, tmp_path, capsys):
    patch = tmp_path / 'patch.json'
    patch.write_text(json.dumps({'preview-cache-mib': 256, 'toolbar-labels': True}))
    assert cli.main(['preferences-get', '--json']) == 0
    before = json.loads(capsys.readouterr().out)
    assert cli.main(['preferences-set', '--patch', str(patch), '--expected-revision', before['revision'], '--json']) == 0
    changed = json.loads(capsys.readouterr().out)
    service = automation.AutomationService([tmp_path], [tmp_path], tmp_path / 'cache')
    try:
        assert service.call('preferences_get', {}) == changed
        result = service.call('preferences_set', {'patch': {'last-input-folder': str(tmp_path)}, 'expected_revision': changed['revision']})
        assert result['values']['last-input-folder'] == str(tmp_path)
        assert not service.sessions and not list(tmp_path.glob('*.tlmaker'))
        assert cli.main(['preferences-set', '--patch', str(patch), '--expected-revision', before['revision'], '--json']) == 1
        assert json.loads(capsys.readouterr().out)['error']['type'] == 'ConflictError'
    finally:
        service.close()


def test_mcp_scope_rejects_read_and_write_without_disclosing_path(settings, tmp_path):
    service = automation.AutomationService([tmp_path], [tmp_path], tmp_path / 'cache')
    outside = str(tmp_path.parent / 'private-folder')
    try:
        before = service.preferences_get()
        with pytest.raises(PermissionError) as error:
            service.preferences_set({'last-output-folder': outside}, before['revision'])
        assert outside not in str(error.value)
        assert preferences.read_preferences() == before and not settings.calls
        settings.values['last-input-folder'] = outside
        with pytest.raises(PermissionError) as error:
            service.preferences_get()
        assert outside not in str(error.value)
        with pytest.raises(PermissionError):
            service.preferences_set({'toolbar-labels': True}, preferences.read_preferences()['revision'])
        assert not settings.calls
    finally:
        service.close()


def test_mcp_revision_required_and_strict():
    pytest.importorskip('pydantic')
    from timelapse_maker.mcp_server import argument_models
    model = argument_models()[0]['preferences_set']
    assert model(patch={}, expected_revision='revision').patch == {}
    for args in ({'patch': {}}, {'patch': {}, 'expected_revision': None}, {'patch': {}, 'expected_revision': 1}):
        with pytest.raises(ValueError):
            model(**args)
