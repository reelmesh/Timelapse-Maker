"""Display-free checks for interface scaling and its preferences."""
import pytest

from timelapse_maker import preferences
from timelapse_maker.ui_scale import current_scale, fitting_scale, scale_css
from test_preferences import settings  # noqa: F401  (GSettings-free fixture)


@pytest.mark.parametrize('text, scale, expected', [
    ('border: 1px solid red;', 0.5, 'border: 1px solid red;'),       # hairline kept
    ('margin: 0px;', 2.0, 'margin: 0px;'),
    ('min-height: 12px;', 0.8, 'min-height: 10px;'),                 # 9.6 -> 10
    ('padding: 3px;', 0.5, 'padding: 2px;'),                         # 1.5 rounds half away from zero
    ('padding: 2px;', 0.25, 'padding: 1px;'),                        # never below 1px
    ('margin: -2.5px -3px;', 0.5, 'margin: -1px -2px;'),             # -1.25 -> -1, -1.5 -> -2
    ('margin: -1px;', 2.0, 'margin: -1px;'),
    ('width: .5px 24px;', 2.0, 'width: 1px 48px;'),
    ('a { padding: 4px 6px; }', 1.25, 'a { padding: 5px 8px; }'),    # 7.5 -> 8
])
def test_scale_css_lengths(text, scale, expected):
    assert scale_css(text, scale) == expected


def test_scale_css_leaves_other_values_alone():
    text = ('.icon-16px, #x { color: #1a1c1e; background: rgba(10, 20, 30, 0.5); font-weight: 600; '
            'font-size: 1.2em; transition: 200ms; -gtk-icon-size: 16px; }')
    assert scale_css(text, 0.5) == text.replace('-gtk-icon-size: 16px', '-gtk-icon-size: 8px')


@pytest.mark.parametrize('size, expected', [
    ((1920, 1080), 1.0), ((1536, 864), 0.8), ((1280, 720), 0.65), ((1920, 1080), 1.0),
    ((2560, 1440), 1.0), ((800, 600), 0.5), ((1920, 999), 0.95),
])
def test_fitting_scale(size, expected):
    result = fitting_scale(*size)
    assert result == expected
    if result > 0.5:
        assert size[0] / result >= 1920 and size[1] / result >= 1000


def test_current_scale_defaults_to_one():
    assert current_scale() == 1.0


@pytest.mark.parametrize('value', [0.5, 2.0, 1.25, 1])
def test_interface_scale_accepts_range(settings, value):  # noqa: F811
    result = preferences.update_preferences({'interface-scale': value})['values']['interface-scale']
    assert result == float(value) and type(result) is float


@pytest.mark.parametrize('patch', [{'interface-scale': 0.4}, {'interface-scale': 2.1}, {'interface-scale': '1'},
                                   {'interface-scale': True}, {'interface-scale': float('nan')},
                                   {'icon-style': 'grey'}, {'icon-style': 1}])
def test_appearance_preferences_reject_invalid(settings, patch):  # noqa: F811
    with pytest.raises(ValueError):
        preferences.update_preferences(patch)
    assert settings.calls == []


def test_icon_style_roundtrip_and_defaults(settings):  # noqa: F811
    assert preferences.DEFAULTS['interface-scale'] == 1.0 and preferences.DEFAULTS['icon-style'] == 'color'
    assert preferences.update_preferences({'icon-style': 'mono'})['values']['icon-style'] == 'mono'


def test_reset_clears_interface_scale_so_the_app_fits_the_monitor_again():
    from test_preferences import MemorySettings
    from timelapse_maker import preferences
    settings = MemorySettings()
    settings.reset = lambda key: settings.values.__setitem__(key, preferences.DEFAULTS[key]) or settings.calls.append(('reset', key))
    preferences.update_preferences({'interface-scale': 0.8}, settings=settings)
    result = preferences.reset_preferences(settings=settings)
    assert ('reset', 'interface-scale') in settings.calls and result['values']['interface-scale'] == 1.0


def test_sequence_order_row_gap_follows_the_interface_scale(monkeypatch):
    from timelapse_maker import sequence_order_ui
    for scale, gap in ((1.0, 8), (0.75, 6), (0.5, 4), (1.25, 10)):
        monkeypatch.setattr(sequence_order_ui, 'current_scale', lambda scale=scale: scale)
        assert sequence_order_ui._row_gap() == gap
