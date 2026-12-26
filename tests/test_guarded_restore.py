"""GTK recovery boundaries with real project files and a controlled file picker."""
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from timelapse_maker import _storage, app
from timelapse_maker.operations import ProjectFile, ProjectSession
from timelapse_maker.project import load_project
from timelapse_maker.versions import VersionLimits, list_versions, store_version
from test_m3_viewer import until
from test_relink_ui import settle, window_for_test
from test_workspace import wait_io


pytestmark = pytest.mark.skipif(app.Gdk.Display.get_default() is None, reason="requires guarded Wayland")


class Picker:
    """Keep the request pending until the test supplies a choice, including GTK dismissal."""
    action = None

    def set_initial_name(self, name):
        self.initial_name = name

    def save(self, parent, cancellable, callback, *args):
        self.action, self.callback, self.args = "save", callback, args

    def open(self, parent, cancellable, callback, *args):
        self.action, self.callback, self.args = "open", callback, args

    def reply(self, path):
        self.action = None
        self.callback(self, path, *self.args)

    def save_finish(self, path):
        if path is None:
            error = app.Gtk.DialogError
            raise app.GLib.Error.new_literal(error.quark(), "Dismissed", int(error.DISMISSED))
        return app.Gio.File.new_for_path(str(path))

    open_finish = save_finish


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    w = window_for_test(full=True)
    try:
        monkeypatch.setattr(w.versions, "limits", VersionLimits)
        original = tmp_path / "original.tlmaker"
        project = replace(w._project_from_ui(), notes="Intentional save")
        ProjectFile(original).save(project, limits=VersionLimits())
        before = original.read_bytes()
        w._request_scan(app._ScanRequest("open", path=original))
        wait_io(w)
        settle()
        assert w.history.current == w.saved_project == w._project_from_ui() == project
        picker = Picker()
        monkeypatch.setattr(app.Gtk, "FileDialog", lambda **kwargs: picker)
        yield w, picker
        assert original.read_bytes() == before
    finally:
        w._stop_background_work()
        w.destroy()
        settle()


def _state(w):
    return (w.history, w.history.revision, w.history.current, w.history.history_snapshot(),
            w._project_file, w._project_file.fingerprint, w.project_path, w.saved_project, w._project_from_ui())


def test_new_template_uses_an_edit_name_and_dismissal_keeps_the_current_project(studio):
    w, picker = studio
    before = _state(w)
    w._restore_project_version(w.history.current, save_as=True, template=lambda *_: pytest.fail("Cancelled"))
    assert picker.initial_name == "original-edit.tlmaker"
    picker.reply(None)
    assert _state(w) == before


@pytest.mark.parametrize("change", ["template", "photo", "unchanged"])
def test_template_checked_after_chooser_before_writing(studio, tmp_path, change):
    w, picker = studio
    before = _state(w)
    proposed = replace(w.history.current, notes="Template applied")
    checked = []

    def review(sequences, cancelled):
        checked.append((sequences, cancelled()))
        if change == "photo":
            raise ValueError("Photo changed during approval.")
        return replace(proposed, notes="Different settings") if change == "template" else proposed

    target = tmp_path / "edit.tlmaker"
    w._restore_project_version(proposed, save_as=True, template=review)
    assert picker.action == "save" and not checked
    picker.reply(target)
    wait_io(w)
    assert checked == [((), False)]
    if change == "unchanged":
        assert w.history.current == load_project(target) == proposed
    else:
        assert not target.exists() and _state(w) == before


@pytest.fixture
def restoring(studio, tmp_path):
    w, picker = studio
    candidate = replace(w.saved_project, notes="Recovered notes", output_folder=str(tmp_path / "handoff"))
    item = store_version(candidate, w.project_path, kind="recovery", limits=VersionLimits(),
                         session=str(uuid4()), base="0" * 64)
    assert item.needs_save_as(w.project_path, w._project_file.fingerprint)
    before = _state(w)
    w._restore_project_version(item.read(), save_as=True, recovery=item)
    assert picker.action == "save" and not w._scan_busy and not w._saving
    assert _state(w) == before
    return w, picker, item


def _refuse(restoring, path):
    w, picker, item = restoring
    before = _state(w)
    picker.reply(path)
    wait_io(w)
    settle()
    assert not w._scan_busy and picker.action is None
    assert _state(w) == before
    assert w.versions._restored is None
    assert item.read().notes == "Recovered notes"


def _intervene(w, reason):
    if reason == "session":
        # Same document and revision, different session.
        previous = w.history
        w.history = ProjectSession(w.saved_project)
        w.history.commit(previous.current)
        assert w.history.revision == previous.revision
    elif reason == "revision":
        # Same project values again, but the edit and undo have advanced the revision.
        w.history.commit(replace(w.history.current, notes="Intervening edit"))
        w.history.undo()
    elif reason == "binding":
        # A document can be rebound without modifying its edit history.
        binding = ProjectFile(w.project_path.with_name("rebound.tlmaker"))
        binding.save(w.saved_project)
        w._project_file, w.project_path = binding, binding.path


@pytest.mark.parametrize("reason", ["cancel", "session", "revision", "binding"])
def test_dismissed_or_obsolete_restore_cannot_write_or_rebind(restoring, tmp_path, reason):
    w, _, _ = restoring
    copy = tmp_path / "copy.tlmaker"
    _intervene(w, reason)
    _refuse(restoring, None if reason == "cancel" else copy)
    assert not copy.exists()


