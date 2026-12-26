"""Export admission, reviewed destinations and compatibility. Workers are simulated."""
from dataclasses import replace
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

import pytest

from timelapse_maker import combined, hardware, native, preferences, rendering
from timelapse_maker.editor_check import check_outputs
from timelapse_maker.engine import RenderSettings
from timelapse_maker.operations import ProjectSession
from timelapse_maker.project import Timing
from test_rendering import Runner, native_command, publish_native, snapshot


@pytest.mark.parametrize("good,warned,failed,skipped", [
    (1, 0, 1, 0), (0, 0, 2, 0), (1, 1, 1, 7), (100, 0, 0, 1),
])
def test_incomplete_editor_check_never_claims_ready(good, warned, failed, skipped):
    from timelapse_maker.app import Gdk
    from timelapse_maker.export_ui import EditorCheck
    if Gdk.Display.get_default() is None:
        pytest.skip("requires a display")
    outputs = [(f"{i}.mov", RenderSettings(codec_id="prores_mov"), 1920, 1080, 48)
               for i in range(good)]
    outputs += [(f"{i}.mp4", RenderSettings(), 1920, 1080, 48) for i in range(warned)]
    errors = [(f"missing{i}.mov", "Source dimensions unavailable") for i in range(failed)]
    widget = EditorCheck()
    widget.show(check_outputs(outputs), errors, skipped)
    summary = widget.status.get_label().lower()
    assert "ready" not in summary
    if outputs:
        assert f"{len(outputs)} output" in summary and "checked" in summary
    if failed:
        assert f"{failed} failed" in summary
    if warned:
        assert f"{warned} with warnings" in summary
    if skipped:
        assert f"{skipped} more not checked" in summary


@pytest.mark.parametrize("combined", [False, True])
@pytest.mark.parametrize("validate_only", [False, True])
def test_second_clip_stabilize_backend_rejected_before_publication(
        snapshot, tmp_path, monkeypatch, combined, validate_only):
    project, sequences = snapshot
    project = replace(project, combine_sequences=combined,
                      timings=((project.selected_sequences[1], Timing(stabilize_enabled=True)),))
    monkeypatch.setenv("TIMELAPSE_BACKEND", "cuda")
    monkeypatch.setattr(native, "native_executable", lambda: tmp_path / "fake-worker")
    monkeypatch.setattr(hardware, "worker_limits", lambda: ("4096", "1024"))
    monkeypatch.setattr(rendering.StabilizeSession, "prepare",
                        lambda *args: pytest.fail("Started motion analysis with an incompatible backend"))
    runner = Runner()
    result = rendering.render_project(project, sequences, tmp_path / "out", runner, tmp_path / "cache",
                                      validate_only=validate_only)
    assert not result.success and not result.completed
    assert "Stabilize" in result.message and "CPU" in result.message
    assert all("--preflight" in command for command in runner.commands)


@pytest.fixture
def admission(snapshot, tmp_path, monkeypatch):
    """Run the real admission and worker methods without GTK widgets, threads or media I/O."""
    from test_app import Widget
    from timelapse_maker import app

    project, sequences = snapshot
    project = replace(project, output_folder=str(tmp_path))
    values = {"export-name-template": "original-{sequence}"}
    monkeypatch.setattr(preferences, "runtime_values", lambda: values)
    outputs = rendering.planned_outputs(project, sequences, tmp_path)
    outputs[0].write_bytes(b"old export")
    dialog = Mock()
    monkeypatch.setattr(app.Adw, "AlertDialog", Mock(return_value=dialog))
    monkeypatch.setattr(app.GLib, "timeout_add", Mock())
    monkeypatch.setattr(app.GLib, "idle_add", lambda function, *args: function(*args))
    monkeypatch.setattr(app, "_validate_source_crops", Mock())
    monkeypatch.setattr(rendering, "native_command", native_command)
    window = SimpleNamespace(
        sequences=sequences, project_path=None, output_entry=Widget(str(tmp_path)), _rendering=False,
        _included_indices=lambda: [0, 1], _project_from_ui=lambda: project, _discard_scrub_cache=Mock(),
        progress=Widget(), export_issue=Widget(), render_button=Widget(), play_button=Widget(),
        _toast=Mock(), _append_log=Mock(), _start_queued_export=Mock(), _render_finished=Mock(),
        _preview_cache_root=lambda: tmp_path / "cache", _export_status=Mock(),
    )
    window._render_selected = MethodType(app.MainWindow._render_selected, window)
    window._render_worker = MethodType(app.MainWindow._render_worker, window)
    return window, dialog, values, outputs


