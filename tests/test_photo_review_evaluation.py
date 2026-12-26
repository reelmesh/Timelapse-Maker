"""Classifier evidence uses anonymous reduced samples. No photo decoding or writing."""
import json

import pytest

from benchmarks.engine import photo_review_evaluation as evaluate


def test_synthetic_workflow_evidence_distinguishes_misses_and_false_alarms(capsys):
    evaluate.main(['--synthetic'])
    data = json.loads(capsys.readouterr().out)
    assert data['synthetic']
    art, sky, site = data['results']
    assert [row['workflow'] for row in (art, sky, site)] == ['artwork', 'landscape', 'construction']
    assert art['frames'] == 13 and art['expected'] == 3 and art['matches'] >= 2
    assert art['missed_examples'] in ([], [{'source_index': 7, 'rule': 'shadow'}])
    assert art['false_alarms'] == 0  # permanent paint stays unflagged
    assert sky['expected'] == sky['matches'] == 2 and sky['misses'] == 0
    assert sky['false_alarm_examples'] in ([], [{'source_index': 11, 'rule': 'exposure'}])
    assert site['expected'] == site['matches'] == 4 and site['misses'] == site['false_alarms'] == 0
    assert site['by_rule']['interval']['matches'] == 2


@pytest.fixture
def reports():
    rows = [dict(source_index=1, rule='duplicate', name='personal.png', reason='/private/shot'),
            dict(source_index=1, rule='motion'), dict(source_index=2, rule='colour')]
    report = dict(clip_id='private-id', token='private-token', frames=4, offset=0, finding_count=len(rows),
                  findings=rows, options=dict(workflow='construction', rules=['motion', 'duplicate', 'colour']))
    labels = dict(clip_id='private-id', frames=4, workflow='construction', rules={'duplicate': [1, 2], 'colour': []})
    return report, labels


def test_scoring_complete_private_review_does_not_repeat_names_tokens_or_unlabelled_rules(
        reports, tmp_path, capsys):
    review, labels = tmp_path / 'review.json', tmp_path / 'labels.json'
    review.write_text(json.dumps(reports[0]))
    labels.write_text(json.dumps(reports[1]))
    evaluate.main(['--review', str(review), '--labels', str(labels)])
    output = capsys.readouterr().out
    assert 'private' not in output and 'personal' not in output and 'motion' not in output
    data = json.loads(output)
    assert not data['synthetic']
    result, = data['results']
    assert result['matches'] == result['misses'] == result['false_alarms'] == 1
    assert result['missed_examples'] == [{'source_index': 2, 'rule': 'duplicate'}]
    assert result['false_alarm_examples'] == [{'source_index': 2, 'rule': 'colour'}]


@pytest.mark.parametrize('change', [
    dict(clip_id='different'), dict(frames=5), dict(workflow='artwork'), dict(token='stale'),
    dict(rules={'interval': []}), dict(rules={'motion': [1, 1]}), dict(rules={'motion': [True]}),
    dict(rules={'motion': [-1]}), dict(rules={'motion': [4]}), dict(rules={}),
])
def test_mismatched_labels_or_unreviewed_rules_are_rejected(reports, change):
    review, labels = reports
    with pytest.raises(ValueError):
        evaluate.score(review, labels | change)


@pytest.mark.parametrize('change', [dict(offset=1), dict(finding_count=4), dict(findings=[])])
def test_partial_results_never_become_silent_misses(reports, change):
    review, labels = reports
    with pytest.raises(ValueError, match='complete'):
        evaluate.score(review | change, labels)
