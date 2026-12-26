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

    set_int = set_boolean = set_double = set_string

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
    {'processing-backend': 'gpu'}, {'proxy-disk-gib': -1}, {'proxy-disk-gib': 2001}, {'proxy-disk-gib': 1.5},
    {'render-cache-gib': -1}, {'render-cache-gib': 2001}, {'render-cache-gib': 1.5}, {'render-cache-gib': False},
    {'proxy-quality': 'ultra'}, {'proxy-quality': 88}, {'proxy-on-open': 'never'}, {'proxy-on-open': True}, {'last-input-folder': None}, {'last-input-folder': 'a\0b'}])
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
        assert inner() == "auto"
        raise RuntimeError("fixture")

    with pytest.raises(RuntimeError, match="fixture"):
        operation()
    assert inner() == "cuda"


def test_schema_defaults_and_cache_bounds_match_shared_operations():
    from pathlib import Path
    import ast
    import xml.etree.ElementTree as ET
    schema = ET.parse(Path(__file__).parents[1] / 'data/schemas/io.github.reelmesh.TimelapseMaker.gschema.xml')
    keys = {key.attrib['name']: key for key in schema.findall('./schema/key')}
    assert keys.keys() == preferences.DEFAULTS.keys() | set(preferences.WINDOW_KEYS)  # window state shares the schema
    for name, default in preferences.DEFAULTS.items():
        text = keys[name].findtext('default')
        value = text == 'true' if type(default) is bool else ast.literal_eval(text)
        assert value == default
    assert keys['preview-cache-mib'].find('range').attrib == {'min': '128', 'max': '5120'}
    assert keys['proxy-disk-gib'].find('range').attrib == {'min': '0', 'max': '2000'}
    assert keys['render-cache-gib'].find('range').attrib == {'min': '0', 'max': '2000'}
    assert {choice.attrib['value'] for choice in keys['proxy-quality'].findall('./choices/choice')} == {'low', 'medium', 'high'}
    assert {choice.attrib['value'] for choice in keys['proxy-on-open'].findall('./choices/choice')} == {'ask', 'build', 'viewed'}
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


def test_proxy_preferences_roundtrip_and_reset(settings):
    assert preferences.DEFAULTS['proxy-disk-gib'] == 0  # 0 = Automatic, computed for this device
    assert preferences.DEFAULTS['proxy-quality'] == 'medium' and preferences.DEFAULTS['proxy-on-open'] == 'ask'
    for patch in ({'proxy-disk-gib': 1, 'proxy-quality': 'low', 'proxy-on-open': 'build'},
                  {'proxy-disk-gib': 0, 'proxy-quality': 'medium', 'proxy-on-open': 'ask'},
                  {'proxy-disk-gib': 2000, 'proxy-quality': 'high', 'proxy-on-open': 'viewed'}):
        assert preferences.update_preferences(patch)['values'] == {**preferences.DEFAULTS, **patch}
    assert preferences.reset_preferences()['values'] == preferences.DEFAULTS


def test_render_cache_budget_is_automatic_by_default_and_roundtrips(settings):
    assert preferences.DEFAULTS['render-cache-gib'] == 0  # 0 = Automatic, from free disk space
    for value in (1, 2000, 0):
        assert preferences.update_preferences({'render-cache-gib': value})['values']['render-cache-gib'] == value
    preferences.update_preferences({'render-cache-gib': 64})
    assert preferences.reset_preferences()['values']['render-cache-gib'] == 0


