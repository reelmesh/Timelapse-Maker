"""Labelled synthetic photographs and metadata. No renderer or full-resolution image allocations."""
from concurrent.futures import CancelledError
from dataclasses import asdict, replace
import json

import pytest

from timelapse_maker import cli, operations, review_analysis as analysis
from timelapse_maker.automation import AutomationService
from timelapse_maker.engine import TimingMap, find_sequences
from timelapse_maker.frame_review import ReviewDecision, analyze, candidate, decode_decisions
from timelapse_maker.operations import ProjectSession, apply_edit, import_folder
from timelapse_maker.preferences import DEFAULTS, _validate
from timelapse_maker.project import Project, SequenceRef, load_project
from timelapse_maker.relink import capture_sources
from timelapse_maker.runner import FFmpegRunner
from test_jobs import finish
from test_project_sources import saved_shoot, shoot


@pytest.fixture
def duplicates(saved_shoot):
    session, root, path = saved_shoot
    for name in ('A002.png', 'A004.png'):
        (root / name).write_bytes((root / 'A001.png').read_bytes())
    return session, root, path


def review(session, **options):
    return analyze(session.current, session.sequences, session.current.clips[0].id, runner=FFmpegRunner(),
                   **{'rules': ['duplicate'], 'preferences': {}, **options})


def decide(session, report, *choices, **options):
    project = candidate(session.current, session.sequences, report, choices, **options)
    session.commit(project)
    return session.current


def test_decisions_cover_one_undo_redo_serialization_duplicate_and_replacement(duplicates, tmp_path):
    session, root, path = duplicates
    initial = session.current
    report = review(session)
    assert [(row.source_index, row.match_index, row.confidence) for row in report.findings] == [(1, 0, 1.), (3, 0, 1.)]
    assert report.summary()['findings'][0]['following'] == 'A003.png'
    before = {item.name: item.read_bytes() for item in root.iterdir()}
    edited = decide(session, report, {'source_index': 1, 'action': 'keep', 'note': 'Intentional hold'},
                    {'source_index': 3, 'action': 'exclude'}, features=['lock', 'reference'])
    ref = initial.active_sequence
    settings = edited.settings_for(ref)
    assert settings.stabilize_enabled and settings.trim_cuts == ((3, 4),)
    assert TimingMap(settings, 5).trimmed_count == 4
    assert len(edited.review_decisions) == 2
    assert session.undo() == initial and session.redo() == edited
    session.save()
    assert load_project(path) == edited
    duplicated = apply_edit(session, {'duplicate_edit': 1})
    assert len(duplicated.review_decisions) == 4
    assert {item.clip_id for item in duplicated.review_decisions} == {item.id for item in duplicated.clips}
    assert decide(session, review(session), {'source_index': 3, 'action': 'restore'}).settings_for(ref).trim_cuts == ()
    assert {item.name: item.read_bytes() for item in root.iterdir()} == before
    replacement = shoot(tmp_path / 'replacement')
    fresh, _ = import_folder(session.current, replacement.directory, replace_existing=True)
    assert not fresh.review_decisions


def test_exclusion_restore_preserve_transform_and_adjacent_cuts(duplicates):
    session, _, _ = duplicates
    apply_edit(session, {'clip': 1, 'transform': {'transform_enabled': True,
        'transform_pieces': [[0, .1, 0., 1., 1., 0., False, False, False]]}})
    edit = decide(session, review(session), {'source_index': 1, 'action': 'exclude'},
                  {'source_index': 3, 'action': 'exclude'})
    assert [row[0] for row in edit.settings_for(edit.active_sequence).transform_pieces] == [0, 1, 2]
    restored = decide(session, review(session), {'source_index': 1, 'action': 'restore'})
    settings = restored.settings_for(restored.active_sequence)
    assert settings.trim_cuts == ((3, 4),)
    assert TimingMap(settings, 5).trimmed_count == 4


