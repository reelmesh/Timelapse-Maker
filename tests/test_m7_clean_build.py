"""Installed clean-build packaging smoke; root runs under the guarded M7 queue."""
import json
import os
from pathlib import Path
import subprocess

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_INSTALLED_CHECK'),
                               reason='installed qualification only')


def command(*arguments):
    environment = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}
    result = subprocess.run(arguments, cwd='/tmp', env=environment, capture_output=True,
                            text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_clean_cpu_payload_and_notices():
    import timelapse_maker.native as native
    assert Path(native.__file__).is_relative_to('/app/')
    assert native.native_executable() == Path('/app/bin/timelapse-render')
    for filename in ('timelapse-cuda.so', 'timelapse-hip.so', 'timelapse-kernels.ptx', 'timelapse-spatial.ptx'):
        assert not list(Path('/app').rglob(filename)), f'Inherited GPU processing artifact: {filename}'
    notices = Path('/app/share/licenses/timelapse-maker')
    assert 'MIT License' in (notices / 'app/LICENSE').read_text()
    headers = notices / 'nv-codec-headers'
    assert {path.name for path in headers.glob('*.h')} == {
        'nvEncodeAPI.h', 'dynlink_cuda.h', 'dynlink_loader.h',
        'dynlink_nvcuvid.h', 'dynlink_cuviddec.h'}
    assert (headers / 'README').is_file()
    for path in headers.glob('*.h'):
        assert 'copyright' in path.read_text().lower()
    assert (notices / 'ffmpeg/COPYING.GPLv2').stat().st_size > 100


def test_clean_native_and_cli_delivery_catalog_agree():
    from timelapse_maker.engine import delivery_profiles
    native = command('/app/bin/timelapse-render', '--capabilities')
    assert native['protocol'] == 1 and native['ffmpeg'] == '8.1.3'
    profiles = command('/app/bin/timelapse-maker', 'delivery-profiles', '--json')['profiles']
    assert profiles == delivery_profiles()
    assert {row['encoder'] for row in profiles} <= set(native['encoders'])
    assert 'yuv420p10le' in native['encoder_details']['libx265']['pixel_formats']
    assert {'h264_nvenc', 'hevc_nvenc'} <= set(native['encoders'])


def test_clean_payload_contains_complete_preference_schema():
    from gi.repository import Gio
    from timelapse_maker.preferences import DEFAULTS, SCHEMA_ID, WINDOW_KEYS

    # Load only the packaged cache: test/runtime schema overrides must not hide omissions.
    source = Gio.SettingsSchemaSource.new_from_directory('/app/share/glib-2.0/schemas', None, False)
    schema = source.lookup(SCHEMA_ID, False)
    assert schema is not None, 'Application schema is absent from the installed compiled cache'
    assert set(schema.list_keys()) == set(DEFAULTS) | set(WINDOW_KEYS)
    for name, expected in DEFAULTS.items():
        actual = schema.get_key(name).get_default_value().unpack()
        assert type(actual) is type(expected) and actual == expected
