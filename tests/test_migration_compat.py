"""Metadata and clock checks. See fixtures/format24/paired.py for guarded CPU pixel comparison."""
from hashlib import sha256
import json

import pytest

from fixtures.format24.paired import COUNT, EXPECTED, SIZE, clock, materialize
from test_native import native_binary  # noqa: F401
from timelapse_maker.engine import RenderSettings
from timelapse_maker.operations import ConflictError, ProjectSession, UpgradeRequired, scan_project
from timelapse_maker.project import PROJECT_VERSION, load_project
from timelapse_maker.rendering import planned_outputs, validate_project_sources
from timelapse_maker.stabilize import HEADER, MOTION, write_offsets


def _check_edit(session):
    project = session.current
    session.set_catalog(scan_project(project))
    assert project == session.current
    validate_project_sources(project, session.sequences, lambda _: SIZE, check_files=True)
    assert list(clock(project, session.sequences).items()) == list(EXPECTED.items())
    dawn, lock = project.selected_sequences
    assert project.active_sequence == dawn and project.display_order == (dawn, lock)
    assert dict(project.markers) == {lock: (0, 5, 11), dawn: (1, 4, 6, 10)}
    settings = project.settings_for(dawn)
    assert settings.trim_cuts == ((4, 6),) and settings.trim_splits == (8,) and settings.hold_seconds == .125
    assert settings.retime_enabled and tuple(n.speed for n in settings.retime_nodes) == (.75, 1.25, .75)
    assert settings.ramp_enabled and settings.ramp_nodes == ((1, 0.), (6, .25), (10, 0.))
    assert settings.color_drift_enabled and settings.color_drift_nodes == ((1, -.25), (7, .5), (10, 0.))
    assert settings.crop_enabled and settings.crop_ratio == (16, 9)
    assert settings.pan_zoom_enabled and settings.pan_zoom_end == (42, 22, 64, 36)
    assert settings.stabilize_zoom_limit == RenderSettings().stabilize_zoom_limit == 1.05
    locked = project.settings_for(lock)
    assert locked.stabilize_enabled and locked.stabilize_fill and locked.stabilize_zoom_limit == 2.
    assert locked.stabilize_nodes == ((0, 0, 0.), (5, 0, 16.), (11, 0, 0.))
    return locked


def test_format24_upgrade_retains_saved_edits_sources_outputs_and_rollback(tmp_path):
    path = materialize(tmp_path)
    original = path.read_bytes()
    session = ProjectSession.open(path)
    locked = _check_edit(session)

    # This still take has zero measured motion. Its 16-pixel manual displacement
    # needs 8/7 fill. Applying the new 1.05 default would silently weaken it.
    motion = tmp_path / "motion.bin"
    motion.write_bytes(HEADER.pack(b"PTMMOTN1", COUNT, MOTION.size) + MOTION.pack(0., 0., 1.) * COUNT)
    summary = write_offsets(motion, tmp_path / "offsets.bin", SIZE, nodes=locked.stabilize_nodes,
                            zoom_limit=locked.stabilize_zoom_limit)
    assert summary["zoom"] == pytest.approx(8 / 7) and summary["correction_fraction"] == 1.

    def outputs(editor):
        return planned_outputs(editor.current, editor.sequences, tmp_path / "output", "{sequence}")

    def inventory():
        return {p: sha256(p.read_bytes()).digest() for d in ("photos", "output") for p in (tmp_path / d).iterdir()}

    targets = outputs(session)
    for target in targets:
        target.write_bytes(b"already delivered")
    before = inventory()
    with pytest.raises(UpgradeRequired) as required:
        session.save()
    backup = required.value.backup_path
    assert required.value.version == 24 and not backup.exists() and path.read_bytes() == original
    session.save(allow_upgrade=True)
    assert json.loads(path.read_bytes())["version"] == PROJECT_VERSION
    assert backup == session.file.backup_path and backup.read_bytes() == original
    for document in (path, backup):
        restored = ProjectSession.open(document)
        _check_edit(restored)
        assert restored.current == session.current and outputs(restored) == targets
    with pytest.raises(ConflictError, match="preserved"):
        ProjectSession.open(backup).save(allow_upgrade=True)
    assert backup.read_bytes() == original and inventory() == before


def test_separate_analysed_takes_verify_their_own_metadata(tmp_path, native_binary):
    from timelapse_maker.rendering import render_project
    from timelapse_maker.runner import FFmpegRunner

    session = ProjectSession.open(materialize(tmp_path))
    _check_edit(session)
    result = render_project(session.current, session.sequences, tmp_path / "output", FFmpegRunner(),
                            tmp_path / "cache", name_template="{sequence}", full_verification=True)
    assert result.success, result.message
    assert [path.name for path in result.completed] == ["Dawn_0001.mkv", "Lock_0001.mkv"]


@pytest.mark.parametrize("payload, expected", [
    ({"version": 1, "retime_enabled": True, "retime_points": [[0, 1], [.5, 1.75], [1, .5]]},
     {"retime_enabled": True, "retime_speed": 1.75}),
    ({"version": 19, "clips": [], "settings": {"straighten_enabled": True, "straighten_angle": 1.5,
                                  "straighten_flip_horizontal": True}},
     {"transform_enabled": True, "transform_rotation": 1.5, "transform_flip_horizontal": True}),
    ({"version": 24, "clips": [], "settings": {"stabilize_enabled": True}}, {"stabilize_zoom_limit": 2.}),
])
def test_legacy_defaults_survive_save_as_without_touching_original(tmp_path, payload, expected):
    source, target = tmp_path / "old.tlmaker", tmp_path / "new.tlmaker"
    original = json.dumps(payload).encode()
    source.write_bytes(original)
    session = ProjectSession.open(source)
    session.save(target)
    saved = load_project(target)
    assert saved == session.current and source.read_bytes() == original
    assert {field: getattr(saved.settings, field) for field in expected} == expected
