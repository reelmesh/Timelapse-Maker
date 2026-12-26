"""Metadata-only source recovery checks; no decoders or original photos."""
from concurrent.futures import CancelledError
from dataclasses import asdict, replace
import json
from pathlib import Path
import shutil

import pytest

from timelapse_maker.engine import find_sequences
from timelapse_maker.operations import missing_source_paths, scan_project
from timelapse_maker.project import Crop, Project, ProjectHistory, SequenceRef, SourceIdentity, Timing, load_project, save_project
from timelapse_maker.relink import apply_relink, capture_sources, review_relink
import timelapse_maker.relink as relink
from timelapse_maker.project import PROJECT_VERSION


@pytest.fixture
def recorded(tmp_path):
    old = tmp_path / 'old'; old.mkdir()
    for prefix in ('A', 'B'):
        for index in range(5):
            (old / f'{prefix}{index:03d}.png').write_bytes((prefix + str(index)).encode() * (index + 1))
    sequences = find_sequences(old)
    a, b = map(SequenceRef.of, sequences)
    base = Project(str(old), str(old), selected_sequences=(b, a), active_sequence=a,
                   crops=((a, Crop(True, 1, 2, 10, 12)),),
                   timings=((a, Timing(trim_start=1, trim_end=3, hold_seconds=2)),), combine_sequences=True)
    return capture_sources(base, sequences), old


def moved_copy(project, old, tmp_path, name='new'):
    new = tmp_path / name
    shutil.copytree(old, new)
    return new, review_relink(project, str(old), str(new))


def test_capture_only_hashes_three_samples_once_and_keeps_original_baseline(tmp_path, monkeypatch):
    folder = tmp_path / 'photos'; folder.mkdir()
    for index in range(9):
        (folder / f'A{index:03}.png').write_bytes(bytes((index,)) * 10)
    seq, = find_sequences(folder)
    calls=[]
    original = relink._digest
    def digest(path, *args):
        calls.append(path.name)
        return original(path, *args)
    monkeypatch.setattr(relink, '_digest', digest)
    project = capture_sources(Project(), [seq])
    assert calls == ['A000.png', 'A004.png', 'A008.png']
    assert len(project.clips[0].source.frames) == 9
    (folder / 'A000.png').write_bytes(b'changed')
    assert capture_sources(project, [seq]) == project
    assert len(calls) == 3


def test_verified_move_preserves_edits_ids_order_history_and_output(recorded, tmp_path):
    project, old = recorded
    new, report = moved_copy(project, old, tmp_path)
    assert all(row['status'] == 'complete' for row in report['clips'])
    before = {p.name:p.read_bytes() for p in new.iterdir()}
    choices={clip.id:str(new) for clip in project.clips}
    recovered = apply_relink(project, report, choices)
    assert recovered.input_folder == str(new) and recovered.output_folder == str(old)
    assert recovered.combine_sequences and tuple(ref.prefix for ref in recovered.selected_sequences) == ('B', 'A')
    assert [clip.id for clip in recovered.clips] == [clip.id for clip in project.clips]
    for original, replaced in zip(project.clips,recovered.clips):
        assert original.source == replaced.source
        assert project.settings_for(original.reference) == recovered.settings_for(replaced.reference)
    history=ProjectHistory(project);history.commit(recovered)
    assert history.undo() == project and history.redo() == recovered
    path=tmp_path/'recovered.tlmaker';save_project(recovered,path)
    assert load_project(path) == recovered
    assert {p.name:p.read_bytes() for p in new.iterdir()} == before


@pytest.mark.parametrize("partial", [False, True], ids=["single", "partial"])
def test_relink_keeps_markers_on_the_same_clip_after_undo_and_reopen(recorded, tmp_path, partial):
    project, old = recorded
    b, a = project.selected_sequences
    project = project.with_markers(b, (0, 4))
    if partial:
        project = project.with_markers(a, (1, 3))
    else:
        # A single recorded clip should still be a single clip after the move.
        project = Project(str(old), selected_sequences=(b,), active_sequence=b,
                          clips=tuple(clip for clip in project.clips if clip.reference == b),
                          markers=project.markers)
    new = tmp_path / "moved"
    old.rename(new)
    report = review_relink(project, str(old), str(new))
    moved_id = next(clip.id for clip in project.clips if clip.reference == b)
    recovered = apply_relink(project, report, {moved_id: str(new)})

    history = ProjectHistory(project)
    history.commit(recovered)
    assert history.undo() == project
    assert history.redo() == recovered
    path = tmp_path / "marked.tlmaker"
    save_project(history.current, path)
    reopened = load_project(path)
    moved = replace(b, directory=str(new))
    assert reopened.selected_sequences == ((moved, a) if partial else (moved,))
    expected = {moved: (0, 4)}
    if partial:
        expected[a] = (1, 3)
    assert dict(reopened.markers) == expected
    assert [clip.id for clip in reopened.clips] == [clip.id for clip in project.clips]
    assert missing_source_paths(reopened, scan_project(reopened)) == ([str(old)] if partial else [])


