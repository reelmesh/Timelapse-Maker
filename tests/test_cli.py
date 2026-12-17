from dataclasses import asdict
import json
from pathlib import Path
import signal
import subprocess
import sys

import pytest

from timelapse_maker import cli
from timelapse_maker.project import load_project
from timelapse_maker.rendering import RenderResult


@pytest.fixture
def project(tmp_path, capsys):
    source = tmp_path / "photos"
    source.mkdir()
    for name in ("A001.jpg", "A002.jpg", "B001.jpg", "B002.jpg"):
        (source / name).write_bytes(b"scan-only fixture; never decoded")
    path = tmp_path / "project.tlmaker"
    assert cli.main(["create", str(path), "--input", str(source), "--output", str(tmp_path / "output"), "--json"]) == 0
    capsys.readouterr()
    return path


def test_create_inspect_and_edit_roundtrip(project, tmp_path, capsys):
    assert cli.main(["inspect", str(project), "--json"]) == 0
    inspected = json.loads(capsys.readouterr().out)
    assert len(inspected["clips"]) == 2
    assert all(clip["selected"] for clip in inspected["clips"])
    patch = tmp_path / "edit.json"
    patch.write_text(json.dumps({
        "clip": 1, "crop": {"crop_enabled": True, "crop_width": 100, "crop_height": 200},
        "timing": {"trim_start": 1, "hold_seconds": 2}, "view": 1,
        "select": [2, 1], "combine_sequences": True, "settings": {"output_fps": 30},
    }))
    assert cli.main(["edit", str(project), "--patch", str(patch), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    saved = load_project(project)
    assert [ref.prefix for ref in saved.selected_sequences] == ["B", "A"]
    first = saved.selected_sequences[1]
    assert saved.settings_for(first).crop_width == 100
    assert saved.settings_for(first).trim_start == 1
    assert saved.settings_for(first).hold_seconds == 2
    assert saved.settings.output_fps == 30
    assert saved.active_sequence == first
    assert result["project"]["combine_sequences"] is True
    assert result["revision"] == 1


@pytest.mark.parametrize("patch", [
    {"settings": {"typo": 24}}, {"crop": {}}, {"clip": True, "timing": {}},
    {"clip": 1, "crop": {"crop_enabled": "yes"}}, {"select": [1, 1]},
    {"combine_sequences": "yes"}, {"output_folder": None},
    {"clip": 1, "timing": {"trim_start": 3}},
])
def test_invalid_edit_does_not_change_file(project, tmp_path, capsys, patch):
    original = project.read_bytes()
    source = tmp_path / "patch.json"
    source.write_text(json.dumps(patch))
    assert cli.main(["edit", str(project), "--patch", str(source), "--json"]) == 1
    assert "error" in json.loads(capsys.readouterr().out)
    assert project.read_bytes() == original


def test_edit_by_complete_ref_and_stdin(project, capsys, monkeypatch):
    from io import StringIO
    ref = load_project(project).selected_sequences[1]
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps({"select": [asdict(ref)], "view": asdict(ref)})))
    assert cli.main(["--json", "edit", str(project), "--patch", "-"]) == 0
    assert load_project(project).selected_sequences == (ref,)


def test_reference_numbers_reject_boolean_aliases(project, tmp_path, capsys):
    ref = asdict(load_project(project).selected_sequences[0])
    ref["first_number"] = True
    patch = tmp_path / "patch.json"
    patch.write_text(json.dumps({"view": ref}))
    original = project.read_bytes()
    assert cli.main(["edit", str(project), "--patch", str(patch), "--json"]) == 1
    assert project.read_bytes() == original


def test_create_requires_explicit_overwrite(project, capsys):
    original = project.read_bytes()
    assert cli.main(["create", str(project), "--json"]) == 1
    assert project.read_bytes() == original
    assert "overwrite" in capsys.readouterr().out
    assert cli.main(["create", str(project), "--overwrite", "--json"]) == 0
    assert not load_project(project).selected_sequences


