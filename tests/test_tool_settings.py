"""Path-free tool settings, reviewed atomic transfers and temporary comparisons."""
from concurrent.futures import CancelledError
from dataclasses import asdict, replace
import json

import pytest

from timelapse_maker import tool_settings as tools
from timelapse_maker.engine import RenderSettings
from timelapse_maker.operations import ConflictError, ProjectSession, apply_edit
from timelapse_maker.presets import EXPORT_FIELDS
from timelapse_maker.project import Crop, Project, SequenceRef, Timing
from timelapse_maker.timeline import EDIT_KINDS
from test_timeline import sequence


@pytest.fixture
def clips(monkeypatch):
    sequences = tuple(sequence(prefix, count) for prefix, count in (('A', 8), ('B', 8), ('C', 5)))
    a, b, c = refs = tuple(map(SequenceRef.of, sequences))
    project = Project(settings=RenderSettings(output_basename='Sunrise', crf=20), active_sequence=a,
                      selected_sequences=refs, markers=((b, (1, 3)),), crops=((a, Crop(True, 40, 20, 320, 240)),),
                      timings=((a, Timing(trim_start=1, retime_enabled=True, retime_speed=2,
                                          deflicker_enabled=True, deflicker_strength=.45, denoise_enabled=True)),
                               (b, Timing(input_fps=12, hold_seconds=1))))
    metadata = {s.frames[0]: {'width': 640, 'height': 480} for s in sequences}
    monkeypatch.setattr(tools, 'inspect_file', lambda path, **_: metadata[path])
    return project, refs, sequences, metadata


def test_tool_boundaries_exclude_delivery_fields_and_cover_every_correction():
    fields = [name for tool in EDIT_KINDS for name in tools.TOOL_FIELDS[tool]]
    # Clip-specific repairs and temporal effects are intentionally outside tool transfers.
    excluded = {*EXPORT_FIELDS, 'input_fps', 'output_basename', 'gap_repairs', 'temporal_effects'}
    assert len(set(fields)) == len(fields)
    assert set(fields) == set(asdict(RenderSettings())) - excluded
    assert {'hold_seconds', 'hold_saved_seconds'} <= set(tools.TOOL_FIELDS['trim'])
    assert 'spots' in tools.TOOL_FIELDS['spots']
    assert tools.modified_values(RenderSettings(denoise_strength=.25), 'denoise') == ('denoise_strength',)


def test_selected_corrections_share_one_undo_without_touching_other_values(clips):
    project, (a, b, c), sequences, _ = clips
    session = ProjectSession(project)
    session.sequences = sequences
    patch = {'tool_transfer': {'source': session.clip_id(a), 'targets': [asdict(b), 3],
                               'tools': ['crop', 'deflicker', 'retime']}}
    candidate = apply_edit(session, patch, expected_revision=0)
    for ref in (b, c):
        merged = candidate.settings_for(ref)
        assert merged.crop_width == 320 and merged.retime_speed == 2 and merged.deflicker_strength == .45
        assert merged.retime_enabled and merged.deflicker_enabled and not merged.denoise_enabled
        assert merged.trim_start == 0 and merged.hold_seconds == project.settings_for(ref).hold_seconds
        assert merged.input_fps == project.settings_for(ref).input_fps
    assert session.revision == 1 and candidate.markers == project.markers
    assert candidate.settings == project.settings and candidate.selected_sequences == project.selected_sequences
    with pytest.raises(ConflictError):
        apply_edit(session, patch, expected_revision=0)
    assert session.undo() == project and session.redo() == candidate


@pytest.mark.parametrize('bad', [
    {'targets': [1]}, {'targets': [2, 2]}, {'targets': [2, 9]}, {'tools': ['crop', 'crop']},
    {'tools': ['timing']}, {'tools': ['output_fps']}, {'tools': []}, {'tools': 'crop'}
])
def test_invalid_transfer_never_alters_a_clip(clips, bad):
    project, _, sequences, _ = clips
    session = ProjectSession(project)
    session.sequences = sequences
    with pytest.raises(ValueError):
        apply_edit(session, {'tool_transfer': {'source': 1, 'targets': [2], 'tools': ['crop'], **bad}})
    assert session.current is project and not session.can_undo