@pytest.mark.parametrize("occupied", ["original", "other", "symlink", "dangling"])
def test_restore_never_overwrites_or_follows_an_occupied_destination(restoring, tmp_path, occupied):
    w, _, _ = restoring
    path = w.project_path if occupied == "original" else tmp_path / "copy.tlmaker"
    missing = tmp_path / "missing.tlmaker"
    if occupied == "other":
        ProjectFile(path).save(replace(w.saved_project, notes="Unrelated project"))
    if occupied in ("symlink", "dangling"):
        path.symlink_to(missing if occupied == "dangling" else w.project_path)
    before = path.readlink() if path.is_symlink() else path.read_bytes()
    _refuse(restoring, path)
    assert (path.readlink() if path.is_symlink() else path.read_bytes()) == before
    assert not missing.exists()


@pytest.mark.parametrize("race", [False, True])
def test_failed_publication_keeps_the_live_project_and_recovery(restoring, tmp_path, monkeypatch, race):
    copy = tmp_path / "copy.tlmaker"
    publish = _storage.publish_file
    staged = []

    def interrupt(temporary, destination, **kwargs):
        if destination == copy:
            staged.append(Path(temporary))
            if not race:
                raise OSError("Simulated interruption before publication")
            copy.write_bytes(b"Another writer won")
        return publish(temporary, destination, **kwargs)

    monkeypatch.setattr(_storage, "publish_file", interrupt)
    _refuse(restoring, copy)
    assert len(staged) == 1 and not staged[0].exists()
    if race:
        assert copy.read_bytes() == b"Another writer won"
    else:
        assert not copy.exists()


def test_restore_binds_the_saved_copy_and_keeps_one_undo_step(restoring, tmp_path):
    w, picker, item = restoring
    original, recovered = w.history.current, item.read()
    copy = tmp_path / "copy.tlmaker"
    picker.reply(copy)
    wait_io(w)
    until(lambda: not item.path.exists())
    assert w.project_path == w._project_file.path == copy
    assert w.saved_project == w.history.current == w._project_from_ui() == recovered
    reopened = ProjectFile(copy)
    assert reopened.load(limits=VersionLimits()) == recovered
    assert reopened.fingerprint == w._project_file.fingerprint
    assert reopened.history[0][-1] == original
    w._undo_project()
    assert w.history.current == w._project_from_ui() == original
    assert w.saved_project == load_project(copy) == recovered
    assert w._project_file.path == copy
    w._redo_project()
    assert w.history.current == w._project_from_ui() == w.saved_project == recovered


def _autosave(w):
    dirty = replace(w.saved_project, notes="Unsaved edits")
    w.history.commit(dirty)
    w.versions.autosave()
    until(lambda: w.versions._pending is None)
    recovery, = [v for v in list_versions(w.project_path, recovery=True) if v.kind == "recovery"]
    assert recovery.read() == dirty
    return recovery


def _discard(w):
    until(lambda: w.get_visible_dialog() is not None)
    prompt = w.get_visible_dialog()
    assert prompt.has_response("discard") and prompt.get_default_response() == "save"
    prompt.emit("response", "discard")
    prompt.force_close()
    settle()


@pytest.mark.parametrize("action", ["open", "save-as", "discard"])
@pytest.mark.parametrize("reason", ["session", "revision"])
def test_old_dialog_cannot_replace_or_discard_a_newer_edit(studio, tmp_path, action, reason):
    w, picker = studio
    other = tmp_path / "unrelated.tlmaker"
    ProjectFile(other).save(replace(w.saved_project, notes="Unrelated project"))
    contents = other.read_bytes()
    proceeded = []
    if action == "discard":
        recovery = _autosave(w)
        w._guard_edits(lambda: proceeded.append(True))
    elif action == "open":
        w._open_project()
        assert picker.action == "open"
    else:
        w._save_as()
        assert picker.action == "save"
    _intervene(w, reason)
    before = _state(w)
    if action == "discard":
        _discard(w)
        assert not proceeded and recovery.read() == w.history.current
    else:
        picker.reply(other)
        wait_io(w)
    assert _state(w) == before
    assert other.read_bytes() == contents


@pytest.mark.parametrize("outcome", ["cancel", "invalid", "opened"])
def test_discard_on_open_retires_recovery_only_after_replacement(studio, tmp_path, outcome):
    w, picker = studio
    recovery = _autosave(w)
    before = _state(w)
    w._open_project()
    _discard(w)
    assert picker.action == "open" and recovery.path.exists()
    other = tmp_path / "another.tlmaker"
    target = replace(w.saved_project, notes="Another project")
    if outcome == "invalid":
        other.write_bytes(b"Invalid project")
    elif outcome == "opened":
        ProjectFile(other).save(target)
    picker.reply(None if outcome == "cancel" else other)
    wait_io(w)
    if outcome == "opened":
        assert w.project_path == w._project_file.path == other
        assert w.history.current == w.saved_project == target
        until(lambda: not recovery.path.exists())
    else:
        settle()
        assert _state(w) == before
        assert recovery.read() == w.history.current
