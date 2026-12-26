"""Pure Pan & Zoom time/geometry, persistence and shared edit acceptance."""
from dataclasses import asdict, replace
import json
from pathlib import Path

import pytest

from timelapse_maker.engine import RenderSettings, Sequence, TimingMap, ffmpeg_command, find_sequences, render_settings_from_dict
from timelapse_maker.operations import ConflictError, ProjectSession, apply_edit, import_folder, project_from_editor
from timelapse_maker.pan_zoom import pan_zoom_canvas, pan_zoom_domain, pan_zoom_rect, validate_pan_zoom
from timelapse_maker.project import Crop, PanZoom, Project, SequenceRef, Timing, load_project, save_project
from timelapse_maker.relink import apply_relink, capture_sources, review_relink
from timelapse_maker.rendering import validate_project_sources
from timelapse_maker.project import PROJECT_VERSION


MOVE = PanZoom(True, (0, 0, 640, 480), (160, 120, 320, 240))


def _session():
    ref = SequenceRef('/offline/photos', 'IMG_', '.png', 1, 4)
    project = Project(selected_sequences=(ref,), active_sequence=ref,
                      crops=((ref, Crop(True, 0, 0, 640, 480, (4, 3))),),
                      timings=((ref, Timing(trim_start=2, trim_end=9, hold_seconds=1)),))
    return ProjectSession(project), ref


@pytest.mark.parametrize('fields', [
    {'pan_zoom_enabled': 1}, {'pan_zoom_enabled': 'yes'}, {'pan_zoom_motion': 'smooth'},
    {'pan_zoom_motion': []}, {'pan_zoom_start': '0,0,640,480'},
    {'pan_zoom_start': [0, 0, 640]}, {'pan_zoom_start': [False, 0, 640, 480]},
    {'pan_zoom_start': [0, 0, 640., 480]}, {'pan_zoom_start': [-1, 0, 640, 480]},
    {'pan_zoom_start': [0, 0, 1, 1]}, {'pan_zoom_start': [32700, 0, 640, 480]},
    {'pan_zoom_start': None}, {'pan_zoom_end': None}, {'pan_zoom_end': [0, 0, 100, 100]},
])
def test_strict_model_and_json_validation(fields):
    for factory in (lambda: PanZoom(**{**asdict(MOVE), **fields}),
                    lambda: render_settings_from_dict({**asdict(MOVE), **fields})):
        with pytest.raises(ValueError, match='Pan & Zoom'):
            factory()


def test_lists_normalize_bypass_retains_and_near_pixel_aspects():
    model = PanZoom(False, [1, 2, 101, 57], [3, 4, 1600, 900], 'linear')
    assert model.pan_zoom_start == (1, 2, 101, 57)
    assert PanZoom().pan_zoom_motion == 'ease_in_out'
    settings = replace(model.apply(RenderSettings()), pan_zoom_enabled=True)
    validate_pan_zoom(settings, (1920, 1080))
    assert pan_zoom_rect(replace(settings, pan_zoom_enabled=False), 0, 10) is None
    assert PanZoom(False, (0, 0, 640, 480), None).pan_zoom_end is None


@pytest.mark.parametrize('motion,quarter', [('linear', (40, 30, 560, 420)),
                                           ('ease_in_out', (25, 19, 590, 442))])
def test_motion_output_clock_endpoints_and_hold(motion, quarter):
    settings = replace(MOVE.apply(RenderSettings()), pan_zoom_motion=motion)
    assert pan_zoom_rect(settings, 0, 5) == MOVE.pan_zoom_start
    assert pan_zoom_rect(settings, 1, 5) == quarter
    assert pan_zoom_rect(settings, 2, 5) == (80, 60, 480, 360)
    assert pan_zoom_rect(settings, 4, 5) == MOVE.pan_zoom_end
    assert pan_zoom_rect(settings, 20, 5) == MOVE.pan_zoom_end
    assert pan_zoom_rect(settings, 0, 1) == MOVE.pan_zoom_end


