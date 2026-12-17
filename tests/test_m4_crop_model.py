"""Pure shared crop geometry, schema migration, and offline edit acceptance."""
from dataclasses import asdict, replace
import json

import pytest

from timelapse_maker.engine import RenderSettings, crop_filter, render_settings_from_dict
from timelapse_maker.framing import drag_rect, fit_ratio, normalize_ratio, resize_rect, validate_crop_ratio
from timelapse_maker.operations import ProjectSession, apply_edit, project_from_editor
from timelapse_maker.project import Crop, Project, SequenceRef, load_project, save_project
from timelapse_maker.project import PROJECT_VERSION


@pytest.mark.parametrize("bad", [True, 1, "16:9", [], [1], [1, 2, 3], [True, 1], [1., 1], [0, 1], [-1, 2], [32769, 1]])
def test_ratio_rejects_non_integer_pairs(bad):
    for factory in (normalize_ratio, lambda value: Crop(crop_ratio=value),
                    lambda value: RenderSettings(crop_ratio=value),
                    lambda value: render_settings_from_dict({"crop_ratio": value})):
        with pytest.raises(ValueError, match="ratio"):
            factory(bad)


def test_ratio_rounding_validation_and_free_compatibility():
    assert normalize_ratio([32, 18]) == (16, 9)
    assert normalize_ratio(None) is None
    locked = RenderSettings(crop_enabled=True, crop_width=101, crop_height=57, crop_ratio=[32, 18])
    assert locked.crop_ratio == (16, 9)
    assert crop_filter(locked) == "crop=101:57:0:0:exact=1"
    assert crop_filter(replace(locked, crop_enabled=False)) == ""
    assert Crop(crop_ratio=(16, 9)).crop_width is None
    for factory in (Crop, RenderSettings):
        with pytest.raises(ValueError, match="explicit"):
            factory(crop_enabled=True, crop_ratio=(16, 9))
        with pytest.raises(ValueError, match="nearest pixel"):
            factory(crop_width=101, crop_height=59, crop_ratio=(16, 9))
    assert crop_filter(RenderSettings(crop_enabled=True, crop_width=101, crop_height=59))


@pytest.mark.parametrize("ratio", [(1, 1), (16, 9), (9, 16), (4, 3)])
def test_fitted_ratio_center_and_bounds(ratio):
    rect = fit_ratio((5, 7, 32768, 32768), (32780, 32780), ratio)
    x, y, width, height = rect
    assert x >= 5 and y >= 7 and x + width <= 32773 and y + height <= 32775
    assert abs((2 * x + width) - (10 + 32768)) <= 1
    assert abs((2 * y + height) - (14 + 32768)) <= 1
    validate_crop_ratio(True, width, height, ratio)


def test_numeric_resize_anchor_rounding_offline_and_clamp():
    assert fit_ratio((10, 20, 100, 100), (200, 200), (16, 9)) == (10, 42, 100, 56)
    assert resize_rect((10, 20, 100, 56), None, "width", 101, (16, 9)) == (10, 20, 101, 57)
    assert resize_rect((10, 20, 100, 56), None, "height", 60, (16, 9)) == (10, 20, 107, 60)
    assert resize_rect((10, 20, 100, 56), (200, 100), "width", 300, (16, 9)) == (10, 20, 142, 80)
    assert resize_rect((10, 20, 100, 56), None, "height", 60) == (10, 20, 100, 60)
    with pytest.raises(ValueError, match="cannot fit"):
        fit_ratio(None, (200, 100), (32768, 1))
    with pytest.raises(ValueError, match="at least 2"):
        resize_rect((0, 0, 100, 56), None, "width", 2, (16, 9))


@pytest.mark.parametrize("mode", ["w", "e", "n", "s", "wn", "en", "ws", "es"])
@pytest.mark.parametrize("end", [(210, 130), (-1000, -1000), (1000, 1000)])
def test_locked_handles_keep_opposite_anchor_and_bounds(mode, end):
    original = (80, 50, 160, 90)
    x, y, width, height = drag_rect(mode, original, (200, 120), end, (400, 300), (16, 9))
    assert 0 <= x <= 400 - width and 0 <= y <= 300 - height
    assert min(width, height) >= 2
    validate_crop_ratio(True, width, height, (16, 9))
    if "w" in mode:
        assert x + width == 240
    elif "e" in mode:
        assert x == 80
    else:
        assert abs(2 * x + width - 320) <= 1
    if "n" in mode:
        assert y + height == 140
    elif "s" in mode:
        assert y == 50
    else:
        assert abs(2 * y + height - 190) <= 1