def test_review_lists_all_blockers_and_allows_omitting_geometry(clips):
    project, (a, b, c), sequences, metadata = clips
    metadata[sequences[-1].frames[0]] = {'width': 800, 'height': 600}
    snapshot = tools.ToolSnapshot(project.settings_for(a), (640, 480), 8)
    review = tools.review_transfer(project, snapshot, (b, c), ('crop', 'trim'), sequences)
    assert review.rows[0].changed == ('crop', 'trim') and 'dimensions' in review.rows[1].error
    assert review.candidate is None
    with pytest.raises(ValueError, match='dimensions'):
        review.require()
    review = tools.review_transfer(project, snapshot, (b, c), ('trim',), sequences)
    assert review.rows[1].warning and review.require().settings_for(c).trim_start == 1
    assert not review.require().settings_for(c).crop_enabled
    review = tools.review_transfer(project, snapshot, (b, c), ('trim',), sequences[:1])
    assert review.candidate is None and all('unavailable' in row.error for row in review.rows)
    with pytest.raises(CancelledError):
        tools.review_transfer(project, snapshot, (b, c), ('trim',), sequences, cancelled=lambda: True)


def test_piece_overrides_require_matching_cuts_even_after_preset_round_trip(clips):
    project, (a, b, _), sequences, _ = clips
    pieces = ((1, .02, .04, 1., 1., 5., False, False, False),)
    settings = replace(project.settings_for(a), trim_splits=(3,), transform_enabled=True, transform_pieces=pieces)
    snapshot = tools.ToolSnapshot(settings, (640, 480), 8, ('transform',))
    reloaded = tools.ToolSnapshot.from_dict(json.loads(json.dumps(snapshot.to_dict())))
    assert reloaded.settings.trim_splits == (3,) and reloaded.tools == ('transform',)
    mismatch = tools.review_transfer(project, reloaded, (b,), ('transform',), sequences)
    assert mismatch.candidate is None and 'matching cuts' in mismatch.rows[0].error
    both = replace(snapshot, tools=('trim', 'transform'))
    updated = tools.review_transfer(project, both, (b,), both.tools, sequences).require()
    assert updated.settings_for(b).transform_pieces == pieces and updated.settings_for(b).trim_splits == (3,)
    trim = tools.ToolSnapshot(RenderSettings(), (640, 480), 8, ('trim',))
    assert tools.review_transfer(updated, trim, (b,), trim.tools, sequences).candidate is None


def test_paste_remaps_inactive_output_pieces_and_reports_locked_proxy_targets(clips):
    from timelapse_maker.project import Transform
    from timelapse_maker.variants import edit_variant, select
    project, (a, b, _), sequences, _ = clips
    snapshot = tools.ToolSnapshot(project.settings_for(a), (640, 480), 8)
    linked = edit_variant(project, {'action': 'proxy', 'name': 'Offline copy'})
    blocked = tools.review_transfer(linked, snapshot, (b,), ('crop',), sequences)
    assert blocked.candidate is None and 'detach' in blocked.rows[0].error
    assert tools.review_transfer(linked, snapshot, (b,), ('deflicker',), sequences).candidate

    variant = edit_variant(project, {'action': 'duplicate', 'name': 'Square'})
    piece = (0, .1, 0., 1., 1., 0., False, False, False)
    variant = replace(variant, transforms=((b, Transform(transform_enabled=True, transform_pieces=(piece,))),))
    master = select(variant, 'master')
    split = replace(snapshot, settings=replace(snapshot.settings, trim_start=0, trim_splits=(3,)))
    review = tools.review_transfer(master, split, (b,), ('trim',), sequences)
    assert 'other outputs' in review.rows[0].warning
    assert not review.require().settings_for(b).transform_pieces
    restored = select(review.require(), variant.active_variant)
    assert restored.settings_for(b).transform_pieces == (piece, (1, *piece[1:]))
    assert select(master, variant.active_variant) == variant


@pytest.mark.parametrize('tool', ['ramp', 'stabilize', 'color_drift'])
def test_correction_nodes_beyond_target_are_reported_before_applying(clips, tool):
    project, (_, b, c), sequences, _ = clips
    node = (7, 0, .5) if tool == 'stabilize' else (7, .5)
    snapshot = tools.ToolSnapshot(RenderSettings(**{tool + '_nodes': (node,)}), (640, 480), 8)
    review = tools.review_transfer(project, snapshot, (b, c), (tool,), sequences)
    assert review.rows[0].changed == (tool,)
    assert review.candidate is None and 'beyond' in review.rows[1].error


