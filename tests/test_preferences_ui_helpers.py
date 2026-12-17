"""Display-free checks for Preferences window helpers."""
from pathlib import Path

import pytest

gi = pytest.importorskip('gi')
gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')
from timelapse_maker import preferences_ui  # noqa: E402


def test_home_path_and_not_set():
    home = str(Path.home())
    assert preferences_ui.home_path(home + '/Videos/Studio') == '~/Videos/Studio'
    assert preferences_ui.home_path(home + 'x/other') == home + 'x/other'
    assert preferences_ui.home_path('') is None


def test_cache_usage_is_bounded_and_ignores_missing(tmp_path):
    for index in range(5):
        (tmp_path / f'{index}.bin').write_bytes(b'x' * 10)
    assert preferences_ui.cache_usage(tmp_path) == 50
    assert preferences_ui.cache_usage(tmp_path, limit=2) == 20
    assert preferences_ui.cache_usage(tmp_path / 'missing') == 0


def test_example_name_and_presets_validate():
    assert preferences_ui.example_name('{prefix} – {sequence}') == 'Studio drawing – P1290001.mp4'
    assert preferences_ui.example_name('{prefix}_{sequence}_{codec}', 'A') == 'A_P1290001_h264.mp4'
    from timelapse_maker.preferences import _validate
    for template in preferences_ui.TEMPLATE_PRESETS:
        _validate({'export-name-template': template})