def test_render_cache_rows_budget_and_clear_call_owner(monkeypatch, tmp_path):
    """GUI: run in the guarded runtime only."""
    from timelapse_maker import preferences_ui
    from timelapse_maker.app import Gdk
    from timelapse_maker.preferences import DEFAULTS, update_preferences
    from test_relink_ui import window_for_test, settle
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    update_preferences(DEFAULTS)
    window = window_for_test(full=True)
    calls, opened, measured = [], [], []

    def summary():
        measured.append(1)
        # The owner measures the automatic allowance. Preferences applies the manual cap.
        return 6 * 2**30 // 5, 38.4 * 2**30
    monkeypatch.setattr(window, 'render_cache_summary', summary, raising=False)
    monkeypatch.setattr(window, 'render_cache_folder', lambda: tmp_path, raising=False)
    monkeypatch.setattr(window, 'clear_render_cache', lambda: calls.append('clear'), raising=False)
    monkeypatch.setattr(preferences_ui, 'open_folder', lambda parent, path, callback: opened.append((parent, path)))
    try:
        window._show_preferences(); settle()
        dialog = window._preferences_window
        spin, auto = dialog.controls['render-cache-gib'], dialog.render_auto
        buttons = (dialog.open_renders, dialog.clear_renders)
        assert dialog.render_usage.get_label() == '1.2 of 38.4 GB'
        assert dialog.render_level.get_value() == pytest.approx(1.2 / 38.4)
        assert auto.get_active() and not spin.get_sensitive()
        assert dialog.render_budget_label.get_label() == 'Automatic · currently 38.4 GB'
        assert spin.get_value_as_int() == 38  # seeded, so turning Automatic off never starts at 1 GB

        auto.set_active(False); settle()
        assert preferences.read_preferences()['values']['render-cache-gib'] == 38
        assert spin.get_sensitive() and dialog.render_budget_label.get_label() == ''
        assert dialog.render_usage.get_label() == '1.2 of 38 GB'
        assert dialog.render_level.get_value() == pytest.approx(1.2 / 38)
        spin.set_value(50); settle()
        assert preferences.read_preferences()['values']['render-cache-gib'] == 50
        assert dialog.render_usage.get_label() == '1.2 of 38.4 GB'
        assert dialog.render_budget_label.get_label() == 'Available after reserves · 38.4 GB'
        auto.set_active(True); settle()
        assert preferences.read_preferences()['values']['render-cache-gib'] == 0 and not spin.get_sensitive()
        assert dialog.render_budget_label.get_label() == 'Automatic · currently 38.4 GB'

        dialog.open_renders.emit('clicked'); settle()
        assert opened == [(dialog, tmp_path)] and not dialog.error.get_text()

        dialog.clear_renders.emit('clicked'); settle()
        alert = dialog._clear_renders_dialog
        assert alert.get_heading() == 'Clear rendered effects?' and '1.2 GB' in alert.get_body()
        assert alert.get_close_response() == 'cancel' and alert.get_default_response() == 'cancel'
        alert.emit('response', 'cancel'); alert.force_close(); settle()
        assert calls == [] and all(button.get_sensitive() for button in buttons)
        count = len(measured)
        dialog.clear_renders.emit('clicked'); settle()
        dialog._clear_renders_dialog.emit('response', 'clear'); dialog._clear_renders_dialog.force_close(); settle()
        assert calls == ['clear'] and len(measured) > count and not dialog.error.get_text()
        assert all(button.get_sensitive() for button in buttons) and dialog.render_usage.get_label() == '1.2 of 38.4 GB'
        dialog.close(); settle()
    finally:
        window._stop_background_work(); window.destroy(); settle()
        update_preferences(DEFAULTS)


def test_render_cache_section_hidden_without_owner_support(monkeypatch):
    """GUI: run in the guarded runtime only."""
    from timelapse_maker.app import Gdk
    from test_relink_ui import window_for_test, settle
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    window = window_for_test(full=True)
    for name in ('render_cache_summary', 'render_cache_folder', 'clear_render_cache'):
        if hasattr(type(window), name): monkeypatch.delattr(type(window), name)
    try:
        window._show_preferences(); settle()
        dialog = window._preferences_window
        assert not dialog.render_usage.get_mapped() and not dialog.clear_renders.get_sensitive()
        dialog.close(); settle()
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_processing_backend_default_and_validation(settings):
    assert preferences.DEFAULTS['processing-backend'] == 'auto'  # the hardware policy decides
    for value in ('auto', 'cpu', 'cuda', 'hip'):
        assert preferences.update_preferences({'processing-backend': value})['values']['processing-backend'] == value
    for value in ('gpu', 'CUDA', '', 1):
        with pytest.raises(ValueError):
            preferences.update_preferences({'processing-backend': value})