def test_partial_review_can_restore_only_complete_clips(recorded, tmp_path):
    project, old = recorded
    new, _ = moved_copy(project, old, tmp_path)
    (new/'A002.png').unlink()
    report=review_relink(project,str(old),str(new))
    by_prefix={row['reference']['prefix']:row for row in report['clips']}
    assert by_prefix['A']['status']=='partial' and by_prefix['B']['status']=='complete'
    assert by_prefix['A']['candidates'][0]['missing']==['A002.png']
    b=by_prefix['B']['clip_id']
    recovered=apply_relink(project,report,{b:str(new)})
    assert recovered.input_folder==str(old)
    assert next(clip.reference.directory for clip in recovered.clips if clip.id==b)==str(new)
    a=by_prefix['A']['clip_id']
    with pytest.raises(ValueError,match='complete verified'):
        apply_relink(project,report,{b:str(new),a:str(new)})
    assert project.clips[0].reference.directory==str(old)


@pytest.mark.parametrize('damage',['size','hash','extra'])
def test_wrong_candidate_is_partial_and_cannot_apply(recorded,tmp_path,damage):
    project,old=recorded
    new,_=moved_copy(project,old,tmp_path)
    if damage=='size':(new/'A001.png').write_bytes(b'bad size')
    elif damage=='hash':(new/'A002.png').write_bytes(b'X'*6)
    else:(new/'A005.png').write_bytes(b'extra')
    report=review_relink(project,str(old),str(new))
    row=next(row for row in report['clips'] if row['reference']['prefix']=='A')
    assert row['status']=='partial'
    assert row['candidates'][0][{'size':'mismatched','hash':'sample_mismatch','extra':'extra'}[damage]]
    with pytest.raises(ValueError,match='complete verified'):
        apply_relink(project,report,{row['clip_id']:str(new)})


def test_ambiguous_copies_require_explicit_candidate_and_scope_is_shallow(recorded,tmp_path):
    project,old=recorded
    new=tmp_path/'new';new.mkdir()
    for name in ('one','two'):shutil.copytree(old,new/name)
    shutil.copytree(old,new/'unrelated'/'deeper')
    report=review_relink(project,str(old),str(new))
    assert all(row['status']=='ambiguous' and len(row['candidates'])==2 for row in report['clips'])
    chosen={clip.id:str(new/'two') for clip in project.clips}
    recovered=apply_relink(project,report,chosen)
    assert all(clip.reference.directory==str(new/'two') for clip in recovered.clips)
    assert recovered.input_folder == str(new/'two')
    path = tmp_path/'recovered.tlmaker'; save_project(recovered,path)
    from timelapse_maker.operations import ProjectSession, scan_project
    reopened = ProjectSession(load_project(path)); reopened.set_catalog(scan_project(reopened.current))
    assert reopened.current == recovered and len(reopened.sequences) == 2


@pytest.mark.parametrize('change',['edit','file','new_copy'])
def test_apply_rejects_stale_review_before_mutation(recorded,tmp_path,change):
    project,old=recorded
    new,report=moved_copy(project,old,tmp_path)
    if change=='edit':project=replace(project,combine_sequences=False)
    elif change=='file':(new/'A001.png').write_bytes(b'Z'*4)  # Unsampled, same size, new stat signature.
    else:shutil.copytree(new,tmp_path/'duplicate');shutil.move(str(tmp_path/'duplicate'),str(new/'duplicate'))
    with pytest.raises(ValueError,match='stale'):
        apply_relink(project,report,{clip.id:str(new) for clip in project.clips})


@pytest.mark.parametrize('alias', [False, True])
def test_apply_refuses_unknown_choices_and_clip_merges(recorded,tmp_path,alias):
    project,old=recorded
    new,_=moved_copy(project,old,tmp_path)
    original=project.clips[0]
    folder = new
    if alias:
        folder = tmp_path / 'already-present'
        folder.symlink_to(new, target_is_directory=True)
    existing=replace(original,id='00000000-0000-0000-0000-000000000001',reference=replace(original.reference,directory=str(folder)))
    project=replace(project,clips=project.clips+(existing,))
    report=review_relink(project,str(old),str(new))
    with pytest.raises(ValueError,match='merge'):
        apply_relink(project,report,{original.id:str(new)})
    with pytest.raises(ValueError,match='complete verified'):
        apply_relink(project,report,{'unknown':str(new)})


