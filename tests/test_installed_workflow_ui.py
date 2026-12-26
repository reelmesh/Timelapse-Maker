"""Installed UI-candidate identity; run only in the guarded installed queue."""
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_INSTALLED_CHECK'), reason='installed qualification only')


def test_installed_workflow_files_match_reviewed_source():
    import timelapse_maker.app as app
    from test_installed_ui_polish import _verify_payload

    package = Path(app.__file__).resolve().parent
    _verify_payload(package)
    root = Path(__file__).resolve().parents[1]
    source = root / 'timelapse_maker'
    icons = {icon.relative_to(source): icon for icon in (source / 'icons').rglob('*.svg')}
    assert Path('icons/play-all.svg') in icons
    assert {icon.relative_to(package) for icon in (package / 'icons').rglob('*.svg')} == icons.keys()
    icons[Path('timelapse-maker-mark.svg')] = root / 'data/branding/timelapse-maker-mark.svg'
    for name, reviewed in icons.items():
        installed = (package / name).resolve(strict=True)
        assert installed.is_relative_to(package) and installed.read_bytes() == reviewed.read_bytes(), name