PERFORMANCE = {
    'compute': 'cuda', 'present': 'Intel UHD Graphics',
    'reasons': ['NVIDIA computes effects; Intel drives the display.'], 'support': 'Tested',
    'gpus': [{'name': 'Intel UHD Graphics', 'vendor': 'Intel', 'vram_total': None, 'drives_display': True},
             {'name': 'NVIDIA Quadro RTX 3000', 'vendor': 'NVIDIA', 'vram_total': 6 * 2**30, 'drives_display': False}],
    'cpu': 'Intel Core i7-10850H · 12 threads', 'ram_total': 32 * 2**30,
    'budgets': {'ceiling': 15 * 2**30, 'reserve': 3.2 * 2**30, 'frame_cache': 7.5 * 2**30,
                'worker_mib': 4096, 'contained': True},
}


def test_profile_cache_controls_and_opt_in_copy_measurement(tmp_path, monkeypatch):
    from timelapse_maker import hardware
    from timelapse_maker.app import Gdk
    from test_relink_ui import window_for_test, settle
    if Gdk.Display.get_default() is None:
        pytest.skip('requires guarded Wayland')
    preferences.update_preferences(preferences.DEFAULTS)
    window = window_for_test(full=True)
    calls = []
    def measure():
        calls.append(True)
        return {'median_ms': 0.6, 'p95_ms': 1.1}
    monkeypatch.setattr(hardware, 'frame_copy_benchmark', measure)
    monkeypatch.setattr(window, 'performance_summary', lambda: dict(PERFORMANCE, profile={'Profile': 'Custom'}))
    try:
        original = window.history.current
        window._show_preferences()
        settle()
        dialog = window._preferences_window
        profile = dialog.controls['resource-profile']
        assert profile.get_active_id() == 'balanced' and not dialog.custom_profile.get_visible()
        profile.set_active_id('custom')
        assert dialog.custom_profile.get_visible()
        dialog._auto['worker-threads'].set_active(False)
        dialog.controls['worker-threads'].set_value(3)
        dialog.controls['worker-priority'].set_active_id('low')
        dialog.controls['cache-idle-days'].set_value(14)
        folders = (str(tmp_path / 'one'), str(tmp_path / 'two'))
        dialog.change('cache-roots', '\n'.join(folders))
        dialog._change_cache_folder(1, -1)
        assert dialog._cache_paths == folders[::-1]
        dialog._change_cache_folder(0, 0)
        values = preferences.read_preferences()['values']
        assert values['cache-roots'] == folders[0] and values['cache-idle-days'] == 14
        assert values['worker-threads'] == 3 and values['worker-priority'] == 'low'
        assert values['resource-profile'] == 'custom'
        assert not calls
        dialog.benchmark.emit('clicked')
        settle()
        assert calls == [True] and '0.60 ms' in dialog.benchmark_status.get_label()
        assert window.history.current == original
        dialog.close()
        settle()
    finally:
        window._stop_background_work()
        window.destroy()
        settle()
        preferences.update_preferences(preferences.DEFAULTS)


def test_preferences_recovers_when_probe_workers_cannot_start(monkeypatch):
    from timelapse_maker import hardware, preferences_ui
    from timelapse_maker.app import Gdk
    from test_relink_ui import window_for_test, settle
    if Gdk.Display.get_default() is None:
        pytest.skip('requires guarded Wayland')
    window = window_for_test(full=True)
    original = preferences_ui.threading

    def unavailable():
        raise RuntimeError('No worker available')

    monkeypatch.setattr(preferences_ui, 'threading', SimpleNamespace(
        Thread=lambda **kwargs: SimpleNamespace(start=unavailable)))
    try:
        window._show_preferences()
        settle()
        dialog = window._preferences_window
        assert 'Could not measure' in dialog.cache_usage.get_label()
        assert 'Could not measure' in dialog.proxy_usage.get_label() and dialog.proxy_level.get_value() == 0
        assert 'Could not measure' in dialog.render_usage.get_label() and dialog.render_level.get_value() == 0
        assert all(button.get_sensitive() for button in (dialog.clear_cache, dialog.clear_proxies, dialog.clear_renders))
        assert 'No worker available' in dialog.device_status.get_label()
        assert not dialog.performance_rows.get_visible()
        dialog.benchmark.emit('clicked')
        dialog.copy_report.emit('clicked')
        assert dialog.benchmark.get_sensitive() and 'No worker available' in dialog.benchmark_status.get_label()
        assert dialog.copy_report.get_sensitive() and 'No worker available' in dialog.report_status.get_label()

        monkeypatch.setattr(preferences_ui, 'threading', original)
        monkeypatch.setattr(hardware, 'frame_copy_benchmark', lambda: {'median_ms': 1.2, 'p95_ms': 2.4})
        dialog.benchmark.emit('clicked')
        settle()
        assert dialog.benchmark.get_sensitive() and '1.20 ms' in dialog.benchmark_status.get_label()
    finally:
        if window._preferences_window is not None:
            window._preferences_window.close()
        window._stop_background_work()
        window.destroy()
        settle()


