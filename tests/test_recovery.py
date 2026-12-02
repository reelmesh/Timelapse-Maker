"""Recovery retains recorded clips when a folder is incomplete or changes."""
from dataclasses import replace
from types import SimpleNamespace
import threading

from timelapse_maker.engine import find_sequences
from timelapse_maker.operations import ProjectSession, missing_source_paths, scan_project
from timelapse_maker.project import Project, SequenceRef
from timelapse_maker.relink import capture_sources


def recorded(tmp_path):
    folder = tmp_path / 'photos'; folder.mkdir()
    for i in range(5):
        (folder / f'A{i:03}.png').write_bytes(bytes([i]) * (i + 1))
    sequence, = find_sequences(folder)
    ref = SequenceRef.of(sequence)
    project = capture_sources(Project(input_folder=str(folder), output_folder=str(tmp_path / 'future-output'),
                                      selected_sequences=(ref,)), [sequence])
    return project, sequence


def test_incomplete_sequence_stays_offline_without_fragment_registration(tmp_path):
    project, sequence = recorded(tmp_path)
    original = scan_project(project)
    assert original == [sequence] and missing_source_paths(project, original) == []
    sequence.frames[2].unlink()
    available = scan_project(project)
    assert available == []
    session = ProjectSession(project); session.set_catalog(available)
    assert session.current == project and session.revision == 0
    assert missing_source_paths(project, available) == [str(sequence.directory)]
    sequence.frames[2].write_bytes(bytes([2]) * 3)
    assert scan_project(project) == [sequence]


def test_changed_size_does_not_bless_new_baseline_or_extend_recorded_clip(tmp_path):
    project, sequence = recorded(tmp_path)
    sequence.frames[-1].write_bytes(b'wrong-size')
    assert scan_project(project) == []
    assert capture_sources(project, find_sequences(sequence.directory)) == project
    sequence.frames[-1].write_bytes(bytes([4]) * 5)
    (sequence.directory / 'A005.png').write_bytes(b'extra')
    assert scan_project(project) == [sequence]


def test_missing_source_root_collapses_children_and_ignores_output(tmp_path):
    project, sequence = recorded(tmp_path)
    moved = tmp_path / 'moved'; sequence.directory.rename(moved)
    assert missing_source_paths(project, []) == [str(sequence.directory)]
    external = replace(project.clips[0].reference, directory=str(tmp_path / 'external'))
    project = project.with_clips([external])
    assert missing_source_paths(project, []) == [str(sequence.directory), str(tmp_path / 'external')]


def test_review_worker_does_not_commit_and_stale_apply_is_refused(tmp_path, monkeypatch):
    import timelapse_maker.app as app
    project, sequence = recorded(tmp_path)
    source = sequence.directory; moved = tmp_path / 'moved'; source.rename(moved)
    callbacks=[]
    monkeypatch.setattr(app.GLib, 'idle_add', lambda *args: callbacks.append(args))
    session=ProjectSession(project)
    window=SimpleNamespace(history=session, _scan_done=lambda *args: None)
    request=app._ScanRequest('relink-review', project=project, review={'old_path':str(source),'new_path':str(moved)}, revision=0)
    app.MainWindow._scan_worker(window, 1, request, threading.Event())
    _, generation, returned, review, error=callbacks.pop()
    assert error is None and review['clips'][0]['status']=='complete'
    assert session.current==project and session.revision==0 and not session.can_undo
    queued,notices=[],[]
    window._request_scan=queued.append;window._toast=notices.append
    session.commit(replace(project,output_folder=str(tmp_path/'later')))
    app.MainWindow._apply_relink_review(window,review,{project.clips[0].id:str(moved)},0)
    assert not queued and 'Project changed' in notices[-1]


def test_gui_relink_does_not_register_unrelated_replacement_sequences(tmp_path, monkeypatch):
    import timelapse_maker.app as app
    from timelapse_maker.relink import review_relink
    project, sequence = recorded(tmp_path)
    source = sequence.directory; moved = tmp_path / 'moved'; source.rename(moved)
    (moved / 'B001.png').write_bytes(b'unrelated image')
    review = review_relink(project, str(source), str(moved))
    callbacks=[]
    monkeypatch.setattr(app.GLib, 'idle_add', lambda *args: callbacks.append(args))
    window=SimpleNamespace(_scan_done=lambda *args: None)
    request=app._ScanRequest('relink', project=project, review=review,
                            choices={project.clips[0].id:str(moved)}, revision=0)
    app.MainWindow._scan_worker(window, 1, request, threading.Event())
    _, _, _, result, error=callbacks.pop()
    assert error is None
    restored, sequences=result[1], result[2]
    assert len(restored.clips)==len(sequences)==1
    assert restored.clips[0].id==project.clips[0].id and sequences[0].prefix=='A'


def test_recorded_scan_checks_cancellation_between_frame_stats(tmp_path, monkeypatch):
    from concurrent.futures import CancelledError
    from pathlib import Path
    import pytest
    from timelapse_maker.operations import _recorded_sequences
    project, sequence = recorded(tmp_path)
    stopped = threading.Event()
    reads = []
    original_stat = Path.stat
    def stat(path, *args, **kwargs):
        if path in sequence.frames:
            reads.append(path)
            stopped.set()
        return original_stat(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'stat', stat)
    with pytest.raises(CancelledError):
        _recorded_sequences(project, [sequence], stopped.is_set)
    assert reads and set(reads) == {sequence.frames[0]}


def test_open_worker_captures_legacy_baseline_without_marking_it_saved(tmp_path, monkeypatch):
    import json
    import timelapse_maker.app as app
    from timelapse_maker.project import save_project
    project, sequence = recorded(tmp_path)
    path = tmp_path / 'legacy.tlmaker'; save_project(project, path)
    data = json.loads(path.read_text()); data['version'] = 8
    for clip in data['clips']: clip.pop('source')
    original = json.dumps(data); path.write_text(original)
    callbacks=[]
    monkeypatch.setattr(app.GLib, 'idle_add', lambda *args: callbacks.append(args))
    window=SimpleNamespace(_scan_done=lambda *args: None)
    app.MainWindow._scan_worker(window,1,app._ScanRequest('open',path=path),threading.Event())
    _, _, _, result, error = callbacks.pop()
    assert error is None and path.read_text() == original
    current, saved = result[1], result[5]
    assert current == project and current != saved
    assert saved.clips[0].source is None and current.clips[0].id == saved.clips[0].id