@pytest.mark.parametrize('fields,error', [({'color_drift_tint_nodes': ((7, .5),)}, 'tint node'),
                                           ({'color_drift_reference': 7}, 'colour reference')])
def test_missing_colour_references_and_tint_nodes_block_batch_paste(clips, fields, error):
    project, (_, b, c), sequences, _ = clips
    snapshot = tools.ToolSnapshot(RenderSettings(**fields), (640, 480), 8)
    review = tools.review_transfer(project, snapshot, (b, c), ('color_drift',), sequences)
    assert review.rows[0].changed == ('color_drift',)
    assert review.candidate is None and error in review.rows[1].error


def test_comparison_keeps_colour_measurements_and_removes_only_incompatible_motion():
    settings = RenderSettings(crop_enabled=True, crop_width=200, crop_height=200,
                              pan_zoom_enabled=True, pan_zoom_start=(0, 0, 200, 200),
                              pan_zoom_end=(50, 50, 100, 100), color_drift_enabled=True,
                              deflicker_enabled=True, deflicker_reject_motion=True, deflicker_region=(0, 0, 20, 20))
    for mode, tool in (('solo', 'color_drift'), ('before', 'deflicker')):
        result = tools.comparison_settings(settings, mode, tool)
        assert result.color_drift_enabled and not result.deflicker_enabled
        assert result.deflicker_region == settings.deflicker_region and result.deflicker_reject_motion
    assert not tools.comparison_settings(settings, 'before', 'crop', source_size=(640, 480)).pan_zoom_enabled
    assert tools.comparison_settings(settings, 'before', 'crop', source_size=(640, 640)).pan_zoom_enabled


def test_selective_paste_warns_about_shared_exposure_and_colour_references(clips):
    project, (a, b, _), sequences, _ = clips
    settings = replace(project.settings_for(a), color_drift_enabled=True, deflicker_region=(20, 20, 40, 40))
    snapshot = tools.ToolSnapshot(settings, (640, 480), 8)
    review = tools.review_transfer(project, snapshot, (b,), ('color_drift',), sequences)
    assert 'this clip’s Deflicker' in review.rows[0].warning
    colour = review.require()
    assert colour.settings_for(b).deflicker_region is None
    review = tools.review_transfer(colour, snapshot, (b,), ('deflicker',), sequences)
    assert 'used by Colour drift' in review.rows[0].warning
    assert review.require().settings_for(b).deflicker_region == settings.deflicker_region
    both = tools.review_transfer(project, snapshot, (b,), ('deflicker', 'color_drift'), sequences)
    assert not both.rows[0].warning


def test_preset_is_bounded_path_free_and_protects_changed_files(tmp_path, clips):
    project, (a, *_), *_ = clips
    snapshot = tools.ToolSnapshot(project.settings_for(a), (640, 480), 8, ('deflicker',))
    assert tools.list_tool_presets(tmp_path) == []
    path = tools.save_tool_preset('Dawn', snapshot, tmp_path)
    assert tools.list_tool_presets(tmp_path) == ['Dawn']
    contents = path.read_text()
    assert 'Sunrise' not in contents and a.directory not in contents and 'crf' not in contents
    stored = tools.load_tool_preset('Dawn', tmp_path)
    assert stored.to_dict() == snapshot.to_dict() and not stored.settings.crop_enabled
    with pytest.raises(FileExistsError):
        tools.save_tool_preset('Dawn', snapshot, tmp_path)
    with pytest.raises(ValueError):
        tools.save_tool_preset('../escape', snapshot, tmp_path)
    changed = replace(snapshot, settings=RenderSettings())
    tools.save_tool_preset('Dawn', changed, tmp_path, overwrite=True)
    with pytest.raises(ValueError, match='changed'):
        tools.remove_tool_preset('Dawn', stored, tmp_path)
    tools.remove_tool_preset('Dawn', changed, tmp_path)
    assert not path.exists()
    data = snapshot.to_dict()
    data['values']['output_basename'] = 'escape'
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='Unexpected'):
        tools.load_tool_preset('Dawn', tmp_path)
    path.write_bytes(b' ' * 65537)
    with pytest.raises(ValueError, match='64 KiB'):
        tools.load_tool_preset('Dawn', tmp_path)
    (tmp_path / 'Linked.json').symlink_to(path)
    with pytest.raises(ValueError, match='Linked'):
        tools.load_tool_preset('Linked', tmp_path)