@pytest.mark.parametrize("change", ["template", "existing", "new"])
def test_replace_response_invalidated_if_review_changed(admission, change):
    window, dialog, preferences, outputs = admission
    window._render_selected()
    assert not window._rendering
    if change == "template":
        preferences["export-name-template"] = "changed-{sequence}"
    elif change == "existing":
        outputs[0].write_bytes(b"another writer replaced the old export")
    else:
        outputs[1].write_bytes(b"new collision")
    dialog.connect.call_args.args[1](dialog, "replace")
    assert not window._rendering
    assert window.export_issue.get_text() or dialog.present.call_count == 2


@pytest.mark.parametrize("flag", ["_scan_busy", "_saving"])
def test_shared_and_immediate_desktop_delivery_refuse_unsettled_documents(admission, flag):
    from timelapse_maker.app import MainWindow
    window, dialog, _, outputs = admission
    setattr(window, flag, True)
    assert not MainWindow._begin_queue_delivery(window, Runner())
    completed = Mock()
    window._render_selected(completion=completed)
    assert not window._rendering and completed.call_count == 1
    assert isinstance(completed.call_args.args[1], ValueError)
    dialog.present.assert_not_called()
    assert outputs[0].read_bytes() == b'old export'


def test_desktop_delivery_respects_rejected_start_after_confirmation(admission, monkeypatch):
    from timelapse_maker.app import MainWindow
    window, dialog, _, outputs = admission
    window._render_selected()
    monkeypatch.setattr(MainWindow, '_begin_queue_delivery', Mock(return_value=False))
    dialog.connect.call_args.args[1](dialog, 'replace')
    assert not window._rendering and not getattr(window, '_pending_export', None)
    assert window.export_issue.get_text()
    assert outputs[0].read_bytes() == b'old export'


def test_approved_names_and_per_path_overwrite_survive_preparation(admission):
    window, dialog, preferences, outputs = admission
    window._render_selected()
    dialog.connect.call_args.args[1](dialog, "replace")
    assert window._rendering
    preferences["export-name-template"] = "changed-{sequence}"
    window.runner = Runner(publish_native)
    window._render_worker(*window._pending_export)
    result = window._render_finished.call_args.args[1]
    assert result.success and result.completed == outputs
    assert all(output.read_bytes() == b"finished" for output in outputs)
    commands = [cmd for cmd in window.runner.commands if "--preflight" not in cmd]
    assert [cmd[cmd.index("--overwrite") + 1] for cmd in commands] == ["1", "0"]


def test_new_collision_while_queued_blocks_the_entire_batch(admission):
    window, dialog, _, outputs = admission
    window._render_selected()
    dialog.connect.call_args.args[1](dialog, "replace")
    outputs[1].write_bytes(b"new collision")
    window.runner = Runner()
    window._render_worker(*window._pending_export)
    result = window._render_finished.call_args.args[1]
    assert not result.success and not result.completed
    assert not window.runner.commands
    assert outputs[0].read_bytes() == b"old export"
    assert outputs[1].read_bytes() == b"new collision"


def test_gui_control_permission_cannot_move_to_different_paths(admission):
    from timelapse_maker.gui_control import GuiControl

    window, _, preferences, outputs = admission
    window.current_progress = window.progress = Mock()
    scope = Mock()
    checked = []

    def authorize(path):
        checked.append(path)
        preferences["export-name-template"] = "changed-{sequence}"

    scope.write.side_effect = authorize
    status = GuiControl(window)._export({"action": "start", "overwrite": True}, scope)
    assert checked[:2] == list(outputs)
    assert not window._rendering and status["state"] == "failed"


def test_delivery_without_destination_does_not_offer_export(snapshot):
    from test_app import Widget
    from timelapse_maker.app import MainWindow

    project, sequences = snapshot
    window = Mock(_rendering=False, _syncing_delivery=False, sequences=sequences,
                  tabs={"Export": Widget(True)}, progress=Widget("Ready to export"),
                  render_button=Widget(), export_issue=Widget())
    window._project_from_ui.return_value = replace(project, output_folder="")
    window.codec_combo.get_active_id.return_value = "h264_mp4"
    MainWindow._refresh_delivery(window)
    assert "folder" in window.export_issue.get_text().lower()
    assert not window.render_button.sensitive
    assert "ready" not in window.progress.get_text().lower()


