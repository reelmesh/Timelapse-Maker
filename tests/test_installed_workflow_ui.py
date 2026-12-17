"""Installed UI-candidate identity; run only in the guarded installed queue."""
import hashlib
import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_INSTALLED_CHECK'), reason='installed qualification only')


def test_installed_workflow_files_match_reviewed_source():
    import timelapse_maker.app as app
    package = Path(app.__file__).resolve().parent
    assert package.is_relative_to('/app/')
    record = Path(os.environ.get('PTM_UI_EVIDENCE', Path(__file__).resolve().parents[1] / 'benchmarks/engine/workflow-ui-validation-2026-12-01.json'))
    hashes = json.loads(record.read_text())['source_sha256']
    assert hashes
    for name, expected in hashes.items():
        assert hashlib.sha256((package / name).read_bytes()).hexdigest() == expected, name
    renderer = json.loads(record.read_text()).get('renderer_sha256')
    if renderer:
        assert hashlib.sha256(Path('/app/bin/timelapse-render').read_bytes()).hexdigest() == renderer
