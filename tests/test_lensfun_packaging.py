"""Source-material reproduction only; no native/media work."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'packaging/extract-lensfun.py'
spec = importlib.util.spec_from_file_location('extract_lensfun', SCRIPT)
recipe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recipe)


def test_pinned_sources_reproduce_shipped_bytes():
    data = ROOT / 'timelapse_maker/data/lensfun'
    original = ROOT / 'packaging/lensfun-source'
    provenance = json.loads((data / 'provenance.json').read_text())
    assert len(provenance['xml_sha256']) == 56
    assert (original / 'provenance.json').read_bytes() == (data / 'provenance.json').read_bytes()
    assert (original / 'LICENSE.txt').read_bytes() == (data / 'LICENSE.txt').read_bytes()
    result = recipe.extract(original / 'xml', provenance)
    assert result == (data / 'distortion.json').read_bytes()
    parsed = json.loads(result)
    assert (len(parsed['cameras']), len(parsed['lenses'])) == (1051, 1533)


def fixture(tmp_path):
    content = b'''<lensdatabase>
      <camera><maker>Maker</maker><model>Camera </model><model lang="en">Alias</model><mount>M</mount><cropfactor>2</cropfactor></camera>
      <lens><maker>Maker</maker><model>Lens </model><mount>M</mount><calibration>
        <distortion model="ptlens" focal="20" a="0.1" b="0.2" c="0.3"/>
        <distortion model="ptlens" focal="21" b="0.2"/>
        <distortion model="unknown" focal="22" k1="1"/>
        <vignetting model="pa" focal="20" k1="1"/>
      </calibration></lens>
      <lens><model>Fish</model><type>fisheye</type><calibration><distortion model="poly3" focal="1" k1="1"/></calibration></lens>
      <lens><model>Offset</model><center x="1" y="1"/><calibration><distortion model="poly3" focal="1" k1="1"/></calibration></lens>
    </lensdatabase>'''
    (tmp_path / 'sample.xml').write_bytes(content)
    return {'xml_sha256': {'sample.xml': hashlib.sha256(content).hexdigest()}}


def test_selection_preserves_identities_and_requires_complete_calibration(tmp_path):
    result = json.loads(recipe.extract(tmp_path, fixture(tmp_path)))
    assert result['cameras'][0]['model'] == 'Camera '
    lens, = result['lenses']
    assert lens['model'] == 'Lens ' and lens['aspect'] == 1.5
    assert lens['calibrations'] == [{'focal': 20.0, 'model': 'ptlens', 'coefficients': [0.1, 0.2, 0.3]}]


@pytest.mark.parametrize('bad', ['changed', 'symlink', 'path'])
def test_rejects_changed_or_unsafe_sources(tmp_path, bad):
    provenance = fixture(tmp_path)
    source = tmp_path / 'sample.xml'
    if bad == 'changed':
        source.write_text('<lensdatabase/>')
    elif bad == 'symlink':
        source.rename(tmp_path / 'other.xml'); source.symlink_to(tmp_path / 'other.xml')
    else:
        provenance['xml_sha256']['../sample.xml'] = provenance['xml_sha256'].pop('sample.xml')
    with pytest.raises(ValueError):
        recipe.extract(tmp_path, provenance)


def test_command_writes_only_new_output_and_checks_without_mutation(tmp_path):
    output = tmp_path / 'distortion.json'
    command = [sys.executable, str(SCRIPT)]
    subprocess.run(command + ['--output', str(output)], check=True, capture_output=True)
    original = output.read_bytes()
    subprocess.run(command + ['--check', str(output)], check=True, capture_output=True)
    assert subprocess.run(command + ['--output', str(output)], capture_output=True).returncode != 0
    assert output.read_bytes() == original