def test_report_suggest_and_selected_automatic_rules_do_not_hide_manual_holds(duplicates):
    session, _, _ = duplicates
    baseline = session.current
    assert DEFAULTS['review-policy'] == 'suggest' == review(session).options.policy
    with pytest.raises(ValueError, match='Report-only'):
        decide(session, review(session, policy='report'), {'source_index': 3, 'action': 'mark'})
    with pytest.raises(ValueError, match='automatic mode'):
        decide(session, review(session), automatic=True)
    with pytest.raises(ValueError, match='chosen rules'):
        decide(session, review(session, policy='automatic', automatic_rules=[]), automatic=True)
    unselected = review(session, policy='automatic', automatic_rules=['blur'])
    assert decide(session, unselected, automatic=True) == baseline and not session.can_undo
    default_auto = review(session, policy='automatic', automatic_rules=['duplicate'])
    marked = decide(session, default_auto, automatic=True)
    assert marked.markers_for(marked.active_sequence) == (1, 3, 4)
    assert not marked.settings_for(marked.active_sequence).trim_cuts
    session.undo()
    confirmed = review(session, policy='automatic', automatic_rules=['duplicate'], exclude_duplicates=True)
    trimmed = decide(session, confirmed, automatic=True)
    assert trimmed.settings_for(trimmed.active_sequence).trim_cuts == ((3, 4),)
    assert decide(session, review(session, policy='automatic', automatic_rules=['duplicate']), automatic=True) == trimmed
    with pytest.raises(ValueError):
        _validate({'review-automatic-rules': 'duplicate,duplicate'})
    with pytest.raises(ValueError):
        _validate({'review-policy': 'always'})


@pytest.mark.parametrize(('kind', 'mode', 'proxy', 'action'), [
    ('video', 'ticks', False, 'mark'),
    ('video', 'ticks', True, 'mark'),
    ('photos', 'ticks', False, 'mark'),
    ('photos', 'retained', False, 'exclude'),
])
def test_automatic_cuts_preserve_the_end_hold_of_inactive_outputs(saved_shoot, kind, mode, proxy, action):
    from timelapse_maker.variants import edit_variant, select

    session, root, _ = saved_shoot
    (root / 'A002.png').write_bytes((root / 'A001.png').read_bytes())
    ref = session.current.active_sequence
    project = session.current.with_markers(ref, ())
    project = replace(project, settings=replace(project.settings, hold_seconds=2))
    project = edit_variant(project, dict(action='duplicate', name='Alternate'))
    alternate = project.active_variant
    project = replace(project, settings=replace(project.settings, output_fps=12))
    project = edit_variant(project, dict(action='configure', kind=kind, mode=mode))
    project = select(project, 'master')
    if proxy:
        project = edit_variant(project, dict(action='proxy', name='Preview'))
    session.commit(project)

    # Removing photo 2 preserves the final tick at 24 fps, but changes it at 12 fps.
    report = review(session, workflow='landscape', policy='automatic', automatic_rules=['duplicate'],
                    exclude_duplicates=True)
    edited = decide(session, report, automatic=True)
    assert edited.active_variant == project.active_variant
    assert edited.review_decisions[0].action == action
    assert edited.markers_for(ref) == ((1,) if action == 'mark' else ())
    assert edited.settings_for(ref).trim_cuts == (() if action == 'mark' else ((1, 2),))
    for output in ('master', alternate) if mode == 'ticks' else ('master',):
        clock = TimingMap(select(edited, output).settings_for(ref), 5)
        assert clock.hold_frames and clock.source_index(clock.output_frames - 1) == 4
    assert session.undo() == project


