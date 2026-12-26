"""Run guarded benchmark helpers against the chosen application payload."""
import os
from pathlib import Path
import sys


if os.environ.get('PTM_INSTALLED_CHECK'):
    import timelapse_maker

    # Resolve the package before exposing this checkout's benchmark helpers.
    assert Path(timelapse_maker.__file__).resolve().is_relative_to('/app')
    sys.path.append(str(Path(__file__).resolve().parents[2]))
