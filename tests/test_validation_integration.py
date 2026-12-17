"""Native preflight acceptance; run only under the documented resource guards."""
import json
import os
from dataclasses import replace

import pytest

from timelapse_maker import cli
from timelapse_maker.deflicker import ExposureSession
from timelapse_maker.project import save_project
from timelapse_maker.rendering import planned_outputs
from test_native import native_binary
from test_combined import clips, project_for

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires guarded native environment')


@pytest.mark.parametrize('combined', [False, True])
def test_cli_validation_preflights_without_analysis_or_publication(clips, tmp_path, monkeypatch, capsys, combined):
    project = replace(project_for(clips, deflicker=True), combine_sequences=combined,
                      output_folder=str(tmp_path / 'output'))
    path = tmp_path / 'project.tlmaker'
    save_project(project, path)
    before = path.read_bytes()
    sources = {frame: frame.read_bytes() for seq in clips for frame in seq.frames}
    monkeypatch.setattr(ExposureSession, 'prepare', lambda *_: pytest.fail('Validation analyzed brightness'))
    args = ['validate', str(path), '--cache-dir', str(tmp_path / 'cache'), '--json']
    assert cli.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    outputs = planned_outputs(project, clips, project.output_folder)
    assert report['planned'] == [str(output) for output in outputs]
    assert report['success'] and not report['completed'] and not report['cancelled']
    assert 'Deflicker analysis and reference-area bounds' in report['unchecked']
    assert all(not output.exists() for output in outputs)
    for output in outputs:
        output.write_bytes(b'previous export')
    assert cli.main(args) == 1
    assert 'overwrite' in json.loads(capsys.readouterr().out)['message']
    assert cli.main([*args, '--overwrite']) == 0
    assert not json.loads(capsys.readouterr().out)['completed']
    assert all(output.read_bytes() == b'previous export' for output in outputs)
    assert path.read_bytes() == before
    assert all(frame.read_bytes() == data for frame, data in sources.items())
    assert not list(tmp_path.rglob('.ptm-job-*')) and not list(tmp_path.rglob('combined-*'))


def test_combined_validation_rejects_canvas_mismatch_before_publication(clips, tmp_path, capsys):
    project = project_for(clips)
    project = replace(project, crops=project.crops[:1], output_folder=str(tmp_path))
    path = tmp_path / 'mismatch.tlmaker'
    save_project(project, path)
    output, = planned_outputs(project, clips, tmp_path)
    output.write_bytes(b'previous master')
    assert cli.main(['validate', str(path), '--overwrite', '--cache-dir', str(tmp_path / 'cache'), '--json']) == 1
    report = json.loads(capsys.readouterr().out)
    assert not report['success'] and not report['completed']
    assert report['planned'] == [str(output)]
    assert output.read_bytes() == b'previous master'
    assert not list(tmp_path.rglob('.ptm-job-*')) and not list(tmp_path.rglob('combined-*'))
