import json

import pytest

from timelapse_maker import _storage
from timelapse_maker import presets
from timelapse_maker.engine import RenderSettings


def test_saved_presets_use_shared_listing(tmp_path, monkeypatch):
    monkeypatch.setattr(presets, "preset_dir", lambda: tmp_path)
    path = presets.save_export_preset("MyRender", RenderSettings())
    assert presets.list_export_presets()[0]["path"] == str(path)
    with pytest.raises(FileNotFoundError):
        presets.load_export_preset("nonexistent")


def test_save_preset_preserves_existing_file_when_write_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(presets, "preset_dir", lambda: tmp_path)
    path = tmp_path / "MyRender.json"
    original = '{"codec_id": "h264_mp4"}'
    path.write_text(original, encoding="utf-8")

    def fail_fsync(_fd):
        raise OSError("write failed")

    monkeypatch.setattr(_storage.os, "fsync", fail_fsync)

    with pytest.raises(OSError, match="write failed"):
        presets.save_export_preset("MyRender", RenderSettings(codec_id="h265_mp4"), overwrite=True)

    assert path.read_text(encoding="utf-8") == original
    assert list(tmp_path.iterdir()) == [path]


def test_save_preset_rejects_settings_it_cannot_reload(tmp_path, monkeypatch):
    monkeypatch.setattr(presets, "preset_dir", lambda: tmp_path)

    with pytest.raises(ValueError, match="custom_width"):
        presets.save_export_preset("Invalid", RenderSettings(custom_width=1))

    assert list(tmp_path.iterdir()) == []


def test_import_legacy_presets_uses_complete_copy(tmp_path, monkeypatch):
    legacy = tmp_path / "old" / "timelapse_presets"
    legacy.mkdir(parents=True)
    source = legacy / "Favorite.json"
    source.write_text('{"codec_id": "h265_mp4"}', encoding="utf-8")
    target = tmp_path / "new"
    target.mkdir()
    monkeypatch.setattr(presets, "preset_dir", lambda: target)

    presets.import_legacy_presets(tmp_path / "old")

    assert (target / source.name).read_text(encoding="utf-8") == source.read_text(encoding="utf-8")
    assert not list(target.glob("*.tmp"))


def test_load_preset_rejects_non_object_json(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("[]", encoding="utf-8")

    with pytest.raises(ValueError, match="JSON object"):
        presets.load_export_preset(path.stem, path.parent)


def test_load_preset_rejects_wrong_setting_types(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"input_fps": "fast"}', encoding="utf-8")

    with pytest.raises(ValueError, match="FPS"):
        presets.load_export_preset(path.stem, path.parent)

    path.write_text('{"crop_x": null}', encoding="utf-8")
    with pytest.raises(ValueError, match="crop_x"):
        presets.load_export_preset(path.stem, path.parent)


@pytest.mark.parametrize(
    ("legacy_index", "codec_id"),
    [
        (0, "h264_mp4"),
        (1, "h265_mp4"),
        (2, "h265_mp4"),
        (3, "vp9_webm"),
        (4, "vp9_webm"),
        (5, "prores_mov"),
        (6, "prores_mov"),
        (7, "dnxhr_mov"),
        (8, "dnxhr_mov"),
    ],
)
def test_load_preset_maps_legacy_codec_families(tmp_path, legacy_index, codec_id):
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps({"codec_choice_idx": legacy_index}), encoding="utf-8")

    assert presets.load_export_preset(path.stem, path.parent).codec_id == codec_id


def test_load_preset_migrates_portable_legacy_settings(tmp_path):
    path = tmp_path / "legacy.json"
    path.write_text(
        json.dumps(
            {
                "input_fps": 12.0,
                "output_fps": 30.0,
                "hwaccel_choice_idx": 0,
                "codec_choice_idx": 3,
                "quality_spin_value": 31,
                "scale_type_combo_idx": 6,
                "scale_custom_width_text": "2048",
                "scale_custom_height_text": "1152",
            }
        ),
        encoding="utf-8",
    )

    settings = presets.load_export_preset(path.stem, path.parent)

    assert settings.input_fps == 12
    assert settings.output_fps == 30
    assert settings.codec_id == "vp9_webm"
    assert settings.crf == 31
    assert (settings.scale, settings.custom_width, settings.custom_height) == ("custom", 2048, 1152)