def test_comparison_modes_retain_dependencies_and_never_mutate_export(clips):
    project, (a, b, _), *_ = clips
    actual = replace(project.settings_for(a), transform_enabled=True, transform_rotation=8.)
    before = tools.comparison_settings(actual, 'before', 'deflicker')
    assert not before.deflicker_enabled and before.transform_enabled and before.denoise_enabled
    solo = tools.comparison_settings(actual, 'solo', 'transform')
    assert solo.transform_rotation == 8. and solo.crop_enabled and not solo.deflicker_enabled
    bypass = tools.comparison_settings(actual, 'bypass')
    assert not bypass.crop_enabled and not bypass.transform_enabled and not bypass.denoise_enabled
    for temporary in (before, solo, bypass):
        assert temporary.retime_speed == 2 and temporary.trim_start == 1 and temporary.output_basename == 'Sunrise'
    other = replace(project.settings_for(b), output_basename='Other', crf=12)
    saved = tools.ToolSnapshot(other, (640, 480), 8)
    display = tools.comparison_settings(actual, 'A', saved=saved)
    assert display.hold_seconds == 1 and display.crf == 20 and display.input_fps == actual.input_fps
    assert actual.deflicker_enabled and actual.denoise_enabled and actual.transform_enabled
    with pytest.raises(ValueError, match='Store'):
        tools.comparison_settings(actual, 'B')


def test_comparison_respects_generated_photos_but_does_not_transfer_repairs_to_other_shoots():
    current = RenderSettings(input_fps=20, temporal_effects=(('trails', 4, .5),), gap_repairs=((2, 'blend', 1, 3),))
    other = RenderSettings(input_fps=25, temporal_effects=(('average', 3, 1.),), gap_repairs=((3, 'previous', 2, 2),))
    saved = tools.ToolSnapshot(other, (640, 480), 8)
    preview = tools.comparison_settings(current, 'B', saved=saved)
    assert preview.temporal_effects == other.temporal_effects and preview.gap_repairs == other.gap_repairs
    assert preview.input_fps == current.input_fps
    assert not {'temporal_effects', 'gap_repairs'} & set(saved.to_dict()['values'])
    for mode in ('solo', 'bypass'):
        values = tools.comparison_settings(current, mode, 'crop')
        assert not values.temporal_effects and not values.gap_repairs
    assert current.gap_repairs and current.temporal_effects


def test_individual_reset_keeps_enabled_state_and_other_parameters(clips):
    project, (a, b, _), sequences, _ = clips
    updated = tools.reset_parameter(project, sequences[0], (640, 480), 'deflicker', 'deflicker_strength')
    assert updated.settings_for(a) == replace(project.settings_for(a), deflicker_strength=.7)
    assert updated.settings_for(b) == project.settings_for(b)
    updated = tools.reset_parameter(project, sequences[0], (640, 480), 'crop', 'crop_width')
    assert updated.settings_for(a).crop_width == 600
    with pytest.raises(ValueError):
        tools.reset_parameter(project, sequences[0], (640, 480), 'deflicker', 'output_fps')


def test_reset_in_point_keeps_a_transform_on_the_unaffected_piece(clips):
    from timelapse_maker.project import Transform
    project, (a, *_), sequences, _ = clips
    piece = (1, .1, 0., 1., 1., 0., False, False, False)
    split = replace(project, timings=((a, Timing(trim_start=1, trim_splits=(3,))),),
                    transforms=((a, Transform(transform_enabled=True, transform_pieces=(piece,))),))
    restored = tools.reset_parameter(split, sequences[0], (640, 480), 'trim', 'trim_start')
    assert restored.settings_for(a).trim_start == 0 and restored.settings_for(a).transform_pieces == (piece,)
    merged = tools.reset_parameter(restored, sequences[0], (640, 480), 'trim', 'trim_splits')
    assert not merged.settings_for(a).trim_splits and not merged.settings_for(a).transform_pieces