@pytest.mark.parametrize('manual', [
    dict(gap_repairs=((2, 'next', 3, 3),)), dict(stabilize_reference=3),
    dict(ramp_nodes=((3, .2),)), dict(color_drift_reference=3),
])
def test_automatic_cuts_protect_manual_corrections_and_repair_neighbours(duplicates, manual):
    session, _, _ = duplicates
    initial = replace(session.current, settings=replace(session.current.settings, **manual))
    session.commit(initial)
    report = review(session, policy='automatic', automatic_rules=['duplicate'], exclude_duplicates=True)
    edited = decide(session, report, automatic=True)
    ref = initial.active_sequence
    assert edited.settings_for(ref) == initial.settings_for(ref)
    assert edited.markers_for(ref) == (1, 3, 4)
    assert session.undo() == initial


def test_staged_batch_rejects_unregistered_sequences_and_late_photo_changes(duplicates, tmp_path, monkeypatch):
    session, root, _ = duplicates
    report = review(session)
    choice = {'source_index': 3, 'action': 'exclude'}
    with pytest.raises(ValueError, match='sequence list'):
        candidate(session.current, (*session.sequences, shoot(tmp_path / 'other')), report, [choice])
    def edit_and_change_photo(*args, **kwargs):
        project = apply_edit(*args, **kwargs)
        (root / 'A004.png').write_bytes(b'z' * 50)
        return project
    monkeypatch.setattr(operations, 'apply_edit', edit_and_change_photo)
    with pytest.raises(ValueError, match='changed'):
        decide(session, report, choice)
    (root / 'A004.png').unlink()
    with pytest.raises(ValueError, match='A004.png.*relink'):
        decide(session, report, choice)
    assert not session.can_undo and not session.current.review_decisions


def test_refuse_mutated_photos_changed_project_and_malformed_decisions(duplicates):
    session, root, _ = duplicates
    report = review(session)
    session.commit(replace(session.current, notes='changed after review'))
    with pytest.raises(ValueError, match='changed'):
        decide(session, report, {'source_index': 3, 'action': 'exclude'})
    session.undo()
    (root / 'A004.png').write_bytes(b'z' * 50)
    with pytest.raises(ValueError, match='changed'):
        decide(session, report, {'source_index': 3, 'action': 'exclude'})
    assert not session.current.review_decisions
    row = asdict(ReviewDecision(report.clip_id, 0, ('numbering',), 'keep'))
    for malformed in ([row, row], [dict(row, source_index=5)], [dict(row, rules=['unknown'])],
                      [dict(row, action='cut')], [dict(row, source_index=False)], [dict(row, clip_id='unknown')]):
        with pytest.raises(ValueError):
            decode_decisions(malformed, session.current.clips)
    runner = FFmpegRunner()
    runner.cancel()
    with pytest.raises(CancelledError):
        analyze(session.current, session.sequences, report.clip_id, runner=runner, rules=['duplicate'])


def test_numbering_reports_but_never_joins_distinct_takes(tmp_path):
    shoot(tmp_path / 'takes')
    (tmp_path / 'takes/A003.png').unlink()
    left, right = find_sequences(tmp_path / 'takes')
    ref = SequenceRef.of(right)
    project = capture_sources(Project(active_sequence=ref, selected_sequences=(ref,)), [left, right])
    clip = next(item for item in project.clips if item.reference == ref)
    report = analyze(project, [left, right], clip.id, runner=FFmpegRunner(), rules=['numbering'], policy='suggest')
    assert report.findings[0].rule == 'numbering' and '1 missing' in report.findings[0].reason
    assert len(project.clips) == 2


def test_bad_intervals_warn_without_reordering_or_guessing_from_mtime(saved_shoot, monkeypatch):
    session, _, _ = saved_shoot
    times = (0, 1, 2, 20, 10)
    monkeypatch.setattr(analysis, 'inspect_file', lambda path, **_: {
        'captured_at': f'2024:07:08 10:11:{times[int(path.stem[1:]) - 1]:02d}'})
    plan = review(session, workflow='construction', rules=['interval'])
    assert [row.source_index for row in plan.findings] == [3, 4]
    assert plan.warnings and plan.features()[1]['unavailable']
    with pytest.raises(ValueError, match='increasing'):
        decide(session, plan, features=['interval'])
    assert not session.can_undo


