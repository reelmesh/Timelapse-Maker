"""Focused control logic checks; no display, media jobs or renderer."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from timelapse_maker.engine import RenderSettings, RETIME_PRESETS, TimingMap
from timelapse_maker.retime import validate_nodes
from timelapse_maker.retime_ui import RetimeEditor, preset_nodes
from timelapse_maker.timing_ui import TrimEditor


@pytest.mark.parametrize('key', RETIME_PRESETS)
def test_new_preset_uses_displayed_nodes_for_playback(key):
    nodes = preset_nodes(key)
    validate_nodes(nodes)
    assert 2 <= len(nodes) <= 7
    assert all(node.mode == 'linked' for node in nodes)
    changed = []
    settings = RenderSettings(retime_enabled=True, retime_preset=key)
    editor = SimpleNamespace(sequence=object(), settings=settings,
                             owner=SimpleNamespace(_set_timing_settings=changed.append))
    RetimeEditor._legacy(editor, key)
    applied, = changed
    assert applied.retime_nodes == nodes and applied.retime_preset == key
    clock = TimingMap(applied, 120)
    assert clock.curve is not None
    assert clock.curve == TimingMap(replace(applied, retime_preset='linear'), 120).curve
    assert RetimeEditor._preset_active(SimpleNamespace(settings=applied), key)
    assert not RetimeEditor._legacy_active(SimpleNamespace(settings=applied))


def test_constant_duration_excludes_hold_and_clears_ramp():
    changed = []
    editor = SimpleNamespace(_syncing=False, sequence=SimpleNamespace(frame_count=120),
                             settings=RenderSettings(input_fps=24, hold_seconds=3, retime_preset='ease_in'),
                             first=object(), last=object(), speed=object(), speed_percent=object(),
                             duration=SimpleNamespace(get_value=lambda: 2.5))
    editor._change = lambda **values: changed.append(replace(editor.settings, **values))
    editor._constant_speed = lambda value: TrimEditor._constant_speed(editor, value)
    TrimEditor._edited(editor, editor.duration)
    assert changed[0].retime_speed == 2
    timing = TimingMap(changed[0], 120)
    assert timing.moving_frames / changed[0].output_fps == 2.5
    assert timing.duration == 5.5
    assert changed[0].retime_preset == 'linear'


def test_hold_toggle_preserves_disabled_value_and_reset_keeps_framing():
    changed = []
    editor = SimpleNamespace(_syncing=False, sequence=object(),
                             settings=RenderSettings(crop_enabled=True, crop_width=200, crop_height=100, hold_saved_seconds=2.25),
                             hold_enabled=SimpleNamespace(get_active=lambda: False))
    editor._change = lambda **values: changed.append(replace(editor.settings, **values))
    TrimEditor._hold_toggled(editor)
    assert changed[-1].hold_seconds == 0
    editor.hold_enabled.get_active = lambda: True
    TrimEditor._hold_toggled(editor)
    assert changed[-1].hold_seconds == 2.25
    TrimEditor._reset_all(editor)
    assert changed[-1].crop_enabled and changed[-1].crop_width == 200
    assert changed[-1].retime_speed == 1 and changed[-1].hold_seconds == 0


def test_preset_linked_handles_are_smooth_and_bounded():
    from timelapse_maker.retime import MIN_SPEED, MAX_SPEED, speed_at
    for key in RETIME_PRESETS:
        nodes = preset_nodes(key)
        for node in nodes:
            assert node.in_slope == node.out_slope
        for index in range(101):
            assert MIN_SPEED - 1e-8 <= speed_at(nodes, index / 100) <= MAX_SPEED + 1e-8


@pytest.mark.parametrize('key', RETIME_PRESETS)
def test_loading_legacy_preset_does_not_change_saved_timing(key):
    settings = RenderSettings(retime_enabled=True, retime_preset=key)
    changed = []
    sequence = SimpleNamespace(frame_count=120)
    editor = SimpleNamespace(_context=None, selected=0, set_sensitive=lambda _: None,
        sequence_controls=SimpleNamespace(set_sensitive=lambda _: None), graph_panel=SimpleNamespace(set_sensitive=lambda _: None),
        _sync=lambda: None,
        graph=SimpleNamespace(queue_draw=lambda: None), summary=SimpleNamespace(set_label=lambda _: None),
        owner=SimpleNamespace(_set_timing_settings=changed.append))
    RetimeEditor.set_context(editor, sequence, settings)
    assert editor.settings is settings and not settings.retime_nodes
    assert editor.nodes == preset_nodes(key) and changed == []
    assert TimingMap(settings, 120).moving_frames == 120


def test_editing_preset_becomes_custom_and_preserves_playhead_source_position():
    from timelapse_maker.retime import replace_node
    key = 'ease_in_out'
    settings = RenderSettings(retime_enabled=True, retime_preset=key, retime_nodes=preset_nodes(key), trim_start=3)
    edited = replace_node(settings.retime_nodes, 3, speed=2)
    changed = []
    editor = SimpleNamespace(sequence=object(), settings=settings, _seek=lambda: None,
                             owner=SimpleNamespace(_set_timing_settings=changed.append))
    RetimeEditor._apply(editor, edited)
    applied, = changed
    assert applied.retime_nodes == edited
    assert not any(RetimeEditor._preset_active(SimpleNamespace(settings=applied), preset) for preset in RETIME_PRESETS)
    draws = []
    graph = SimpleNamespace(queue_draw=lambda: draws.append(True))
    state = SimpleNamespace(graph=graph, playhead=None)
    clock = TimingMap(applied, 120)
    source_index = clock.source_index(clock.moving_frames // 2)
    RetimeEditor.update_playhead(state, source_index)
    assert state.playhead == source_index and draws == [True]