def test_load_preset_uses_defaults_for_unsupported_legacy_choices(tmp_path):
    path = tmp_path / "legacy.json"
    path.write_text(
        json.dumps(
            {
                "hwaccel_choice_idx": 1,
                "codec_choice_idx": 1,
                "quality_spin_value": 7,
                "preset_combo_text": "p7",
                "scale_type_combo_idx": 1,
                "scale_percentage_value": 25,
            }
        ),
        encoding="utf-8",
    )

    settings = presets.load_export_preset(path.stem, path.parent)

    assert settings.codec_id == "h265_mp4"
    assert settings.crf == RenderSettings().crf
    assert settings.scale == "original"


def test_load_preset_current_keys_win_over_legacy_values(tmp_path):
    path = tmp_path / "mixed.json"
    path.write_text(
        json.dumps(
            {
                "codec_choice_idx": 1,
                "codec_id": "vp9_webm",
                "quality_spin_value": 18,
                "crf": 42,
                "scale_type_combo_idx": 2,
                "scale": "720p",
            }
        ),
        encoding="utf-8",
    )

    settings = presets.load_export_preset(path.stem, path.parent)

    assert (settings.codec_id, settings.crf, settings.scale) == ("vp9_webm", 42, "720p")


def test_export_presets_preserve_creative_settings_and_filename():
    from dataclasses import replace
    from timelapse_maker.engine import CODECS
    current = RenderSettings(input_fps=12, output_basename="Moon", crop_enabled=True,
                             crop_width=200, crop_height=100, crop_ratio=(2, 1), trim_start=3, trim_end=30,
                             lens_manual_enabled=True, lens_manual_amount=.11,
                             warp_enabled=True, warp_points=((.5,.5,.02,0.),),
                             straighten_enabled=True, straighten_angle=2., transform_enabled=True, transform_flip_vertical=True,
                             pan_zoom_enabled=True, pan_zoom_start=(0,0,200,100), pan_zoom_end=(50,25,100,50),
                             retime_enabled=True, retime_speed=2, hold_seconds=.5,
                             deflicker_enabled=True, deflicker_region=(0, 0, 20, 20))
    for name, preset in presets.EXPORT_BUILTINS.items():
        applied = presets.apply_export_preset(current, preset)
        assert applied == replace(current, **presets.export_values(preset))
    master = presets.EXPORT_BUILTINS['ProRes master']
    assert CODECS[master.codec_id].pix_fmt == 'yuv422p10le'
    sharing = presets.EXPORT_BUILTINS['MP4 for sharing']
    assert (sharing.codec_id, sharing.scale, sharing.crf) == ('h264_mp4', '1080p', 20)


def test_export_preset_save_remove_restore_and_conflicting_name(tmp_path, monkeypatch):
    monkeypatch.setattr(presets, 'preset_dir', lambda: tmp_path)
    settings = RenderSettings(codec_id='prores_mov', output_basename='private', trim_start=2)
    path = presets.save_export_preset('My master', settings)
    original = path.read_text()
    assert set(json.loads(original)) == set(presets.EXPORT_FIELDS)
    assert presets.load_export_preset(path.stem, path.parent) == RenderSettings(codec_id='prores_mov')
    with pytest.raises(FileExistsError):
        presets.save_export_preset('My master', RenderSettings())
    assert path.read_text() == original
    removed = presets.remove_export_preset('My master')
    assert removed == original and not path.exists()
    presets.restore_export_preset('My master', removed)
    assert path.read_text() == original
    presets.save_export_preset('My master', RenderSettings(), overwrite=True)
    with pytest.raises(FileExistsError):
        presets.restore_export_preset('My master', removed)
    assert presets.load_export_preset(path.stem, path.parent).codec_id == 'h264_mp4'
    assert not list(tmp_path.glob('*.tmp'))


@pytest.mark.parametrize('name', ['', '../outside', 'folder/name', 'ProRes master', 'MP4 FOR SHARING', 'x'*65])
def test_export_presets_reject_unsafe_or_builtin_names(tmp_path, monkeypatch, name):
    monkeypatch.setattr(presets, 'preset_dir', lambda: tmp_path)
    with pytest.raises(ValueError):
        presets.save_export_preset(name, RenderSettings())
    with pytest.raises(ValueError):
        presets.remove_export_preset(name)
    assert not list(tmp_path.iterdir())