def sample(level=160, *, patch=None, point=None, tint=0):
    width, height = 16, 16
    pixels = bytearray()
    for y in range(height):
        for x in range(width):
            value = level if patch is None or x < 4 or x >= 12 or y < 4 or y >= 12 else patch
            if (x, y) == (3, 3) and point is not None:
                value = point
            pixels.extend((value + tint, value, value - tint))
    return analysis.Sample(bytes(pixels), width, height, (4592, 2584))


def test_shadow_trial_only_repairs_transient_neutral_patch_never_a_new_stroke():
    reference = sample()
    shaded = sample(patch=88)
    trial = analysis.shadow_trial(reference, shaded, reference)
    assert trial and trial.rgb != shaded.rgb and trial.rgb[:30] == shaded.rgb[:30]
    assert analysis.shadow_trial(reference, shaded, shaded) is None
    assert analysis.shadow_trial(reference, sample(patch=15), reference) is None
    evidence, _ = analysis._visual([reference, shaded, reference], {'shadow', 'obstruction'}, 'artwork', lambda: False)
    assert [(item.rule, item.source_index) for item in evidence] == [('shadow', 1)]
    stroke, _ = analysis._visual([reference, shaded, shaded], {'shadow', 'obstruction'}, 'artwork', lambda: False)
    assert not stroke


def test_measurements_cache_source_revision_and_explicit_spot_or_curve_suggestions(saved_shoot, monkeypatch, tmp_path):
    session, root, _ = saved_shoot
    calls = []
    def measured(path, *_):
        calls.append(path)
        return sample(level=76 if path.name == 'A003.png' else 160, point=249)
    monkeypatch.setattr(analysis, '_sample', measured)
    settings = dict(root=tmp_path / 'analyses', rules=['exposure', 'hot_pixel'])
    report = review(session, **settings)
    assert {row.rule for row in report.findings} == {'exposure', 'hot_pixel'}
    assert len(calls) == 5 and not session.can_undo
    assert review(session, **settings).token == report.token
    if tuple(settings['root'].glob('*.ptmanalysis')):
        assert len(calls) == 5
    current = decide(session, report, {'source_index': 2, 'action': 'spot', 'rule': 'hot_pixel'})
    assert current.settings_for(current.active_sequence).spots_enabled
    session.undo()
    edited = decide(session, report, {'source_index': 2, 'action': 'keyframe', 'rule': 'exposure'})
    curve = edited.settings_for(edited.active_sequence).ramp_nodes
    assert [row[0] for row in curve] == [1, 2, 3] and curve[1][1] > 0
    before = len(calls)
    (root / 'A002.png').write_bytes(b'v' * 50)
    assert review(session, **settings).token != report.token and len(calls) == before + 5


def test_keyframe_approval_selects_one_correction_and_preserves_surrounding_curve(saved_shoot, monkeypatch, tmp_path):
    session, _, _ = saved_shoot
    initial = replace(session.current, settings=replace(session.current.settings,
                      ramp_enabled=True, ramp_nodes=((0, .2), (4, 1.))))
    session.commit(initial)
    blocked = tmp_path / 'unavailable-cache'
    blocked.write_bytes(b'other data')
    monkeypatch.setattr(analysis, '_sample', lambda path, *_: sample(65, tint=25) if path.name == 'A003.png' else sample())
    report = review(session, rules=['exposure', 'colour'], root=blocked)
    assert blocked.read_bytes() == b'other data'
    assert {(item.rule, item.source_index) for item in report.findings} == {('exposure', 2), ('colour', 2)}
    choice = {'source_index': 2, 'action': 'keyframe'}
    with pytest.raises(ValueError, match='specific review rule'):
        decide(session, report, choice)
    exposure = next(item for item in report.findings if item.rule == 'exposure')
    edited = decide(session, report, dict(choice, rule='exposure'))
    assert edited.review_decisions[0].rules == ('exposure',)
    settings = edited.settings_for(initial.active_sequence)
    assert dict(settings.ramp_nodes) == pytest.approx({0: .2, 1: .4, 2: .6 + exposure.curve[1], 3: .8, 4: 1.})
    assert not settings.color_drift_enabled and not settings.color_drift_nodes
    assert session.undo() == initial


