"""Shared trim edits must move each output's own piece framing exactly once."""
from dataclasses import replace
import json

import pytest

from timelapse_maker import cli, cuts
from timelapse_maker.engine import RenderSettings, Sequence
from timelapse_maker.operations import (ProjectSession, apply_edit, apply_pacing, project_from_editor,
                                        timing_settings, with_timing)
from timelapse_maker.project import (Project, SequenceRef, Timing, Transform, load_project,
                                     project_from_payload, project_payload, save_project)
from timelapse_maker.variants import edit_variant, select
from timelapse_maker.versions import restore_parameters


COUNT = 12


def _transform(*angles):
    return Transform(transform_enabled=True, transform_pieces=tuple(
        (i, 0., 0., 1., 1., angle, False, False, False) for i, angle in enumerate(angles) if angle is not None))


@pytest.fixture
def linked(tmp_path):
    directory = tmp_path / 'photos'
    directory.mkdir()
    photos = tuple(directory / f'A{i + 1:04}.png' for i in range(COUNT))
    for i, photo in enumerate(photos):
        photo.write_bytes(bytes([i]))
    sequence = Sequence(directory, 'A', '.png', 1, 4, photos)
    ref = SequenceRef.of(sequence)
    project = Project(str(directory), settings=RenderSettings(trim_splits=(3, 8)), selected_sequences=(ref,),
                      active_sequence=ref, transforms=((ref, _transform(1, 2, 3)),))
    project = edit_variant(project, dict(action='duplicate', name='Portrait'))
    project = replace(project, transforms=((ref, _transform(11, 12, 13)),))
    project = edit_variant(project, dict(action='proxy', id='master', name='Review'))
    session = ProjectSession(project)
    session.set_catalog([sequence])
    return session


def _check(project, expected, ref=None):
    project = project_from_payload(json.loads(json.dumps(project_payload(project))))
    for output in project.variants:
        target = select(project, output.id)
        settings = target.settings_for(ref or target.active_sequence)
        offset = 10 if output.name == 'Portrait' else 0
        mapped = _transform(*(None if value is None else value + offset for value in expected))
        assert Transform.of(settings) == mapped, output.name


@pytest.mark.parametrize('edit,expected', [
    ({'split': 5}, [1, 2, 2, 3]),
    ({'remove_piece': 4}, [1, 3]),
    ({'remove_piece': 0}, [2, 3]),
    ({'remove_piece': 10}, [1, 2]),
    ({'clear_cuts': True}, [1]),
    ({'roll': {'boundary': 1, 'delta': -2}}, [1, 2, 3]),
    ({'ripple': {'boundary': 1, 'side': 'in', 'delta': 2}}, [1, 2, 3]),
    ({'trim_start': 5}, [2, 3]),
    ({'trim_end': 6}, [1, 2]),
    ({'trim_splits': []}, [1]),
    ({'trim_cuts': [[4, 6]]}, [1, 2, 2, 3]),
])
def test_direct_edit_with_linked_proxy_selected(linked, edit, expected):
    before = linked.current
    result = apply_edit(linked, {'clip': 1, 'timing': edit})
    _check(result, expected)
    assert linked.undo() == before and linked.redo() == result


def test_restore_one_cut_does_not_transfer_an_adjacent_override(linked):
    apply_edit(linked, {'clip': 1, 'timing': {'remove_piece': 4}})
    restored = apply_edit(linked, {'clip': 1, 'timing': {'restore_cut': 4}})
    _check(restored, [1, None, 3])


def test_full_slip_preserves_piece_identity_when_no_source_frame_overlaps(linked):
    base = linked.current
    base = replace(base, settings=replace(base.settings, trim_splits=(), trim_cuts=((2, 4), (6, 10))))
    linked.commit(base)
    shifted = apply_edit(linked, {'clip': 1, 'timing': {'slip': {'piece': 1, 'delta': 3}}})
    assert shifted.settings_for(base.active_sequence).trim_cuts == ((2, 7), (9, 10))
    _check(shifted, [1, 2, 3])


def test_drag_preview_commit_and_nonactive_timeline_match_without_double_remap(linked):
    base = linked.current
    ref = base.active_sequence
    before = base.settings_for(ref)
    moved = cuts.normalize(replace(before, trim_start=5), COUNT)
    preview = timing_settings(base, ref, moved, COUNT)
    assert Transform.of(preview) == _transform(2, 3)
    assert timing_settings(base, ref, preview, COUNT) == preview
    from_ui = project_from_editor(base, preview, [ref], [ref], ref, base.input_folder, base.output_folder,
                                  False, frame_count=COUNT)
    _check(from_ui, [2, 3])
    timeline = with_timing(replace(base, active_sequence=None), ref, moved, COUNT)
    assert timeline.active_sequence is None and replace(timeline, active_sequence=ref) == from_ui
    assert from_ui == apply_edit(linked, {'clip': 1, 'timing': {'trim_start': 5}})


def test_pacing_and_selective_restore_with_proxy_selected(linked):
    base = linked.current
    clip = base.clips[0]
    changed = apply_pacing(base, linked.sequences, clip.id, mode='repair', method='skip', frame=5)
    _check(changed, [1, 2, 2, 3])
    _check(restore_parameters(changed, base, clip.id, ['timing']), [1, 2, 3])
    assert linked.current == base


def test_global_trim_leaves_override_and_unrelated_duplicate_unchanged(linked):
    duplicate = apply_edit(linked, {'duplicate_edit': 1})
    first, second = duplicate.known_refs()
    fixed = replace(duplicate, timings=((second, Timing(trim_splits=(3, 8), hold_seconds=.5)),))
    linked.commit(fixed)
    result = apply_edit(linked, {'settings': {'trim_splits': [3, 5, 8]}})
    _check(result, [1, 2, 2, 3], first)
    _check(result, [1, 2, 3], second)


def test_one_patch_maps_directly_from_original_to_final_trim(linked):
    duplicate = apply_edit(linked, {'duplicate_edit': 1})
    first, second = duplicate.known_refs()
    result = apply_edit(linked, {'settings': {'trim_splits': []}, 'clip': 1, 'timing': {'trim_splits': [3, 5, 8]}})
    _check(result, [1, 2, 2, 3], first)
    _check(result, [1], second)


def test_default_piece_overrides_materialize_for_one_edit_only(linked):
    master = select(linked.current, 'master')
    default = _transform(1, 2, 3).apply(master.settings)
    inherited = replace(master, transforms=(), settings=default)
    linked.commit(select(inherited, linked.current.active_variant))
    result = apply_edit(linked, {'clip': 1, 'timing': {'split': 5}})
    _check(result, [1, 2, 2, 3])
    assert Transform.of(result.settings) == _transform(1, 2, 3)


def test_direct_framing_on_linked_proxy_still_requires_detach(linked):
    before = linked.current
    with pytest.raises(ValueError, match='detach'):
        apply_edit(linked, {'clip': 1, 'timing': {'split': 5},
                            'transform': {'piece': 3, 'values': {'rotation': 99.}}})
    assert linked.current == before


def test_cli_persists_remapped_piece_overrides_in_all_outputs(linked, tmp_path, capsys):
    path = tmp_path / 'job.tlmaker'
    save_project(linked.current, path)
    patch = tmp_path / 'cut.json'
    patch.write_text(json.dumps({'clip': 1, 'timing': {'remove_piece': 1}}))
    assert cli.main(['edit', str(path), '--patch', str(patch), '--json']) == 0, capsys.readouterr().out
    _check(load_project(path), [2, 3])