def test_edge_interpolation_does_not_escape_fixed_right_bottom():
    settings = PanZoom(True, (0, 0, 6, 6), (1, 1, 5, 5), 'linear').apply(RenderSettings())
    assert pan_zoom_rect(settings, 1, 3) == (1, 1, 5, 5)
    for frame in range(101):
        x, y, width, height = pan_zoom_rect(settings, frame, 101)
        assert x + width == 6 and y + height == 6


@pytest.mark.parametrize('frame,count', [(True, 3), (-1, 3), (1., 3), (0, 0), (0, True)])
def test_invalid_motion_clock(frame, count):
    with pytest.raises(ValueError):
        pan_zoom_rect(MOVE.apply(RenderSettings()), frame, count)


def test_trim_retime_and_hold_use_existing_timing_map():
    settings = replace(MOVE.apply(RenderSettings()), input_fps=24., output_fps=30., trim_start=2,
                       trim_end=9, retime_enabled=True, retime_speed=2., hold_seconds=1.)
    timing = TimingMap(settings, 12)
    assert timing.moving_frames == 5 and timing.output_frames == 35
    assert timing.source_index(0) >= 2 and timing.source_index(34) <= 9
    assert pan_zoom_rect(settings, 1, timing.moving_frames) == (25, 19, 590, 442)
    assert all(pan_zoom_rect(settings, frame, timing.moving_frames) == MOVE.pan_zoom_end for frame in range(4, 35))


def test_domain_composition_stable_canvas_and_offline_validation():
    settings = MOVE.apply(RenderSettings(crop_enabled=True, crop_width=640, crop_height=480))
    assert pan_zoom_domain(settings, (1920, 1080)) == (0, 0, 640, 480)
    validate_pan_zoom(settings)
    validate_pan_zoom(settings, (1920, 1080))
    swapped = replace(settings, pan_zoom_start=settings.pan_zoom_end, pan_zoom_end=settings.pan_zoom_start)
    assert pan_zoom_canvas(settings, (1920, 1080)) == pan_zoom_canvas(swapped, (1920, 1080)) == (640, 480)
    without_crop = replace(settings, crop_enabled=False)
    validate_pan_zoom(without_crop)  # Offline: source aspect cannot be known.
    with pytest.raises(ValueError, match='aspect'):
        validate_pan_zoom(without_crop, (1920, 1080))
    with pytest.raises(ValueError, match='beyond'):
        validate_pan_zoom(replace(settings, crop_x=1), (1920, 1080))
    with pytest.raises(ValueError, match='beyond'):
        validate_pan_zoom(settings, (320, 240))
    validate_pan_zoom(replace(settings, pan_zoom_enabled=False, crop_x=1000), (640, 480))


def test_atomic_multi_model_edits_swap_bypass_history_and_editor_parity():
    session, ref = _session()
    before = session.current
    apply_edit(session, {'clip': 1, 'pan_zoom': asdict(MOVE), 'timing': {'retime_speed': 2.}})
    edited = session.current
    assert session.revision == 1 and edited.settings_for(ref).pan_zoom_start == MOVE.pan_zoom_start
    assert session.current.clips == before.clips and session.current.crops == before.crops
    apply_edit(session, {'clip': 1, 'pan_zoom': {'swap': True}}, expected_revision=1)
    assert session.current.settings_for(ref).pan_zoom_start == MOVE.pan_zoom_end
    assert session.current.timings == edited.timings and session.current.crops == edited.crops
    session.undo()
    assert session.current == edited
    session.redo()
    session.swap_pan_zoom(ref, expected_revision=session.revision)
    assert session.current == edited
    with pytest.raises(ConflictError):
        session.swap_pan_zoom(ref, expected_revision=0)
    session.set_pan_zoom(ref, replace(MOVE, pan_zoom_enabled=False))
    assert session.current.settings_for(ref).pan_zoom_start == MOVE.pan_zoom_start
    ui = project_from_editor(before, edited.settings_for(ref), (ref,), (ref,), ref, '', '', False)
    assert ui == edited
    for bad in ({'swap': False}, {'swap': 1}, {'swap': True, 'pan_zoom_enabled': False}, {'unknown': 1}):
        initial, revision = session.current, session.revision
        with pytest.raises(ValueError):
            apply_edit(session, {'output_folder': '/uncommitted', 'clip': 1, 'pan_zoom': bad})
        assert session.current == initial and session.revision == revision


