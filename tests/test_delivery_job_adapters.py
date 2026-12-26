"""Review gates, scopes, one active delivery and terminal publication semantics."""
import json
from pathlib import Path
import threading
from unittest.mock import Mock

import pytest

from timelapse_maker import photo_export, video_convert
from timelapse_maker.automation import AutomationService
from timelapse_maker.rendering import RenderResult
from test_jobs import finish
from test_project_sources import saved_shoot


@pytest.mark.parametrize('format,mode', [('tiff', 'retained'), ('apng', 'ticks')])
def test_cli_and_scoped_review_use_saved_photo_output(saved_shoot, tmp_path, monkeypatch, capsys, format, mode):
    from timelapse_maker import cli
    from timelapse_maker.operations import apply_edit
    session, _, path = saved_shoot
    apply_edit(session, {'variant': dict(action='duplicate', name='Pictures')})
    apply_edit(session, {'variant': dict(action='configure', kind='photos', format=format, mode=mode)})
    session.save()
    target = tmp_path / 'corrected'

    def check(project, sequences, destination, runner, cache, *, review, validate_only, mode, format, **_):
        assert validate_only and (mode, format) == (review.mode, review.format)
        return RenderResult(planned=review.paths)

    monkeypatch.setattr(photo_export, 'render_photos', check)
    command = ['export-photos', str(path), '--output', str(target), '--validate-only', '--json']
    assert cli.main(command) == 0
    cli_plan = json.loads(capsys.readouterr().out)['photos']
    assert (cli_plan['format'], cli_plan['mode']) == (format, mode)
    server = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        opened = server.project_open(path)
        args = dict(session_id=opened['session_id'], expected_revision=opened['revision'], destination=str(target))
        assert server.photo_export(**args)['review'] == cli_plan
        loop = server.photo_export(**args, format='gif')['review']
        assert loop['format'] == 'gif' and loop['mode'] == 'ticks'
        with pytest.raises(ValueError, match='output ticks'):
            server.photo_export(**args, format='gif', mode='retained')
        assert cli.main(command + ['--format', 'gif']) == 0
        assert json.loads(capsys.readouterr().out)['photos'] == loop
        assert not target.exists()
    finally:
        server.close()


def test_photo_export_requires_fresh_review_and_never_undoes_late_success(saved_shoot, tmp_path, monkeypatch):
    _, _, project = saved_shoot
    server = AutomationService([], [tmp_path], tmp_path / 'cache')
    started = threading.Event()
    release = threading.Event()
    def render(project, sequences, destination, runner, *args, **kwargs):
        assert kwargs['review'].paths == (destination,)
        started.set()
        assert release.wait(5)
        return RenderResult(completed=(destination,))
    monkeypatch.setattr(photo_export, 'render_photos', render)
    try:
        state = server.project_open(project)
        args = dict(session_id=state['session_id'], expected_revision=state['revision'],
                    destination=str(tmp_path / 'corrected'))
        plan = server.photo_export(**args)
        assert plan['review']['count'] == 5
        with pytest.raises(ValueError, match='changed'):
            server.photo_export(**args, mode='retained', token=plan['token'])
        job = server.photo_export(**args, token=plan['token'])
        assert started.wait(3)
        with pytest.raises(ValueError, match='already running'):
            server.photo_export(**args)
        server.job_cancel(job['id'])
        release.set()
        result = finish(server.jobs, job)
        assert result['state'] == 'succeeded' and result['result']['completed'] == [args['destination']]
    finally:
        release.set()
        server.close()


def test_video_convert_never_follows_a_link_and_checks_streams_and_identity_twice(tmp_path, monkeypatch):
    source = tmp_path / 'input.mp4'
    source.write_bytes(b'fake container')
    alias = tmp_path / 'alias.mp4'
    alias.symlink_to(source)
    target = tmp_path / 'numbered'
    server = AutomationService([], [tmp_path], tmp_path / 'cache')
    inspect = Mock(return_value={'version': 1, 'container': 'mp4', 'bytes': source.stat().st_size, 'duration_us': 1000000,
              'streams': [dict(type='video', index=0, codec='h264', decoder_available=True, attached_picture=False,
                               rotation=0, width=320, height=240, avg_rate='24/1', color_transfer='bt709', frames=24)]})
    monkeypatch.setattr(video_convert, 'inspect_video', inspect)
    converted = Mock(return_value=RenderResult(completed=(target,)))
    monkeypatch.setattr(video_convert, 'convert_video', converted)
    try:
        with pytest.raises(ValueError, match='links'):
            server.video_convert(alias, target)
        with pytest.raises(PermissionError):
            server.video_convert(source, tmp_path.parent / 'unapproved')
        inspect.assert_not_called()
        plan = server.video_convert(source, target)
        assert plan['planned'] == [str(target)]
        converted.assert_not_called()
        source.write_bytes(b'changed source video')
        with pytest.raises(ValueError, match='changed'):
            server.video_convert(source, target, token=plan['token'])
        plan = server.video_convert(source, target)
        job = server.video_convert(source, target, token=plan['token'])
        result = finish(server.jobs, job)
        assert result['state'] == 'succeeded' and result['result']['completed'] == [str(target)]
        converted.assert_called_once()
    finally:
        server.close()