def test_subtree_recovery_keeps_relative_clip_folders(recorded,tmp_path):
    project,old=recorded
    container=tmp_path/'container';container.mkdir();new=container/'old';shutil.copytree(old,new)
    report=review_relink(project,str(tmp_path),str(container))
    restored=apply_relink(project,report,{clip.id:str(new) for clip in project.clips})
    assert all(clip.reference.directory==str(new) for clip in restored.clips)
    assert restored.input_folder == str(new)


@pytest.mark.parametrize('layout', ['preserved', 'renamed', 'split', 'rejected-complete',
                                  'rejected-partial', 'rejected-in-chosen-folder'])
def test_recovery_root_follows_consistent_chosen_layout_or_registered_folders(tmp_path, layout):
    from timelapse_maker.operations import ProjectSession, missing_source_paths, scan_project
    old = tmp_path/'old'; old.mkdir()
    sequences = []
    for name, prefix in (('day-one', 'A'), ('day-two', 'B')):
        folder = old/name; folder.mkdir()
        for index in range(3): (folder/f'{prefix}{index:03}.png').write_bytes(bytes([index]) * 4)
        sequences.extend(find_sequences(folder))
    refs = tuple(map(SequenceRef.of, sequences))
    project = capture_sources(Project(input_folder=str(old), selected_sequences=refs, active_sequence=refs[0]), sequences)
    new = tmp_path/'new'; new.mkdir()
    choices = {}
    for index, clip in enumerate(project.clips):
        source = Path(clip.reference.directory)
        destination = new/f'copy-{index}' if layout in {'renamed', 'split'} else new/source.name
        shutil.copytree(source, destination)
        choices[clip.id] = str(destination)
    if layout == 'split':
        # Clips formerly sharing one source root now live in independently chosen directories.
        project = replace(project, input_folder=str(Path(project.clips[0].reference.directory)))
        second = replace(project.clips[1], reference=replace(project.clips[1].reference, directory=project.input_folder))
        shutil.copy2(old/'day-two'/'B000.png', old/'day-one'/'B000.png')
        shutil.copy2(old/'day-two'/'B001.png', old/'day-one'/'B001.png')
        shutil.copy2(old/'day-two'/'B002.png', old/'day-one'/'B002.png')
        project = replace(project, clips=(project.clips[0], second), selected_sequences=(project.clips[0].reference, second.reference))
    if layout.startswith('rejected-'):
        duplicate = new/'day-two' if layout == 'rejected-in-chosen-folder' else new/'duplicate'
        duplicate.mkdir(exist_ok=True)
        for frame in sequences[0].frames: shutil.copy2(frame, duplicate/frame.name)
        if layout == 'rejected-partial': (duplicate/sequences[0].frames[-1].name).unlink()
    report = review_relink(project, str(old), str(new))
    recovered = apply_relink(project, report, choices)
    assert recovered.input_folder == (str(new) if layout == 'preserved' else '')
    shutil.rmtree(old)
    reopened = ProjectSession(recovered); reopened.set_catalog(scan_project(recovered))
    assert reopened.current == recovered and len(reopened.sequences) == 2
    assert missing_source_paths(recovered, reopened.sequences) == []


@pytest.mark.parametrize('legacy_candidate', [False, True])
def test_recovery_updates_input_root_while_external_sibling_stays_offline(tmp_path, legacy_candidate):
    from timelapse_maker.operations import ProjectSession, missing_source_paths, scan_project
    old = tmp_path/'old'; old.mkdir()
    sequences = []
    for folder, prefix in (('photos', 'A'), ('external', 'B')):
        source = old/folder; source.mkdir()
        for index in range(3): (source/f'{prefix}{index:03}.png').write_bytes(bytes([index]) * 4)
        sequences.extend(find_sequences(source))
    a, b = map(SequenceRef.of, sequences)
    project = capture_sources(Project(input_folder=a.directory, selected_sequences=(a, b)), sequences)
    new = tmp_path/'new'; new.mkdir()
    chosen = new/'chosen'; shutil.copytree(old/'photos', chosen)
    if legacy_candidate:
        project = replace(project, clips=(project.clips[0], replace(project.clips[1], source=None)))
        shutil.copy2(old/'external'/'B000.png', chosen/'B000.png')
    report = review_relink(project, str(old), str(new))
    recovered = apply_relink(project, report, {project.clips[0].id: str(chosen)})
    assert recovered.input_folder == ('' if legacy_candidate else str(chosen))
    shutil.rmtree(old)
    reopened = ProjectSession(recovered); reopened.set_catalog(scan_project(recovered))
    assert reopened.current == recovered and len(reopened.sequences) == 1
    assert missing_source_paths(recovered, reopened.sequences) == [b.directory]


