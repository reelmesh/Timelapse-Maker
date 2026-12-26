"""Adapters share video inspection and enforce the automation file scope."""
import json
from unittest.mock import Mock

import pytest

from timelapse_maker import video_inspect
from timelapse_maker.automation import AutomationService
from timelapse_maker.cli import main
from timelapse_maker.mcp_server import argument_models


def test_inspection_is_project_independent_and_scoped(tmp_path, monkeypatch, capsys):
    root = tmp_path / 'approved'
    root.mkdir()
    movie = root / 'media.mov'
    movie.touch()
    report = {'version': 1, 'bytes': 1024, 'container': 'mov', 'streams': [], 'verification': None}
    inspect = Mock(return_value=report)
    monkeypatch.setattr(video_inspect, 'inspect_video', inspect)
    assert main(['inspect-video', str(movie), '--json']) == 0
    assert json.loads(capsys.readouterr().out) == report
    service = AutomationService([], [root], root / 'cache')
    try:
        assert service.call('video_inspect', {'path': str(movie)}) == report
        inspect.assert_called_with(movie)
        link = root / 'link.mov'
        link.symlink_to(movie)
        for path in (root, link, root / 'missing.mkv'):
            with pytest.raises(ValueError, match='regular'):
                service.call('video_inspect', {'path': str(path)})
        with pytest.raises(PermissionError):
            service.call('video_inspect', {'path': str(tmp_path / 'outside.mp4')})
        assert inspect.call_count == 2
        assert service.sessions == {}
    finally:
        service.close()


def test_inspection_tool_rejects_non_string_paths():
    pytest.importorskip('pydantic', minversion='2')
    models, _ = argument_models()
    model = models['video_inspect']
    assert model.model_validate({'path': '/clip.mp4'}).path == '/clip.mp4'
    with pytest.raises(ValueError):
        model.model_validate({'path': 42})