def test_performance_section_shows_devices_budgets_and_copies_report(monkeypatch):
    """GUI: run in the guarded runtime only."""
    from timelapse_maker.app import Gdk
    from timelapse_maker.preferences import DEFAULTS, update_preferences
    from test_relink_ui import window_for_test, settle
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    update_preferences(DEFAULTS)
    window = window_for_test(full=True)
    summary = dict(PERFORMANCE)
    calls = []

    def performance_summary():
        calls.append(preferences.read_preferences()['values']['processing-backend'])
        return summary
    monkeypatch.setattr(window, 'performance_summary', performance_summary, raising=False)
    monkeypatch.setattr(window, 'diagnose_report', lambda: 'Timelapse Maker diagnostic report', raising=False)
    try:
        window._show_preferences(); settle()
        dialog = window._preferences_window
        assert dialog.device_status.get_label() == 'Using NVIDIA Quadro RTX 3000 for effects · display on Intel UHD Graphics'
        assert dialog.device_reasons.get_label() == 'NVIDIA computes effects; Intel drives the display.'
        assert dialog.support_tag.get_label() == 'Tested' and dialog.support_tag.get_visible()
        assert dialog.memory_text.get_label() == ('Up to 15.0 GB for editing · 3.2 GB kept free for other apps · '
                                                  'frame cache up to 7.5 GB')
        assert not dialog.memory_note.get_visible()
        assert dialog.hardware_text.get_label() == ('Intel Core i7-10850H · 12 threads\n32.0 GB memory\n'
                                                    'Intel UHD Graphics\nNVIDIA Quadro RTX 3000 · 6.0 GB video memory')
        assert dialog.performance_rows.get_visible()

        summary.update(compute='cpu', present=None, reasons=['CUDA module needs driver 550 or newer.'],
                       support='Expected to work', budgets=dict(PERFORMANCE['budgets'], contained=False))
        # Automatic is the default now, so choosing CPU is the change that re-measures.
        dialog.controls['processing-backend'].set_active_id('cpu'); settle()
        assert preferences.read_preferences()['values']['processing-backend'] == 'cpu' and calls[-1] == 'cpu'
        assert dialog.device_status.get_label() == 'Using the CPU for effects'
        assert dialog.device_reasons.get_label() == 'CUDA module needs driver 550 or newer.'
        assert dialog.support_tag.get_label() == 'Expected to work'
        assert dialog.memory_note.get_visible()
        assert dialog.memory_note.get_label() == 'No GPU memory safety limit is in force'

        monkeypatch.setattr(window, 'performance_summary', lambda: (_ for _ in ()).throw(OSError('probe timed out')),
                            raising=False)
        dialog._refresh_performance(); settle()
        assert dialog.device_status.get_label() == 'Could not check hardware: probe timed out'
        assert not dialog.performance_rows.get_visible() and not dialog.support_tag.get_visible()

        dialog.copy_report.emit('clicked'); settle()
        assert dialog.report_status.get_label() == 'Report copied — attach it to a GitHub issue'
        assert dialog.copy_report.get_sensitive()
        copied = []
        clipboard = dialog.get_clipboard()
        clipboard.read_text_async(None, lambda board, result: copied.append(board.read_text_finish(result)))
        settle()
        assert copied == ['Timelapse Maker diagnostic report']
        dialog.close(); settle()
    finally:
        window._stop_background_work(); window.destroy(); settle()
        update_preferences(DEFAULTS)


def test_performance_rows_hidden_without_owner_support(monkeypatch):
    """GUI: run in the guarded runtime only."""
    from timelapse_maker.app import Gdk
    from test_relink_ui import window_for_test, settle
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    window = window_for_test(full=True)
    for name in ('performance_summary', 'diagnose_report'):
        if hasattr(type(window), name): monkeypatch.delattr(type(window), name)
    try:
        window._show_preferences(); settle()
        dialog = window._preferences_window
        assert dialog.controls['processing-backend'].get_visible()
        assert not dialog.device_status.get_mapped() and not dialog.performance_rows.get_visible()
        assert not dialog.copy_report.get_sensitive()
        dialog.close(); settle()
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_gigabytes_drop_a_trailing_zero():
    from timelapse_maker.preferences_ui import gigabytes
    assert (gigabytes(50 * 2**30), gigabytes(38.4 * 2**30), gigabytes(0)) == ('50', '38.4', '0')