def test_export_save_failure_keeps_previous_preset(tmp_path, monkeypatch):
    monkeypatch.setattr(presets, 'preset_dir', lambda: tmp_path)
    path = presets.save_export_preset('Master', RenderSettings())
    original = path.read_text()
    def fail(_): raise OSError('disk full')
    monkeypatch.setattr(_storage.os, 'fsync', fail)
    with pytest.raises(OSError):
        presets.save_export_preset('Master', RenderSettings(codec_id='prores_mov'), overwrite=True)
    assert path.read_text() == original
    assert not list(tmp_path.glob('*.tmp'))


def test_removing_linked_preset_does_not_touch_target(tmp_path, monkeypatch):
    monkeypatch.setattr(presets, 'preset_dir', lambda: tmp_path)
    target = tmp_path / 'target'; target.write_text('keep')
    link = tmp_path / 'Link.json'; link.symlink_to(target)
    with pytest.raises(ValueError):
        presets.remove_export_preset('Link')
    assert target.read_text() == 'keep' and link.is_symlink()


def test_delivery_lookup_is_read_only_and_honors_xdg(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    directory = presets.preset_dir()
    assert directory == tmp_path / 'config' / 'timelapse-maker' / 'presets'
    assert presets.list_export_presets() == [] and not directory.exists()
    assert presets.load_export_preset('MP4 for sharing') == presets.EXPORT_BUILTINS['MP4 for sharing']
    assert not directory.exists()


def test_delivery_one_commit_preserves_all_other_state_and_roundtrips(tmp_path):
    from dataclasses import asdict, replace
    from timelapse_maker.operations import ConflictError, ProjectSession
    from timelapse_maker.project import (Crop, Lens, PanZoom, Project, SequenceRef, Straighten,
                                        Timing, Warp, load_project, save_project)
    ref = SequenceRef('/offline', 'A', '.png', 0, 3)
    other = replace(ref, prefix='B')
    settings = RenderSettings(input_fps=12, output_basename='private', trim_start=1,
                              crop_enabled=True, crop_width=100, crop_height=80,
                              deflicker_enabled=True, lens_manual_enabled=True, lens_manual_amount=.2)
    before = Project(input_folder='/offline', output_folder='/destination', settings=settings,
                     selected_sequences=(other, ref), active_sequence=ref, combine_sequences=True,
                     crops=((ref, Crop(True, 2, 4, 60, 40)),), timings=((ref, Timing(trim_start=2)),),
                     pan_zooms=((ref, PanZoom()),), straightens=((ref, Straighten()),),
                     warps=((ref, Warp()),), lenses=((ref, Lens()),)).with_clips((ref, other))
    session = ProjectSession(before)
    legacy = tmp_path / 'Legacy.json'
    legacy.write_text(json.dumps(asdict(RenderSettings(codec_id='prores_mov', input_fps=99,
                                                       output_basename='unwanted'))))
    applied = presets.apply_delivery_preset(session, 'Legacy', tmp_path, expected_revision=0)
    assert applied == replace(before, settings=replace(settings, **presets.export_values(RenderSettings(codec_id='prores_mov'))))
    assert session.revision == 1
    session.undo(); assert session.current == before
    session.redo(); assert session.current == applied
    saved = tmp_path / 'project.json'
    save_project(applied, saved)
    assert load_project(saved) == applied
    revision = session.revision
    library = tmp_path / 'library'
    path = presets.save_delivery_preset(session, 'Saved', library, expected_revision=revision)
    assert session.current == applied and session.revision == revision
    assert set(json.loads(path.read_text())) == set(presets.EXPORT_FIELDS)
    assert presets.list_export_presets(library) == [
        {'name': 'Saved', 'settings': presets.export_values(applied.settings), 'path': str(path)}]
    for operation in (presets.apply_delivery_preset, presets.save_delivery_preset):
        with pytest.raises(ConflictError):
            operation(session, 'Missing', tmp_path / 'untouched', expected_revision=revision - 1)
    assert not (tmp_path / 'untouched').exists()
    assert session.current == applied and session.revision == revision


@pytest.mark.parametrize('name', [' bad', 'bad ', '.', '..', None, 1])
def test_delivery_rejects_additional_invalid_names_before_io(tmp_path, name):
    folder = tmp_path / 'absent'
    with pytest.raises(ValueError):
        presets.save_export_preset(name, RenderSettings(), folder)
    assert not folder.exists()


def test_delivery_scope_denial_precedes_reads_and_mkdir(tmp_path):
    folder = tmp_path / 'absent'
    def deny(path):
        raise PermissionError('denied')
    for operation in (
        lambda: presets.list_export_presets(folder, check_path=deny),
        lambda: presets.load_export_preset('Saved', folder, check_path=deny),
        lambda: presets.save_export_preset('Saved', RenderSettings(), folder, check_path=deny),
        lambda: presets.remove_export_preset('Saved', folder, check_path=deny),
        lambda: presets.restore_export_preset('Saved', '{}', folder, check_path=deny),
    ):
        with pytest.raises(PermissionError): operation()
    assert not folder.exists()
    def deny_file(path):
        if path.suffix == '.json': raise PermissionError('file denied')
    with pytest.raises(PermissionError):
        presets.save_export_preset('Saved', RenderSettings(), folder, check_path=deny_file)
    assert not folder.exists()


def test_delivery_collision_and_read_bounds(tmp_path, monkeypatch):
    import os
    path = presets.save_export_preset('Saved', RenderSettings(), tmp_path)
    with pytest.raises(ValueError, match='capitalization'):
        presets.save_export_preset('saved', RenderSettings(), tmp_path, overwrite=True)
    duplicate = tmp_path / 'saved.json'; duplicate.write_text(path.read_text())
    with pytest.raises(ValueError, match='capitalization'):
        presets.list_export_presets(tmp_path)
    duplicate.unlink()
    path.write_bytes(b' ' * (presets.MAX_PRESET_BYTES + 1))
    with pytest.raises(ValueError, match='64 KiB'):
        presets.remove_export_preset('Saved', tmp_path)
    assert path.exists()
    path.unlink(); os.mkfifo(path)
    with pytest.raises(ValueError, match='regular'):
        presets.load_export_preset('Saved', tmp_path)
    with pytest.raises(ValueError, match='regular'):
        presets.save_export_preset('Saved', RenderSettings(), tmp_path, overwrite=True)
    path.unlink()
    monkeypatch.setattr(presets, 'MAX_PRESETS', 1)
    presets.save_export_preset('Saved', RenderSettings(), tmp_path)
    with pytest.raises(ValueError, match='256'):
        presets.save_export_preset('Another', RenderSettings(), tmp_path)
    (tmp_path / 'Extra.json').write_text('{}')
    with pytest.raises(ValueError, match='256'):
        presets.list_export_presets(tmp_path)


def test_delivery_refuses_linked_folder_or_file(tmp_path):
    folder = tmp_path / 'real'; folder.mkdir()
    linked = tmp_path / 'alias'; linked.symlink_to(folder, target_is_directory=True)
    with pytest.raises(ValueError, match='Linked'):
        presets.list_export_presets(linked)
    target = tmp_path / 'target'; target.write_text('{}')
    (folder / 'Saved.json').symlink_to(target)
    for operation in (
        lambda: presets.load_export_preset('Saved', folder),
        lambda: presets.save_export_preset('Saved', RenderSettings(), folder, overwrite=True),
        lambda: presets.restore_export_preset('Saved', '{}', folder),
    ):
        with pytest.raises(ValueError, match='Linked'): operation()
    assert target.read_text() == '{}'


@pytest.mark.parametrize('receipt', ['not json', '[]', '{"output_fps": 0}', ' ' * 65537, None])
def test_delivery_invalid_receipt_does_not_create_library(tmp_path, receipt):
    folder = tmp_path / 'absent'
    with pytest.raises(ValueError):
        presets.restore_export_preset('Saved', receipt, folder)
    assert not folder.exists()


def test_delivery_lock_conflict_preserves_saved_file(tmp_path):
    import fcntl
    import os
    path = presets.save_export_preset('Saved', RenderSettings(), tmp_path)
    original = path.read_text()
    descriptor = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError, match='busy'):
            presets.save_export_preset('Saved', RenderSettings(codec_id='prores_mov'), tmp_path, overwrite=True)
        with pytest.raises(BlockingIOError, match='busy'):
            presets.remove_export_preset('Saved', tmp_path)
    finally:
        os.close(descriptor)
    assert path.read_text() == original
