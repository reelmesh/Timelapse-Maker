from types import SimpleNamespace

import pytest

from timelapse_maker import preferences
from timelapse_maker.operations import ConflictError


class MemorySettings:
    def __init__(self, values=None):
        self.values = dict(preferences.DEFAULTS if values is None else values)
        self.pending = {}
        self.calls = []
        self.fail = None
        self.props = SimpleNamespace(settings_schema=SimpleNamespace(has_key=lambda key: key in self.values))

    def get_value(self, key):
        return SimpleNamespace(unpack=lambda: self.values[key])

    def is_writable(self, key):
        return True

    def delay(self):
        self.calls.append('delay')

    def set_string(self, key, value):
        self.pending[key] = value
        return key != self.fail

    set_int = set_boolean = set_string

    def apply(self):
        self.values.update(self.pending)
        self.pending.clear()
        self.calls.append('apply')

    def sync(self):
        self.calls.append('sync')

    def revert(self):
        self.pending.clear()
        self.calls.append('revert')


@pytest.fixture
def settings(monkeypatch):
    result = MemorySettings()
    monkeypatch.setattr(preferences, 'store', lambda: result)
    return result


def test_roundtrip_revision_and_stale_guard(settings):
    before = preferences.read_preferences()
    patch = {'toolbar-labels': True, 'preview-cache-mib': 128, 'processing-backend': 'auto'}
    after = preferences.update_preferences(patch, before['revision'])
    assert after['values'] == {**before['values'], **patch}
    assert after == preferences.read_preferences(settings)
    assert after['revision'] != before['revision']
    assert settings.calls == ['delay', 'apply', 'sync']
    with pytest.raises(ConflictError):
        preferences.update_preferences({'show-canvas-overlay': False}, before['revision'])
    assert settings.calls == ['delay', 'apply', 'sync']


@pytest.mark.parametrize('patch', [None, [], {'unknown': 1}, {'toolbar-labels': 1},
    {'preview-cache-mib': True}, {'preview-cache-mib': 127}, {'preview-cache-mib': 5121},
    {'processing-backend': 'gpu'}, {'last-input-folder': None}, {'last-input-folder': 'a\0b'}])
def test_invalid_patch_is_atomic(settings, patch):
    before = preferences.read_preferences()
    with pytest.raises(ValueError):
        preferences.update_preferences(patch if not isinstance(patch, dict) else {'show-canvas-overlay': False, **patch})
    assert preferences.read_preferences() == before
    assert settings.calls == []


def test_missing_schema_and_old_keys_read_defaults_but_refuse_writes(monkeypatch):
    monkeypatch.setattr(preferences, 'store', lambda: None)
    assert preferences.read_preferences()['values'] == preferences.DEFAULTS
    with pytest.raises(RuntimeError, match='unavailable'):
        preferences.update_preferences({'toolbar-labels': True})
    old = MemorySettings({'show-canvas-overlay': False})
    assert preferences.read_preferences(old)['values'] == {**preferences.DEFAULTS, 'show-canvas-overlay': False}
    with pytest.raises(RuntimeError, match='outdated'):
        preferences.update_preferences({'show-canvas-overlay': True, 'toolbar-labels': True}, settings=old)
    assert old.calls == [] and old.values['show-canvas-overlay'] is False


def test_failed_setter_rolls_back_entire_batch(settings):
    settings.fail = 'preview-cache-mib'
    before = preferences.read_preferences()
    with pytest.raises(RuntimeError, match='Could not save'):
        preferences.update_preferences({'toolbar-labels': True, 'preview-cache-mib': 256})
    assert settings.calls == ['delay', 'revert']
    assert preferences.read_preferences() == before and not settings.pending


def test_runtime_snapshot_is_nested_and_resets_after_failure(settings):
    @preferences.freeze_runtime_preferences
    def inner():
        return preferences.runtime_values()["processing-backend"]

    @preferences.freeze_runtime_preferences
    def operation():
        preferences.update_preferences({"processing-backend": "cuda"})
        assert preferences.read_preferences()["values"]["processing-backend"] == "cuda"
        assert inner() == "cpu"
        raise RuntimeError("fixture")

    with pytest.raises(RuntimeError, match="fixture"):
        operation()
    assert inner() == "cuda"


def test_schema_defaults_and_cache_bounds_match_shared_operations():
    from pathlib import Path
    import ast
    import xml.etree.ElementTree as ET
    schema = ET.parse(Path(__file__).parents[1] / 'data/schemas/io.github.reelmesh.PyTimelapseMaker.gschema.xml')
    keys = {key.attrib['name']: key for key in schema.findall('./schema/key')}
    assert keys.keys() == preferences.DEFAULTS.keys()
    for name, default in preferences.DEFAULTS.items():
        text = keys[name].findtext('default')
        value = text == 'true' if type(default) is bool else ast.literal_eval(text)
        assert value == default
    assert keys['preview-cache-mib'].find('range').attrib == {'min': '128', 'max': '5120'}
    assert {choice.attrib['value'] for choice in keys['processing-backend'].findall('./choices/choice')} == {'cpu', 'auto', 'cuda', 'hip'}


def test_new_keys_roundtrip_and_reset_keeps_remembered_folders(settings):
    assert preferences.DEFAULTS['export-name-template'] == '{prefix} – {sequence}'
    patch = {'export-name-template': '{sequence}', 'guide-thirds': True, 'guide-safe-area': True,
             'open-folder-after-export': True, 'toolbar-labels': True, 'preview-cache-mib': 256,
             'last-input-folder': '/photos', 'last-output-folder': '/videos'}
    changed = preferences.update_preferences(patch)
    assert changed['values'] == {**preferences.DEFAULTS, **patch}
    with pytest.raises(ConflictError):
        preferences.reset_preferences(expected_revision='stale')
    reset = preferences.reset_preferences(expected_revision=changed['revision'])
    assert reset['values'] == {**preferences.DEFAULTS, 'last-input-folder': '/photos', 'last-output-folder': '/videos'}


@pytest.mark.parametrize('value', ['', 'a/b', 'x' * 201, 'a\0b', 7])
def test_template_fallback_validation_without_naming_module(settings, monkeypatch, value):
    import sys
    monkeypatch.setitem(sys.modules, 'timelapse_maker.naming', None)  # makes the lazy import raise ImportError
    with pytest.raises(ValueError):
        preferences.update_preferences({'export-name-template': value})
    assert preferences.update_preferences({'export-name-template': 'legacy'})['values']['export-name-template'] == 'legacy'


def test_template_validation_delegates_to_naming(settings, monkeypatch):
    import sys
    def validate_template(template):
        if '{bad}' in template:
            raise ValueError('Unknown field: bad')
    monkeypatch.setitem(sys.modules, 'timelapse_maker.naming', SimpleNamespace(validate_template=validate_template))
    with pytest.raises(ValueError, match='Unknown field'):
        preferences.update_preferences({'export-name-template': '{bad}'})
    assert settings.calls == []
    preferences.update_preferences({'export-name-template': '{prefix}_{codec}'})