def test_crop_edit_retains_motion_but_preflight_rejects_until_refit():
    session, ref = _session()
    session.set_pan_zoom(ref, MOVE)
    apply_edit(session, {'clip': 1, 'crop': {'crop_ratio': [1, 1]}})
    assert PanZoom.of(session.current.settings_for(ref)) == MOVE
    sequence = Sequence(Path(ref.directory), ref.prefix, ref.suffix, ref.first_number, ref.digits, (Path('/unread.png'),) * 12)
    with pytest.raises(ValueError, match='beyond|aspect'):
        validate_project_sources(session.current, [sequence], lambda _: (640, 480))
    apply_edit(session, {'clip': 1, 'crop': {'crop_width': 480, 'crop_height': 480, 'crop_x': 0},
                         'pan_zoom': {'pan_zoom_start': [0, 0, 480, 480], 'pan_zoom_end': [120, 120, 240, 240]}})
    validate_project_sources(session.current, [sequence], lambda _: (640, 480))


def test_source_aspect_preflight_and_fallback_reject_active_motion(tmp_path):
    ref = SequenceRef(str(tmp_path), 'A', '.png', 0, 3)
    sequence = Sequence(tmp_path, 'A', '.png', 0, 3, (tmp_path / 'A000.png',))
    project = Project(selected_sequences=(ref,), pan_zooms=((ref, MOVE),))
    with pytest.raises(ValueError, match='aspect'):
        validate_project_sources(project, [sequence], lambda _: (1920, 1080))
    with pytest.raises(ValueError, match='native'):
        ffmpeg_command(sequence, tmp_path, project.settings_for(ref))


@pytest.mark.parametrize('version', range(1, 11))
def test_schema_migration_and_roundtrip_identity(tmp_path, version):
    session, ref = _session()
    session.set_pan_zoom(ref, MOVE)
    path = tmp_path / 'project.json'
    save_project(session.current, path)
    data = json.loads(path.read_text())
    assert data['version'] == PROJECT_VERSION
    assert load_project(path) == session.current
    data['version'] = version
    data['settings'].update(asdict(MOVE))
    if version == 8:
        for clip in data['clips']:
            clip.pop('source')
    path.write_text(json.dumps(data))
    old = load_project(path)
    assert old.pan_zooms == () and PanZoom.of(old.settings) == PanZoom()
    assert old.settings_for(ref).pan_zoom_enabled is False
    if version >= 8:
        assert old.clips[0].id == session.current.clips[0].id
    migrated = ProjectSession(old)
    migrated.set_pan_zoom(ref, MOVE)
    save_project(migrated.current, path)
    assert load_project(path) == migrated.current


def test_verified_and_legacy_relink_keep_motion_and_reset_retains_identity(tmp_path):
    old = tmp_path / 'old'; old.mkdir()
    for index in range(3):
        (old / f'A{index:03}.png').write_bytes(bytes([index]) * 10)
    sequence, = find_sequences(old)
    ref = SequenceRef.of(sequence)
    project = capture_sources(Project(str(old), selected_sequences=(ref,), pan_zooms=((ref, MOVE),)), [sequence])
    new = tmp_path / 'new'; old.rename(new)
    review = review_relink(project, str(old), str(new))
    restored = apply_relink(project, review, {project.clips[0].id: str(new)})
    replaced_ref = replace(ref, directory=str(new))
    assert restored.pan_zooms == ((replaced_ref, MOVE),)
    assert restored.clips[0].id == project.clips[0].id
    session = ProjectSession(restored)
    session.set_pan_zoom(replaced_ref, PanZoom())
    session.select(())
    assert session.current.known_refs() == (replaced_ref,)
    other = tmp_path / 'other'; other.mkdir()
    (other / 'B001.png').touch()
    imported, _ = import_folder(restored, other, replace_existing=True)
    assert imported.pan_zooms == ()
