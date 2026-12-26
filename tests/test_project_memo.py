"""A duplicate can have saved settings that coincide with the current defaults."""
from dataclasses import replace

from timelapse_maker.operations import ProjectSession, apply_edit, project_from_editor
from timelapse_maker.project import Project, SequenceRef


def _editor(project, settings, output=''):
    return project_from_editor(project, settings, project.known_refs(), project.selected_sequences,
                               project.active_sequence, project.input_folder, output, False, frame_count=12)


def test_unchanged_editor_groups_keep_independent_overrides_when_defaults_catch_up(tmp_path):
    original = SequenceRef(str(tmp_path), 'A', '.png', 1, 3)
    project = Project(selected_sequences=(original,), active_sequence=original).duplicate_edit(original)
    duplicate = project.active_sequence
    assert _editor(project, project.settings_for(duplicate)) == project
    assert not any(project.override_maps())

    fields = dict(input_fps=12., crop_enabled=True, crop_width=640, crop_height=480,
                  pan_zoom_motion='linear', straighten_auto_fill=False, transform_rotation=5.,
                  warp_columns=6, lens_manual_enabled=True)
    independent = replace(project.settings, **fields)
    edited = _editor(project, independent)
    assert all(duplicate in values for values in edited.override_maps())
    assert edited.settings_for(original) == project.settings
    assert edited.settings_for(duplicate) == independent

    session = ProjectSession(edited)
    matching = apply_edit(session, {'settings': fields})
    assert matching.settings_for(original) == matching.settings_for(duplicate)
    # Changing only the delivery folder must not reconnect the duplicate to the defaults.
    saved = _editor(matching, matching.settings_for(duplicate), 'export')
    assert saved == replace(matching, output_folder='export')
    session.commit(saved)
    reverted = apply_edit(session, {'settings': {key: getattr(project.settings, key) for key in fields}})
    assert reverted.settings_for(original) == project.settings
    assert reverted.settings_for(duplicate) == independent
    assert session.undo() == saved and session.redo() == reverted

    # Explicitly resetting one group restores inheritance for that group alone.
    reset = _editor(reverted, replace(independent, input_fps=24.), 'export')
    assert not reset.timings and reset.crops == edited.crops
    session.commit(reset)
    changed = apply_edit(session, {'settings': {'input_fps': 30.}})
    assert changed.settings_for(duplicate) == replace(independent, input_fps=30.)
    assert _editor(changed, changed.settings, 'export') == replace(project, settings=changed.settings,
                                                                 output_folder='export')