def test_spot_requires_consistent_dimensions_even_between_sampled_positions():
    samples = [sample(point=249)] * 18
    assert list(analysis._spots(samples, lambda: False))
    samples[9] = replace(samples[9], source=(320, 200))
    assert not list(analysis._spots(samples, lambda: False))


def test_landscape_smoothing_preserves_user_effect_order_and_other_settings(saved_shoot):
    session, _, _ = saved_shoot
    initial = replace(session.current, settings=replace(session.current.settings,
                      temporal_effects=(('average', 5, .7), ('median', 3, .5))))
    session.commit(initial)
    report = review(session, workflow='landscape')
    edited = decide(session, report, features=['smooth'])
    assert edited.settings_for(initial.active_sequence) == replace(
        initial.settings_for(initial.active_sequence), temporal_effects=(('average', 3, .35), ('median', 3, .5)))
    assert session.undo() == initial


def test_landscape_preset_keeps_gradual_light_changes_and_uses_approval(saved_shoot, monkeypatch):
    session, _, _ = saved_shoot
    monkeypatch.setattr(analysis, '_sample', lambda path, *_: sample(72 + int(path.stem[1:]) * 12))
    report = review(session, rules=['exposure'], workflow='landscape')
    assert not report.findings and not session.can_undo
    assert report.options.policy == 'suggest'
    updated = decide(session, report, features=['light'])
    settings = updated.settings_for(updated.active_sequence)
    assert settings.deflicker_enabled and settings.deflicker_strength == .45


def test_cli_and_mcp_share_review_token_and_one_step_edit(duplicates, tmp_path, capsys):
    session, _, path = duplicates
    clip_id = session.current.clips[0].id
    args = [str(path), '--clip', clip_id, '--json', '--rule', 'duplicate', '--policy', 'suggest']
    assert cli.main(['review-photos', *args]) == 0
    reviewed = json.loads(capsys.readouterr().out)
    assert reviewed['finding_count'] == 2
    choices = [{'source_index': 3, 'action': 'exclude'}]
    choice_file = tmp_path / 'choices.json'
    choice_file.write_text(json.dumps(choices))
    copy = tmp_path / 'separate.tlmaker'
    assert cli.main(['review-apply', *args, '--token', reviewed['token'], '--choices', str(choice_file),
                     '--save-as', str(copy)]) == 0
    assert json.loads(capsys.readouterr().out)['review_decisions'][0]['source_index'] == 3
    assert load_project(path) != load_project(copy)
    service = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        initial = service.project_open(path)
        params = dict(session_id=initial['session_id'], expected_revision=initial['revision'])
        job = service.review_start(**params, clip_id=clip_id, rules=['duplicate'], policy='suggest')
        result = finish(service.jobs, job)
        assert result['state'] == 'succeeded' and result['result']['token'] == reviewed['token']
        assert service.review_report(**params, token=reviewed['token'], limit=1, offset=1)['findings'][0]['source_index'] == 3
        with pytest.raises(ValueError, match='stale'):
            service.review_apply(**params, token='bad', choices=choices)
        edited = service.review_apply(**params, token=reviewed['token'], choices=choices)
        assert edited['revision'] == initial['revision'] + 1
        assert service.sessions[params['session_id']].current == load_project(copy)
        service.project_history(params['session_id'], edited['revision'], 'undo')
        assert service.sessions[params['session_id']].current == load_project(path)
    finally:
        service.close()