@pytest.mark.parametrize("combined_mode", [False, True])
@pytest.mark.parametrize("change", ["collision", "replace", "cancel"])
def test_last_publication_check_preserves_other_writers_and_prior_files(
        snapshot, tmp_path, monkeypatch, combined_mode, change):
    project, sequences = snapshot
    project = replace(project, combine_sequences=combined_mode)
    monkeypatch.setattr(rendering, "native_command", native_command)
    monkeypatch.setattr(combined, "native_command", native_command)
    destination = rendering.planned_outputs(project, sequences, tmp_path)[0]
    if change != "collision":
        destination.write_bytes(b"old")
    review = rendering.review_outputs(project, sequences, tmp_path)

    def race(command):
        if "--preflight" in command:
            return 0
        if change == "cancel":
            publish_native(command)
            runner.cancel()
            return 0
        destination.write_bytes(b"another writer")
        return publish_native(command)

    runner = Runner(race)
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / "cache",
                                      overwrite=True, review=review)
    assert not result.success and not result.completed
    assert result.cancelled == (change == "cancel")
    assert destination.read_bytes() == (b"old" if change == "cancel" else b"another writer")
    assert not list(tmp_path.glob(".ptm-job-*"))


def test_redirected_output_directory_requires_fresh_review(snapshot, tmp_path):
    project, sequences = snapshot
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    output = tmp_path / "output"
    output.symlink_to(first)
    review = rendering.review_outputs(project, sequences, output)
    output.unlink()
    output.symlink_to(second)
    runner = Runner()
    result = rendering.render_project(project, sequences, output, runner, tmp_path / "cache", review=review)
    assert not result.success and "changed" in result.message and not runner.commands
    assert not list(second.iterdir())


@pytest.mark.parametrize("combined_mode", [False, True])
@pytest.mark.parametrize("redirect", ["symlink", "replace_directory"])
def test_new_output_cannot_follow_directory_change_during_preflight(
        snapshot, tmp_path, monkeypatch, combined_mode, redirect):
    project, sequences = snapshot
    project = replace(project, combine_sequences=combined_mode)
    monkeypatch.setattr(rendering, "native_command", native_command)
    monkeypatch.setattr(combined, "native_command", native_command)
    output = tmp_path / "output"
    original, alternate = tmp_path / "first", tmp_path / "second"
    if redirect == "symlink":
        original.mkdir()
        alternate.mkdir()
        output.symlink_to(original)
    else:
        output.mkdir()
    review = rendering.review_outputs(project, sequences, output)

    def redirect_folder(command):
        if len(runner.commands) == 1:
            assert "--preflight" in command
            if redirect == "symlink":
                output.unlink()
                output.symlink_to(alternate)
            else:
                output.rename(original)
                output.mkdir()
        return publish_native(command)

    runner = Runner(redirect_folder)
    result = rendering.render_project(project, sequences, output, runner, tmp_path / "cache", review=review)
    assert not result.success and not result.completed
    assert not list(output.iterdir()) and not list(original.iterdir())


@pytest.mark.parametrize("alias", ["same", "symbolic", "hard"])
def test_delivery_cannot_replace_the_open_project(snapshot, tmp_path, alias):
    project, sequences = snapshot
    output = rendering.planned_outputs(project, sequences, tmp_path)[0]
    saved = output if alias == "same" else tmp_path / "saved.tlmaker"
    saved.write_bytes(b"saved project")
    if alias == "symbolic":
        output.symlink_to(saved)
    elif alias == "hard":
        output.hardlink_to(saved)
    with pytest.raises(ValueError, match="project file"):
        rendering.review_outputs(project, sequences, tmp_path, project_path=saved)
    assert saved.read_bytes() == b"saved project"