def test_scan_and_help_are_display_independent(tmp_path, capsys):
    (tmp_path / "one01.jpg").touch()
    assert cli.main(["scan", str(tmp_path), "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["clips"]) == 1
    result = subprocess.run([sys.executable, "-c", "import runpy, sys; sys.modules['gi'] = None; sys.argv = ['timelapse_maker', '--help']; runpy.run_module('timelapse_maker', run_name='__main__')"],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "render" in result.stdout


@pytest.mark.parametrize("success,cancelled,exit_code", [(True, False, 0), (False, False, 1), (False, True, 130)])
def test_render_result_status_and_cancellation(project, capsys, monkeypatch, success, cancelled, exit_code):
    previous = signal.getsignal(signal.SIGINT)
    calls = []

    def render(model, sequences, output, runner, cache, **kwargs):
        calls.append(kwargs["overwrite"])
        kwargs["status"]("Checking", 1, 2, "output.mp4")
        kwargs["log"]("native log")
        if cancelled:
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
            assert runner._cancelled.is_set()
        return RenderResult(completed=(output / "done.mp4",) if success else (),
                            cancelled=cancelled, message="test result", success=success)

    monkeypatch.setattr(cli, "render_project", render)
    assert cli.main(["render", str(project), "--json"]) == exit_code
    captured = capsys.readouterr()
    assert json.loads(captured.out)["success"] is success
    assert "Checking" in captured.err and "native log" in captured.err
    assert calls == [False]
    assert signal.getsignal(signal.SIGINT) == previous


def test_render_overwrite_and_output_are_explicit_and_not_saved(project, tmp_path, capsys, monkeypatch):
    original = project.read_bytes()
    output = tmp_path / "another output"

    def render(model, sequences, directory, runner, cache, **kwargs):
        assert directory == output
        assert kwargs["overwrite"] is True
        return RenderResult(completed=(directory / "done.mp4",))

    monkeypatch.setattr(cli, "render_project", render)
    assert cli.main(["render", str(project), "--output", str(output), "--overwrite", "--json"]) == 0
    assert project.read_bytes() == original


def test_conflicting_edit_preserves_other_writer(project, tmp_path, capsys, monkeypatch):
    patch = tmp_path / "patch.json"
    patch.write_text('{"settings":{"output_fps":30}}')
    original_edit = cli._edit

    def competing_edit(session, data):
        original_edit(session, data)
        other = cli.ProjectSession.open(project)
        other.commit(cli.replace(other.current, output_folder="other-writer"))
        other.save()

    monkeypatch.setattr(cli, "_edit", competing_edit)
    assert cli.main(["edit", str(project), "--patch", str(patch), "--json"]) == 1
    assert load_project(project).output_folder == "other-writer"
    assert "ConflictError" in capsys.readouterr().out


def test_clip_id_survives_separate_cli_processes_and_offline_edit(tmp_path):
    source = tmp_path / "photos"
    source.mkdir()
    for name in ("A001.jpg", "A002.jpg"):
        (source / name).write_bytes(b"scan-only fixture; never decoded")
    path = tmp_path / "stable.tlmaker"

    def invoke(*arguments):
        result = subprocess.run([sys.executable, "-m", "timelapse_maker", *map(str, arguments), "--json"],
                                capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)

    created = invoke("create", path, "--input", source)
    identifier = created["clips"][0]["id"]
    assert invoke("inspect", path)["clips"][0]["id"] == identifier
    source.rename(tmp_path / "moved-photos")
    patch = tmp_path / "patch.json"
    patch.write_text(json.dumps({"select": [], "view": None, "clip": identifier,
                                 "timing": {"hold_seconds": .5}}))
    edited = invoke("edit", path, "--patch", patch)
    assert edited["clips"][0]["id"] == identifier
    assert not edited["clips"][0]["available"] and not edited["clips"][0]["selected"]
    reopened = invoke("inspect", path)
    assert reopened["clips"] == edited["clips"]
    ref = load_project(path).known_refs()[0]
    assert load_project(path).settings_for(ref).hold_seconds == .5


@pytest.mark.parametrize("success,cancelled,exit_code", [(True, False, 0), (False, False, 1), (False, True, 130)])
def test_validate_reports_shared_preflight_and_preserves_project(project, tmp_path, capsys, monkeypatch,
                                                               success, cancelled, exit_code):
    original = project.read_bytes()
    output, cache = tmp_path / "check-output", tmp_path / "check-cache"
    previous = signal.getsignal(signal.SIGINT)
    calls = []

    def validate(model, sequences, directory, runner, scratch, **kwargs):
        calls.append((directory, scratch, kwargs["overwrite"], kwargs["validate_only"]))
        assert model == load_project(project)
        kwargs["status"]("Checking", 1, 2, "planned.mp4")
        kwargs["log"]("preflight log")
        if cancelled:
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
            assert runner._cancelled.is_set()
        return RenderResult(planned=(directory / "planned.mp4",), success=success, cancelled=cancelled,
                            message="Validation passed." if success else "Native preflight failed.")

    monkeypatch.setattr(cli, "render_project", validate)
    assert cli.main(["validate", str(project), "--output", str(output), "--cache-dir", str(cache),
                     "--overwrite", "--json"]) == exit_code
    result = capsys.readouterr()
    payload = json.loads(result.out)
    assert payload["success"] is success and payload["cancelled"] is cancelled
    assert payload["planned"] == [str(output / "planned.mp4")] and payload["completed"] == []
    assert payload["message"] == ("Validation passed." if success else "Native preflight failed.")
    assert '"phase": "Checking"' in result.err and "preflight log" in result.err
    assert calls == [(output, cache, True, True)]
    assert project.read_bytes() == original
    assert not output.exists() and not cache.exists()
    assert signal.getsignal(signal.SIGINT) == previous


def test_validate_text_labels_planned_outputs_and_defaults_to_no_overwrite(project, capsys, monkeypatch):
    original = project.read_bytes()
    output = Path(load_project(project).output_folder)
    def validate(model, sequences, directory, runner, cache, **kwargs):
        assert directory == output and kwargs["overwrite"] is False and kwargs["validate_only"] is True
        return RenderResult(planned=(output / "future.mp4",), message="Validation passed.")
    monkeypatch.setattr(cli, "render_project", validate)
    assert cli.main(["validate", str(project)]) == 0
    assert capsys.readouterr().out == f"Validation passed.\nPlanned: {output / 'future.mp4'}\n"
    assert project.read_bytes() == original


def test_validate_command_loads_without_display(project):
    code = """import sys
sys.modules['gi'] = None
from timelapse_maker import cli
from timelapse_maker.rendering import RenderResult
def validate(*args, **kwargs):
    assert kwargs['validate_only'] is True
    return RenderResult(message='Validation passed.')
cli.render_project = validate
raise SystemExit(cli.main(['validate', sys.argv[1], '--json']))
"""
    result = subprocess.run([sys.executable, "-c", code, str(project)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["success"] is True