def test_inferred_root_never_escapes_explicit_replacement_search_folder(tmp_path):
    from timelapse_maker.operations import ProjectSession, scan_project
    old = tmp_path/'old'; source = old/'day-one'; source.mkdir(parents=True)
    for index in range(3): (source/f'A{index:03}.png').write_bytes(bytes([index]) * 4)
    sequence, = find_sequences(source)
    ref = SequenceRef.of(sequence)
    project = capture_sources(Project(input_folder=str(old), selected_sequences=(ref,)), [sequence])
    chosen = tmp_path/'day-one'; shutil.copytree(source, chosen)
    unrelated = tmp_path/'unrelated'; unrelated.mkdir(); (unrelated/'B001.png').write_bytes(b'unrelated')
    report = review_relink(project, str(old), str(chosen))
    recovered = apply_relink(project, report, {project.clips[0].id: str(chosen)})
    assert recovered.input_folder == ''
    reopened = ProjectSession(recovered); reopened.set_catalog(scan_project(recovered))
    assert reopened.current == recovered and len(reopened.sequences) == 1


def test_legacy_without_baseline_is_unverified_not_silently_accepted(recorded,tmp_path):
    project,old=recorded
    legacy=replace(project,clips=tuple(replace(clip,source=None) for clip in project.clips))
    new,report=moved_copy(legacy,old,tmp_path)
    assert all(row['status']=='unverified' for row in report['clips'])
    with pytest.raises(ValueError,match='complete verified'):
        apply_relink(legacy,report,{legacy.clips[0].id:str(new)})


def test_scope_checks_precede_symlink_file_reads_and_cancel_is_atomic(recorded,tmp_path):
    from timelapse_maker.access import FileScope
    project,old=recorded
    new,report=moved_copy(project,old,tmp_path)
    scope=FileScope([], [new])
    (new/'A000.png').unlink();(new/'A000.png').symlink_to(old/'A000.png')
    with pytest.raises(PermissionError):review_relink(project,str(old),str(new),check_path=scope.read)
    with pytest.raises(CancelledError):review_relink(project,str(old),str(new),cancelled=lambda:True)
    with pytest.raises(CancelledError):apply_relink(project,report,{project.clips[0].id:str(new)},cancelled=lambda:True)


def test_version_eight_preserves_identity_and_requires_new_baseline(recorded,tmp_path):
    project,_=recorded
    path=tmp_path/'legacy.tlmaker';save_project(project,path)
    data=json.loads(path.read_text());data['version']=8
    for clip in data['clips']:clip.pop('source')
    text=json.dumps(data);path.write_text(text)
    migrated=load_project(path)
    assert path.read_text()==text
    assert [(clip.id,clip.reference) for clip in migrated.clips]==[(clip.id,clip.reference) for clip in project.clips]
    assert all(clip.source is None for clip in migrated.clips)
    saved=tmp_path/'new.tlmaker';save_project(migrated,saved)
    assert json.loads(saved.read_text())['version']==PROJECT_VERSION and load_project(saved)==migrated


@pytest.mark.parametrize('damage',['path','size','duplicate','hash','missing_sample','wrong_reference','huge_digits','prefix_path','long_name'])
def test_malformed_source_identity_is_rejected(recorded,tmp_path,damage):
    project,_=recorded
    path=tmp_path/'bad.tlmaker';save_project(project,path)
    data=json.loads(path.read_text());source=data['clips'][0]['source']
    if damage=='path':source['frames'][0][0]='../escape.png'
    elif damage=='size':source['frames'][0][1]=True
    elif damage=='duplicate':source['frames'][1]=source['frames'][0]
    elif damage=='hash':source['samples'][0][1]='X'*64
    elif damage=='missing_sample':source['samples'].pop()
    elif damage=='huge_digits':data['clips'][0]['reference']['digits']=10**9
    elif damage=='prefix_path':data['clips'][0]['reference']['prefix']='../escape'
    elif damage=='long_name':data['clips'][0]['reference']['prefix']='é'*128
    else:data['clips'][0]['reference']['prefix']='wrong'
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):load_project(path)