@pytest.mark.parametrize("combined_mode", [False, True])
def test_cancel_immediately_after_publication_retains_completed_files(
        snapshot, tmp_path, monkeypatch, combined_mode):
    project, sequences = snapshot
    project = replace(project, combine_sequences=combined_mode)
    monkeypatch.setattr(rendering, "native_command", native_command)
    monkeypatch.setattr(combined, "native_command", native_command)
    runner = Runner(publish_native)
    publish = rendering.publish_file

    def cancel_after_move(*args, **kwargs):
        publish(*args, **kwargs)
        runner.cancel()

    monkeypatch.setattr(rendering, "publish_file", cancel_after_move)
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / "cache")
    assert result.success == combined_mode and result.cancelled != combined_mode
    assert result.completed == result.planned[:1]
    assert result.completed[0].read_bytes() == b"finished"
    assert not any(path.exists() for path in result.planned[1:])


@pytest.mark.parametrize("combined_mode", [False, True])
@pytest.mark.parametrize("failure", ["corrupt", "cancel", "staged", "target", "unavailable"])
def test_failed_movie_verification_never_publishes_or_overwrites(
        snapshot, tmp_path, monkeypatch, combined_mode, failure):
    project, clips = snapshot
    project = replace(project, combine_sequences=combined_mode)
    monkeypatch.setattr(rendering, "native_command", native_command)
    monkeypatch.setattr(combined, "native_command", native_command)
    runner = Runner(publish_native)
    paths = rendering.planned_outputs(project, clips, tmp_path)
    for path in paths:
        path.write_bytes(b"prior output")

    def verify(staged, actual, selected, active, full):
        assert staged.parent.name.startswith(".ptm-job-") and staged.read_bytes() == b"finished"
        assert actual == project and len(selected) == (2 if combined_mode else 1)
        assert active is runner and full
        if failure == "corrupt": raise ValueError("invalid timestamps")
        if failure == "unavailable": raise OSError("no video reader")
        if failure == "cancel": runner.cancel()
        if failure == "staged": staged.write_bytes(b"other data")
        if failure == "target": paths[0].write_bytes(b"another writer")

    monkeypatch.setattr(rendering, "_verify_movie", verify)
    phases = []
    result = rendering.render_project(project, clips, tmp_path, runner, tmp_path / "cache", overwrite=True,
                                      full_verification=True, status=lambda phase, *_: phases.append(phase))
    assert not result.success and not result.completed and result.failed == paths[0]
    assert result.cancelled == (failure == "cancel") and phases[-1] == "Verifying"
    assert paths[0].read_bytes() == (b"another writer" if failure == "target" else b"prior output")
    assert all(path.read_bytes() == b"prior output" for path in paths[1:])
    assert not list(tmp_path.glob(".ptm-job-*"))


def test_second_corrupt_output_preserves_first_verified_file(snapshot, tmp_path, monkeypatch):
    project, clips = snapshot
    monkeypatch.setattr(rendering, "native_command", native_command)
    paths = rendering.planned_outputs(project, clips, tmp_path)
    paths[1].write_bytes(b"original")
    def verify(staged, *args):
        if staged.name == paths[1].name:
            raise ValueError("incomplete frame count")
    monkeypatch.setattr(rendering, "_verify_movie", verify)
    result = rendering.render_project(project, clips, tmp_path, Runner(publish_native), tmp_path / "cache",
                                      overwrite=True)
    assert not result.success and result.completed == paths[:1] and result.failed == paths[1]
    assert paths[0].read_bytes() == b"finished" and paths[1].read_bytes() == b"original"
    assert not list(tmp_path.glob(".ptm-job-*"))


def test_staged_file_changed_during_checkpoint_cannot_replace_verified_output(snapshot, tmp_path, monkeypatch):
    project, clips = snapshot
    output = rendering.planned_outputs(project, clips, tmp_path)[0]
    output.write_bytes(b'original')
    monkeypatch.setattr(rendering, 'native_command', native_command)
    monkeypatch.setattr(rendering, '_verify_movie', lambda *_: None)
    checkpoint = Mock()
    checkpoint.before_publish.side_effect = lambda stage, _: stage.write_bytes(b'changed after verification')
    with rendering.publication_checkpoint(checkpoint):
        result = rendering.render_project(project, clips, tmp_path, Runner(publish_native),
                                          tmp_path / 'cache', overwrite=True)
    assert not result.success and not result.completed and 'checkpoint' in result.message
    assert output.read_bytes() == b'original'
    assert not list(tmp_path.glob('.ptm-job-*'))
    checkpoint.published.assert_not_called()