@pytest.mark.parametrize("start,end", [((300, 200), (80, 40)), ((0, 0), (900, 800)),
                                       ((400, 300), (401, 301)), ((150, 150), (150, 150))])
def test_locked_draw_clamps_and_move_keeps_shape(start, end):
    rect = drag_rect("draw", None, start, end, (400, 300), (9, 16))
    x, y, width, height = rect
    assert 0 <= x <= 400 - width and 0 <= y <= 300 - height
    validate_crop_ratio(True, width, height, (9, 16))
    assert drag_rect("move", rect, (x, y), (2000, 2000), (400, 300), (9, 16)) == (400 - width, 300 - height, width, height)


def _session():
    ref = SequenceRef("/offline/photos", "IMG_", ".png", 1, 4)
    crop = Crop(False, 10, 20, 100, 100)
    project = Project(selected_sequences=(ref,), crops=((ref, crop),), active_sequence=ref)
    return ProjectSession(project), ref


def test_offline_atomic_edits_lock_resize_unlock_bypass_and_history():
    session, ref = _session()
    initial = session.current
    apply_edit(session, {"clip": 1, "crop": {"crop_ratio": [32, 18]}})
    assert session.current.settings_for(ref).crop_ratio == (16, 9)
    assert Crop.of(session.current.settings_for(ref)) == Crop(False, 10, 42, 100, 56, (16, 9))
    apply_edit(session, {"clip": 1, "crop": {"crop_enabled": True, "crop_width": 101}})
    assert Crop.of(session.current.settings_for(ref)) == Crop(True, 10, 42, 101, 57, (16, 9))
    before, revision = session.current, session.revision
    with pytest.raises(ValueError, match="nearest pixel"):
        apply_edit(session, {"output_folder": "/uncommitted", "clip": 1,
                             "crop": {"crop_width": 90, "crop_height": 90}})
    assert session.current == before and session.revision == revision
    apply_edit(session, {"clip": 1, "crop": {"crop_enabled": False}})
    assert Crop.of(session.current.settings_for(ref)) == Crop(False, 10, 42, 101, 57, (16, 9))
    apply_edit(session, {"clip": 1, "crop": {"crop_ratio": None}})
    assert Crop.of(session.current.settings_for(ref)) == Crop(False, 10, 42, 101, 57)
    for _ in range(4):
        session.undo()
    assert session.current == initial
    session.redo()
    assert session.current.settings_for(ref).crop_ratio == (16, 9)


def test_locked_explicit_shape_and_default_settings_edits():
    session, ref = _session()
    apply_edit(session, {"clip": 1, "crop": {"crop_ratio": [1, 1], "crop_width": 70, "crop_height": 70}})
    assert Crop.of(session.current.settings_for(ref)) == Crop(False, 10, 20, 70, 70, (1, 1))
    apply_edit(session, {"settings": {"crop_ratio": [16, 9], "crop_width": 160}})
    assert session.current.settings.crop_height == 90
    for field in ("crop_x", "crop_y", "crop_width"):
        with pytest.raises(ValueError):
            apply_edit(session, {"clip": 1, "crop": {field: True}})


@pytest.mark.parametrize("version", range(1, 10))
def test_legacy_versions_migrate_to_free_and_schema10_roundtrips(tmp_path, version):
    session, ref = _session()
    path = tmp_path / "project.json"
    save_project(session.current, path)
    data = json.loads(path.read_text())
    assert data["version"] == PROJECT_VERSION
    data["version"] = version
    data["settings"]["crop_ratio"] = [1, 1]
    data["crops"][0]["crop"]["crop_ratio"] = [1, 1]
    if version == 8:
        for clip in data["clips"]:
            clip.pop("source")
    path.write_text(json.dumps(data))
    restored = load_project(path)
    assert restored.settings.crop_ratio is None and restored.settings_for(ref).crop_ratio is None
    edited = ProjectSession(restored)
    apply_edit(edited, {"clip": 1, "crop": {"crop_ratio": [16, 9]}})
    save_project(edited.current, path)
    assert load_project(path) == edited.current


def test_editor_validation_and_direct_commit_reject_corrupted_ratio():
    session, ref = _session()
    invalid = RenderSettings(crop_width=100, crop_height=100)
    object.__setattr__(invalid, "crop_ratio", (16, 9))
    with pytest.raises(ValueError, match="nearest pixel"):
        project_from_editor(session.current, invalid, (ref,), (ref,), ref, "", "", False)
    with pytest.raises(ValueError, match="nearest pixel"):
        session.commit(replace(session.current, settings=invalid))
    assert session.revision == 0