def test_proxy_media_rows_and_clear_call_owner(monkeypatch, tmp_path):
    """GUI: run in the guarded runtime only."""
    from timelapse_maker import preferences_ui
    from timelapse_maker.app import Gdk
    from timelapse_maker.preferences import DEFAULTS, update_preferences
    from test_relink_ui import window_for_test, settle
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    update_preferences(DEFAULTS)
    window = window_for_test(full=True)
    calls, opened = [], []
    monkeypatch.setattr(window, 'proxy_media_summary', lambda: (3 * 2**30 // 2, 41), raising=False)
    monkeypatch.setattr(window, 'proxy_budget', lambda: 20 * 2**30, raising=False)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    monkeypatch.setattr(window, 'proxy_media_folder', lambda: tmp_path, raising=False)
    monkeypatch.setattr(window, 'remove_unused_proxy_media', lambda: calls.append('remove'), raising=False)
    monkeypatch.setattr(window, 'clear_proxy_media', lambda: calls.append('clear'), raising=False)
    monkeypatch.setattr(preferences_ui, 'open_folder', lambda parent, path, callback: opened.append((parent, path)))
    try:
        window._show_preferences(); settle()
        dialog = window._preferences_window
        buttons = (dialog.open_proxies, dialog.remove_proxies, dialog.clear_proxies)
        assert dialog.controls['proxy-quality'].get_active_id() == 'medium'
        spin, auto = dialog.controls['proxy-disk-gib'], dialog.proxy_auto
        assert auto.get_active() and not spin.get_sensitive() and spin.get_value_as_int() == 20  # seeded
        assert dialog.proxy_budget_label.get_label() == 'Automatic · currently 20 GB'
        assert dialog.controls['proxy-on-open'].get_active_id() == 'ask'
        assert dialog.proxy_usage.get_visible() and dialog.proxy_usage.get_label() == '1.5 of 20 GB · 41 sequences'
        assert dialog.proxy_level.get_value() == pytest.approx(1.5 / 20)
        auto.set_active(False); settle()
        assert preferences.read_preferences()['values']['proxy-disk-gib'] == 20 and spin.get_sensitive()
        assert dialog.proxy_budget_label.get_label() == ''
        assert dialog.cache_usage.get_label().startswith('Using')  # measured on open, no expander needed
        dialog.controls['proxy-quality'].set_active_id('high')
        dialog.controls['proxy-on-open'].set_active_id('viewed')
        dialog.controls['proxy-disk-gib'].set_value(50); settle()
        values = preferences.read_preferences()['values']
        assert values['proxy-quality'] == 'high' and values['proxy-disk-gib'] == 50 and values['proxy-on-open'] == 'viewed'
        assert dialog.proxy_usage.get_label() == '1.5 of 20 GB · 41 sequences'
        assert dialog.proxy_budget_label.get_label() == 'Available after reserves · 20 GB'

        dialog.open_proxies.emit('clicked'); settle()
        assert opened == [(dialog, tmp_path)] and not dialog.error.get_text()

        dialog.remove_proxies.emit('clicked'); settle()
        assert calls == ['remove'] and dialog.proxy_usage.get_label() == 'Removing…'
        assert not any(button.get_sensitive() for button in buttons)
        dialog._refresh_proxy_usage(); settle()  # the owner's completion callback
        assert all(button.get_sensitive() for button in buttons)
        assert dialog.proxy_usage.get_label() == '1.5 of 20 GB · 41 sequences'

        dialog.clear_proxies.emit('clicked'); settle()
        alert = dialog._clear_dialog
        assert alert.get_heading() == 'Clear all proxies?' and '1.5 GB' in alert.get_body()
        assert alert.get_close_response() == 'cancel' and alert.get_default_response() == 'cancel'
        alert.emit('response', 'cancel'); alert.force_close(); settle()
        assert calls == ['remove'] and all(button.get_sensitive() for button in buttons)
        dialog.clear_proxies.emit('clicked'); settle()
        dialog._clear_dialog.emit('response', 'clear'); dialog._clear_dialog.force_close(); settle()
        assert calls == ['remove', 'clear'] and dialog.proxy_usage.get_label() == 'Clearing…'
        assert not any(button.get_sensitive() for button in buttons) and not dialog.error.get_text()
        dialog._refresh_proxy_usage(); settle()
        assert all(button.get_sensitive() for button in buttons)
        auto.set_active(True); settle()
        assert preferences.read_preferences()['values']['proxy-disk-gib'] == 0 and not spin.get_sensitive()
        assert dialog.proxy_usage.get_label() == '1.5 of 20 GB · 41 sequences'
        dialog.close(); settle()
    finally:
        window._stop_background_work(); window.destroy(); settle()
        update_preferences(DEFAULTS)


def test_proxy_sizes_never_read_as_zero_gigabytes():
    from timelapse_maker.preferences_ui import proxy_size
    assert (proxy_size(0), proxy_size(5 * 2**20), proxy_size(3 * 2**30 // 2)) == ('0 MB', '5 MB', '1.5 GB')


def test_proxy_budget_without_owner_support_reads_automatic(monkeypatch, tmp_path):
    """GUI: run in the guarded runtime only."""
    from timelapse_maker.app import Gdk
    from timelapse_maker.preferences import DEFAULTS, update_preferences
    from test_relink_ui import window_for_test, settle
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    update_preferences(DEFAULTS)
    window = window_for_test(full=True)
    if hasattr(type(window), 'proxy_budget'): monkeypatch.delattr(type(window), 'proxy_budget')
    monkeypatch.setattr(window, 'proxy_media_summary', lambda: (129 * 2**20, 1), raising=False)
    try:
        window._show_preferences(); settle()
        dialog = window._preferences_window
        spin, auto = dialog.controls['proxy-disk-gib'], dialog.proxy_auto
        assert auto.get_active() and dialog.proxy_budget_label.get_label() == 'Automatic'
        assert dialog.proxy_usage.get_label() == '129 MB · 1 sequence' and dialog.proxy_level.get_value() == 0
        auto.set_active(False); settle()  # the manual cap starts at the placeholder, never 1 GB
        assert preferences.read_preferences()['values']['proxy-disk-gib'] == 20
        assert dialog.proxy_usage.get_label() == '129 MB of 20 GB · 1 sequence'
        spin.set_value(30); settle()
        assert preferences.read_preferences()['values']['proxy-disk-gib'] == 30
        auto.set_active(True); settle()
        assert preferences.read_preferences()['values']['proxy-disk-gib'] == 0 and not spin.get_sensitive()
        dialog.close(); settle()
    finally:
        window._stop_background_work(); window.destroy(); settle()
        update_preferences(DEFAULTS)


class FakeWidget:
    def __init__(self, active=True, value=20):
        self.label, self.level, self.active, self.value = '', None, active, value
        self.sensitive = True

    def set_label(self, text): self.label = text
    def get_label(self): return self.label
    def set_visible(self, visible): self.visible = visible
    def set_sensitive(self, sensitive): self.sensitive = sensitive
    def get_sensitive(self): return self.sensitive
    def set_value(self, value): self.value = self.level = value
    def get_value_as_int(self): return round(self.value)
    def get_active(self): return self.active


def fake_dialog(**fields):
    """Calls PreferencesWindow methods on plain objects, so the logic is tested without a display."""
    from types import MethodType
    from timelapse_maker.preferences_ui import PreferencesWindow
    dialog = SimpleNamespace(_syncing=False, **fields)
    for name in ('_show_budget', '_effective_budget', '_show_proxy_usage', '_gpu_limit_response',
                 '_probe', '_benchmark', '_copy_report', '_refresh_usage'):
        setattr(dialog, name, MethodType(getattr(PreferencesWindow, name), dialog))
    return dialog


@pytest.fixture
def deferred_probes(monkeypatch):
    from timelapse_maker import preferences_ui
    work, results = [], []
    monkeypatch.setattr(preferences_ui, 'threading', SimpleNamespace(
        Thread=lambda target, **kwargs: SimpleNamespace(start=lambda: work.append(target))))
    monkeypatch.setattr(preferences_ui, 'GLib', SimpleNamespace(
        idle_add=lambda *items: results.append(items), SOURCE_REMOVE=False))
    return work, results


@pytest.mark.parametrize('closed_before_work', [False, True])
def test_closed_preferences_ignore_pending_benchmark_and_clipboard(monkeypatch, deferred_probes, closed_before_work):
    from timelapse_maker import hardware
    work, results = deferred_probes
    called = []

    def benchmark():
        called.append(True)
        return {'median_ms': 1.2, 'p95_ms': 2.4}

    monkeypatch.setattr(hardware, 'frame_copy_benchmark', benchmark)
    dialog = fake_dialog(owner=SimpleNamespace(diagnose_report=lambda: 'private report'), _open=True,
                         benchmark=FakeWidget(), benchmark_status=FakeWidget(), copy_report=FakeWidget(),
                         report_status=FakeWidget(), get_clipboard=lambda: pytest.fail('copied after close'))
    dialog._benchmark()
    dialog._benchmark()
    dialog._copy_report()
    assert len(work) == 2 and not dialog.benchmark.sensitive and not dialog.copy_report.sensitive
    if closed_before_work:
        dialog._open = False
    for measure in work:
        measure()
    assert len(results) == 2
    assert called == ([] if closed_before_work else [True])
    dialog._open = False
    for done, *args in results:
        done(*args)
    assert not dialog.benchmark.sensitive and not dialog.copy_report.sensitive
    assert dialog.benchmark_status.label == 'Measuring…' and dialog.report_status.label == 'Preparing report…'


@pytest.mark.parametrize('reason', ['closed', 'playing', 'rendering'])
def test_benchmark_does_not_start_when_unavailable(reason, deferred_probes):
    work, _ = deferred_probes
    owner = SimpleNamespace(_playing=reason == 'playing', _rendering=reason == 'rendering')
    dialog = fake_dialog(owner=owner, _open=reason != 'closed', benchmark=FakeWidget(), benchmark_status=FakeWidget())
    dialog._benchmark()
    assert not work and dialog.benchmark.sensitive
    expected = '' if reason == 'closed' else 'Stop playback or wait for the export to finish.'
    assert dialog.benchmark_status.label == expected


def test_old_preview_cache_measurement_cannot_replace_newer_failure(monkeypatch, tmp_path, deferred_probes):
    from timelapse_maker import preferences_ui
    work, results = deferred_probes
    dialog = fake_dialog(owner=SimpleNamespace(_preview_cache_root=lambda: tmp_path), _open=True,
                         _usage_generation=0, cache_usage=FakeWidget())
    dialog._refresh_usage()
    work[0]()

    def fail(_root):
        raise OSError('Drive unavailable')

    monkeypatch.setattr(preferences_ui, 'cache_usage', fail)
    dialog._refresh_usage()
    work[1]()
    assert len(results) == 2
    for done, *args in reversed(results):
        done(*args)
    assert dialog.cache_usage.label == 'Could not measure preview cache'


@pytest.mark.parametrize('automatic, budget, label, usage, level', [
    (True, 20 * 2**30, 'Automatic · currently 20 GB', '129 MB of 20 GB · 2 sequences', 129 / 20 / 1024),
    (True, None, 'Automatic', '129 MB · 2 sequences', 0),
    (True, 0, 'Automatic · currently 0 GB', '129 MB of 0 GB · 2 sequences', 0),
    (False, 0, 'Available after reserves · 0 GB', '129 MB of 0 GB · 2 sequences', 0),
    (False, 64 * 2**30, '', '129 MB of 30 GB · 2 sequences', 129 / 30 / 1024),
])
def test_proxy_usage_uses_the_effective_budget(automatic, budget, label, usage, level):
    spin = FakeWidget(value=30)
    dialog = fake_dialog(_auto={'proxy-disk-gib': FakeWidget(automatic)}, controls={'proxy-disk-gib': spin},
                         proxy_budget_label=FakeWidget(), proxy_usage=FakeWidget(), proxy_level=FakeWidget(),
                         _proxy_summary=(129 * 2**20, 2), _proxy_budget=budget)
    dialog._show_proxy_usage()
    assert dialog.proxy_budget_label.label == label and dialog.proxy_usage.label == usage
    assert dialog.proxy_level.level == pytest.approx(level)
    expected = 30 if not automatic or budget is None else max(1, round(budget / 2**30))
    assert spin.value == expected  # Automatic seeds the manual cap


@pytest.mark.parametrize('response, outcome, message', [
    ('enable', '~/.config/systemd/user/app.scope.d/memory.conf',
     'Installed at ~/.config/systemd/user/app.scope.d/memory.conf. Log out and back in to use the NVIDIA card.'),
    ('enable', FileExistsError(17, 'File exists', '/home/someone/x.conf'),
     'A different limit file already exists at /home/someone/x.conf; review it by hand.'),
    ('enable', PermissionError(13, 'Permission denied'), 'Could not install: [Errno 13] Permission denied'),
    ('cancel', 'unused', ''),
])
def test_gpu_limit_confirmation_calls_owner_and_reports(response, outcome, message):
    calls, refreshed = [], []

    def enable_gpu_limit():
        calls.append(1)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    dialog = fake_dialog(owner=SimpleNamespace(enable_gpu_limit=enable_gpu_limit), limit_status=FakeWidget(),
                         _refresh_performance=lambda: refreshed.append(1))
    dialog._gpu_limit_response(None, response)
    assert dialog.limit_status.label == message
    assert calls == refreshed == ([1] if response == 'enable' else [])  # re-measured after installing


CONTAINMENT = {
    'contained': 'The kernel limits this app to 15.6 GB with no swap.',
    'installable': 'Not in force: GPU work stays on the CPU.',
    'pending': 'Installed; applies after you log out and back in.',
    'unavailable': 'Your system does not offer per-app limits (no systemd user session).',
}


def test_gpu_limit_row_follows_containment_and_confirms(monkeypatch):
    """GUI: run in the guarded runtime only."""
    from timelapse_maker.app import Gdk
    from test_relink_ui import window_for_test, settle
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    window = window_for_test(full=True)
    summary, calls = dict(PERFORMANCE), []
    monkeypatch.setattr(window, 'performance_summary', lambda: summary, raising=False)

    def enable_gpu_limit():
        calls.append(1)
        if len(calls) == 2:
            raise FileExistsError('/srv/limit.conf')
        summary.update(containment='pending', containment_detail=CONTAINMENT['pending'])
        return '~/.config/systemd/user/limit.conf'
    monkeypatch.setattr(window, 'enable_gpu_limit', enable_gpu_limit, raising=False)
    try:
        window._show_preferences(); settle()
        dialog = window._preferences_window
        assert not dialog.limit_row.get_visible()  # an older owner reports no containment
        for state, detail in CONTAINMENT.items():
            summary.update(containment=state, containment_detail=detail)
            dialog._refresh_performance(); settle()
            assert dialog.limit_row.get_visible() and dialog.limit_detail.get_label() == detail
            assert dialog.enable_limit.get_visible() == (state == 'installable')
            assert not dialog.memory_note.get_visible()  # the limit row explains it instead

        dialog.enable_limit.emit('clicked'); settle()
        alert = dialog._limit_dialog
        assert alert.get_heading() == 'Enable the GPU safety limit?' and 'half of this' in alert.get_body()
        assert alert.get_close_response() == 'cancel' and alert.get_default_response() == 'cancel'
        alert.emit('response', 'cancel'); alert.force_close(); settle()
        assert calls == [] and dialog.limit_status.get_label() == ''

        dialog.enable_limit.emit('clicked'); settle()
        dialog._limit_dialog.emit('response', 'enable'); dialog._limit_dialog.force_close(); settle()
        assert calls == [1]
        assert dialog.limit_status.get_label() == ('Installed at ~/.config/systemd/user/limit.conf. '
                                                   'Log out and back in to use the NVIDIA card.')
        assert dialog.limit_detail.get_label() == CONTAINMENT['pending'] and not dialog.enable_limit.get_visible()

        summary.update(containment='installable', containment_detail=CONTAINMENT['installable'])
        dialog._refresh_performance(); settle()
        dialog.enable_limit.emit('clicked'); settle()
        dialog._limit_dialog.emit('response', 'enable'); dialog._limit_dialog.force_close(); settle()
        assert calls == [1, 1] and dialog.limit_status.get_label() == (
            'A different limit file already exists at /srv/limit.conf; review it by hand.')
        dialog.close(); settle()
    finally:
        window._stop_background_work(); window.destroy(); settle()