def test_recheck_source_alias_after_worker_verification_on_replacement(snapshot, tmp_path, monkeypatch):
    project, clips = snapshot
    output = rendering.planned_outputs(project, clips, tmp_path)[0]
    output.write_bytes(b'old movie')
    other_source = clips[1].frames[0]

    def redirect(staged, *_):
        assert staged.read_bytes()
        other_source.unlink()
        other_source.symlink_to(output)

    monkeypatch.setattr(rendering, 'native_command', native_command)
    monkeypatch.setattr(rendering, '_verify_movie', redirect)
    result = rendering.render_project(project, clips, tmp_path, Runner(publish_native), tmp_path / 'cache', overwrite=True)
    assert not result.success and not result.completed
    assert 'source frame' in result.message
    assert output.read_bytes() == other_source.read_bytes() == b'old movie'


@pytest.mark.parametrize("reason", ["source", "document", "loading"])
def test_replacement_checks_the_open_desktop_project_after_queue_checkpoint(
        snapshot, tmp_path, monkeypatch, reason):
    """The reviewed movie inode is unchanged even if a different project starts using it."""
    from timelapse_maker.app import MainWindow
    project, clips = snapshot
    output = rendering.planned_outputs(project, clips, tmp_path)[0]
    output.write_bytes(b'old movie')
    monkeypatch.setattr(rendering, 'native_command', native_command)
    window = SimpleNamespace(history=ProjectSession(project), runner=Runner(publish_native),
                             project_path=None, _rendering=True, _scan_busy=False)
    window.history.set_catalog(clips)
    MainWindow._refresh_document_state(window)

    def switch_project(stage, destination):
        assert stage.read_bytes() and destination == output
        window.history = ProjectSession()
        if reason == 'source':
            photo = tmp_path / 'excluded000.png'
            photo.symlink_to(output)
            window.history.set_catalog([replace(clips[0], prefix='excluded', frames=(photo,))])
            assert not window.history.current.selected_sequences
        elif reason == 'document':
            window.project_path = tmp_path / 'opened.tlmaker'
            window.project_path.symlink_to(output)
        else:
            window._scan_busy = True
        MainWindow._refresh_document_state(window)

    checkpoint = Mock()
    checkpoint.before_publish.side_effect = switch_project
    with rendering.publication_checkpoint(checkpoint):
        result = rendering.render_project(project, clips, tmp_path, window.runner, tmp_path / 'cache',
                                          overwrite=True)
    assert not result.success and not result.completed
    assert {'source': 'source frame', 'document': 'project file', 'loading': 'finish loading'}[reason] in result.message
    assert output.read_bytes() == b'old movie'
    assert not list(tmp_path.glob('.ptm-job-*'))
    checkpoint.published.assert_not_called()


@pytest.mark.parametrize('replace_catalog', [False, True])
def test_replacement_ignores_background_edits_but_stops_on_a_changed_catalog(
        snapshot, tmp_path, monkeypatch, replace_catalog):
    project, clips = snapshot
    output = rendering.planned_outputs(project, clips, tmp_path)[0]
    output.write_bytes(b'old movie')
    runner, opened = Runner(publish_native), ProjectSession()
    opened.set_catalog([clips[0]])
    rendering.protect_open_sources(runner, opened, None)
    guard = runner._open_sources
    assert guard.sequences is opened.sequences
    monkeypatch.setattr(rendering, 'native_command', native_command)
    original = rendering._validate_destinations
    checked = []

    def validate(paths, sequences, project=None):
        original(paths, sequences, project)
        if sequences is guard.sequences:
            checked.append(paths)
            if len(checked) == 2:  # replace the catalog during the final worker check
                if replace_catalog:
                    opened.set_catalog(clips)
                else:
                    opened.commit(replace(opened.current, output_folder=str(tmp_path / 'other')))
                rendering.protect_open_sources(runner, opened, None)

    monkeypatch.setattr(rendering, '_validate_destinations', validate)
    result = rendering.render_project(project, clips, tmp_path, runner, tmp_path / 'cache', overwrite=True)
    assert len(checked) == 2
    if replace_catalog:
        assert not result.success and 'sources changed' in result.message
        assert output.read_bytes() == b'old movie'
    else:
        assert result.success and output.read_bytes() == b'finished'
        assert runner._open_sources is guard
