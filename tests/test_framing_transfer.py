from dataclasses import replace

import pytest

from timelapse_maker import framing_transfer
from timelapse_maker.framing_transfer import transfer_framing
from timelapse_maker.project import Crop, Lens, PanZoom, Project, ProjectHistory, SequenceRef, Timing, Transform
from test_timeline import sequence
from test_lens_model import META, profile


@pytest.fixture
def workspace(monkeypatch):
    sequences = [sequence(name, 3) for name in ('A', 'B', 'C')]
    a, b, c = refs = tuple(map(SequenceRef.of, sequences))
    crop = Crop(True, 40, 20, 320, 240)
    project = Project(selected_sequences=refs, active_sequence=a, crops=((a, crop),),
                      timings=((b, Timing(input_fps=12)),))
    metadata = {frame: {'width': 640, 'height': 480, **META} for seq in sequences for frame in seq.frames}
    monkeypatch.setattr(framing_transfer, 'inspect_file', lambda path: metadata[path])
    return project, refs, sequences, metadata


def test_selected_tools_paste_to_many_and_undo_as_one_edit(workspace):
    project, (a, b, c), sequences, _ = workspace
    updated = transfer_framing(project, a, (b, c), ('crop',), sequences)
    assert dict(updated.crops) == {ref: dict(project.crops)[a] for ref in (a, b, c)}
    assert updated.timings == project.timings and updated.active_sequence == a
    assert updated.selected_sequences == project.selected_sequences
    history = ProjectHistory(project)
    history.commit(updated)
    assert history.undo() == project
    assert history.redo() == updated
    assert dict(project.crops).keys() == {a}


def test_pasting_defaults_clears_target_override(workspace):
    project, (a, b, _), sequences, _ = workspace
    assert transfer_framing(project, b, (a,), ('crop',), sequences).crops == ()


@pytest.mark.parametrize("source_has_pieces", [False, True])
def test_clip_transform_paste_preserves_each_targets_own_piece_values(workspace, source_has_pieces):
    project, (a, b, c), sequences, _ = workspace
    def pieces(index, degrees):
        return ((index, 0., 0., 1., 1., degrees, False, False, False),)
    copied = Transform(transform_enabled=True, transform_rotation=6.,
                       transform_pieces=pieces(0, 40.) if source_has_pieces else ())
    defaults = replace(project.settings, transform_pieces=pieces(0, 10.))
    project = replace(project, settings=defaults, timings=((b, Timing(trim_splits=(1,))),),
                      transforms=((a, copied), (b, Transform(transform_pieces=pieces(1, 20.)))))
    updated = transfer_framing(project, a, (b, c), ('transform',), sequences)
    assert updated.timings == project.timings and updated.settings_for(a) == project.settings_for(a)
    for ref, own in ((b, pieces(1, 20.)), (c, pieces(0, 10.))):
        assert Transform.of(updated.settings_for(ref)) == replace(copied, transform_pieces=own)


def test_clipboard_snapshot_survives_later_source_edits(workspace):
    project, (a, b, _), sequences, _ = workspace
    copied = project.settings_for(a)
    changed = replace(project, crops=())
    result = transfer_framing(changed, a, (b,), ('crop',), sequences, source_settings=copied)
    assert dict(result.crops)[b] == Crop.of(copied)
    assert a not in dict(result.crops)


def test_dimension_mismatch_fails_whole_paste(workspace):
    project, (a, b, c), sequences, metadata = workspace
    metadata[sequences[2].frames[0]] = {'width': 800, 'height': 600}
    with pytest.raises(ValueError, match='matching source dimensions'):
        transfer_framing(project, a, (b, c), ('crop',), sequences)
    assert len(project.crops) == 1


def test_target_cross_tool_conflict_fails_without_partial_edit(workspace):
    project, (a, b, c), sequences, _ = workspace
    motion = PanZoom(True, (0, 0, 640, 480), (0, 0, 640, 480))
    project = replace(project, pan_zooms=((c, motion),))
    with pytest.raises(ValueError, match='beyond'):
        transfer_framing(project, a, (b, c), ('crop',), sequences)
    assert len(project.crops) == 1


def test_calibrated_lens_requires_all_target_metadata_to_match(workspace, monkeypatch):
    project, (a, b, _), sequences, metadata = workspace
    project = replace(project, lenses=((a, Lens(lens_profile=profile())),))
    monkeypatch.setattr('timelapse_maker.metadata.inspect_file', lambda path, **kwargs: metadata[path])
    monkeypatch.setattr('pathlib.Path.is_file', lambda path: True)
    result = transfer_framing(project, a, (b,), ('lens',), sequences)
    assert dict(result.lenses)[b] == dict(project.lenses)[a]
    metadata[sequences[1].frames[-1]] = {**metadata[sequences[1].frames[-1]], 'focal_length_mm': 35}
    with pytest.raises(ValueError, match='incompatible'):
        transfer_framing(project, a, (b,), ('lens',), sequences)
    assert len(project.lenses) == 1


@pytest.mark.parametrize('bad', ['empty_tools', 'unknown_tool', 'source_target', 'unchecked', 'offline'])
def test_invalid_paste_request_is_rejected(workspace, bad):
    project, (a, b, c), sequences, _ = workspace
    targets, tools = (b,), ('crop',)
    if bad == 'empty_tools': tools = ()
    if bad == 'unknown_tool': tools = ('timing',)
    if bad == 'source_target': targets = (a,)
    if bad == 'unchecked': project = replace(project, selected_sequences=(a, c))
    if bad == 'offline': sequences = sequences[:1]
    with pytest.raises(ValueError):
        transfer_framing(project, a, targets, tools, sequences)
