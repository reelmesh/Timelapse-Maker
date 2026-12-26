"""Installed clean-build packaging smoke; root runs under the guarded M7 queue."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_INSTALLED_CHECK'),
                               reason='installed qualification only')


@pytest.fixture(scope='module', autouse=True)
def installed_application():
    """A filtered worker or schema check must not silently compare against a source overlay."""
    from timelapse_maker import engine, native, preferences, preview

    for module in (engine, native, preferences, preview):
        assert Path(module.__file__).resolve().is_relative_to('/app/'), module.__file__
    assert native.native_executable() == Path('/app/bin/timelapse-render')


def command(*arguments, **overrides):
    environment = {key: value for key, value in os.environ.items()
                   if key not in ('PYTHONPATH', 'LD_DEBUG_OUTPUT')}
    result = subprocess.run(arguments, cwd='/tmp', env=environment | overrides, capture_output=True,
                            text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    return result


def test_clean_cpu_payload_has_no_inherited_processing_artifacts():
    for filename in ('timelapse-cuda.so', 'timelapse-hip.so', 'timelapse-kernels.ptx', 'timelapse-spatial.ptx'):
        assert not list(Path('/app').rglob(filename)), f'Inherited GPU processing artifact: {filename}'


def test_installed_application_and_native_notices():
    from gi.repository import Gio
    from timelapse_maker import APP_ID, APP_NAME

    share = Path('/app/share')
    desktop = Gio.DesktopAppInfo.new_from_filename(str(share / 'applications' / f'{APP_ID}.desktop'))
    assert desktop is not None and desktop.get_name() == APP_NAME
    assert shutil.which(desktop.get_executable()) == '/app/bin/timelapse-maker'
    assert desktop.get_string('Icon') == APP_ID
    icon = share / 'icons/hicolor/256x256/apps' / f'{APP_ID}.png'
    assert icon.read_bytes() == (Path(__file__).parents[1] / 'data' / icon.relative_to(share)).read_bytes()
    notices = Path('/app/share/licenses/timelapse-maker')
    assert 'MIT License' in (notices / 'app/LICENSE').read_text()
    headers = notices / 'nv-codec-headers'
    assert {path.name for path in headers.glob('*.h')} == {
        'nvEncodeAPI.h', 'dynlink_cuda.h', 'dynlink_loader.h',
        'dynlink_nvcuvid.h', 'dynlink_cuviddec.h'}
    assert (headers / 'README').is_file()
    for path in headers.glob('*.h'):
        assert 'copyright' in path.read_text().lower()
    for filename in ('COPYING.GPLv2', 'COPYING.GPLv3', 'COPYING.LGPLv2.1', 'COPYING.LGPLv3', 'LICENSE.md'):
        assert (notices / 'ffmpeg' / filename).stat().st_size > 100
    for codec in ('x264', 'x265'):
        assert (notices / codec / 'COPYING').stat().st_size > 100
    assert (notices / 'app/native-media-notices.md').stat().st_size > 100
    patch = notices / 'app/ffv1-packet.patch'
    assert patch.read_bytes() == (Path(__file__).parents[1] / 'packaging' / patch.name).read_bytes()


@pytest.fixture(scope='module')
def worker():
    # glibc records the paths it initialized while the installed worker actually runs.
    return command('/app/bin/timelapse-render', '--capabilities', LD_DEBUG='libs', LC_ALL='C')


def test_installed_worker_loads_packaged_media_libraries(worker):
    loaded = {}
    for path in re.findall(r'calling init: (/\S+)', worker.stderr):
        name = Path(path).name.partition('.so.')[0]
        loaded.setdefault(name, set()).add(Path(path).resolve(strict=True).parent)
    for name in ('libavcodec', 'libavformat', 'libavfilter', 'libavutil', 'libswscale'):
        assert loaded.get(name) == {Path('/app/lib/timelapse-maker/ffmpeg')}, (name, loaded)
    for name in ('libx264', 'libx265'):
        assert loaded.get(name) == {Path('/app/lib')}, (name, loaded)
    for name in ('libaom', 'libdav1d', 'libwebp', 'libwebpmux', 'libvpx', 'liblcms2',
                 'libva', 'libva-drm', 'liblzma', 'libz'):
        assert name in loaded and all(path.is_relative_to('/usr') for path in loaded[name]), (name, loaded)


def test_clean_native_and_cli_delivery_catalog_agree(worker):
    from timelapse_maker.engine import CODECS, delivery_profiles
    native = json.loads(worker.stdout)
    assert native['protocol'] == 1 and native['ffmpeg'] == '8.1.3'
    assert native['license'] == 'GPL version 2 or later'
    notices = Path('/app/share/licenses/timelapse-maker/app')
    recipe = json.loads((notices / 'native-dependencies.json').read_text())
    assert shlex.split(native['configuration']) == ['--prefix=/app', *recipe['config-opts']]
    profiles = json.loads(command('/app/bin/timelapse-maker', 'delivery-profiles', '--json').stdout)['profiles']
    assert profiles == delivery_profiles()
    assert {row['encoder'] for row in profiles} <= set(native['encoders'])
    assert native['delivery_profiles'].keys() == CODECS.keys()
    for row in profiles:
        codec = CODECS[row['id']]
        options = codec.options(codec.crf)
        fixed = {name.lstrip('-').removesuffix(':v'): value for name, value in zip(options[::2], options[1::2])
                 if name != '-' + codec.quality}
        assert native['delivery_profiles'][row['id']] == {
            **{name: row[name] for name in ('encoder', 'pixel_format', 'container', 'quality')},
            'quality_max': codec.quality_max if codec.crf is not None else 0, 'options': fixed,
        }
    assert 'gbrp16le' in native['encoder_details']['ffv1']['pixel_formats']
    assert 'yuv420p10le' in native['encoder_details']['libx265']['pixel_formats']
    assert {'h264_nvenc', 'hevc_nvenc'} <= set(native['encoders'])


def test_installed_worker_supports_delivery_workflows(worker):
    from timelapse_maker.engine import BROADCAST_RATES, CODECS, SCALE_POLICIES
    from timelapse_maker.native import ANIMATION_FORMATS, PHOTO_FORMATS
    from timelapse_maker.preview import MAX_IMAGE_BYTES, MAX_PREVIEW_SIZE
    native = json.loads(worker.stdout)
    for codec in (*CODECS.values(), *PHOTO_FORMATS.values(), *ANIMATION_FORMATS.values()):
        formats = native['encoder_details'][codec.codec]['pixel_formats']
        # FFmpeg uses null for an unrestricted encoder such as rawvideo.
        if formats is not None:
            assert codec.pix_fmt in formats, (codec.id, codec.pix_fmt, formats)
    assert native['delivery_alpha'] is False
    assert native['adaptive_delivery'] and native['combined_export'] and native['mov_timecode']
    assert native['broadcast_rates'] == list(BROADCAST_RATES)
    assert native['custom_scaling'] == {key: True for key in SCALE_POLICIES if key != 'legacy'}
    assert native['output_region_max'] == MAX_PREVIEW_SIZE
    assert native['output_region_bytes'] == MAX_IMAGE_BYTES
    assert native['video_conversion'] == {'cpu_only': True, 'quarter_turns': True}
    assert native['video_inspection'] == {
        'demuxers': ['mov', 'matroska'], 'verification': True,
        'decoders': ['h264', 'hevc', 'vp9', 'ffv1', 'prores', 'dnxhd', 'huffyuv', 'ffvhuff', 'rawvideo', 'libdav1d'],
    }
    depth = {'png': 16, 'tiff': 16, 'jpeg': 8, 'webp': 8, 'dpx': 16, 'exr': 32}
    for key, registry in (('numbered_photos', PHOTO_FORMATS), ('animations', ANIMATION_FORMATS)):
        assert native[key].keys() == registry.keys()
        for name, codec in registry.items():
            assert codec.codec in native['encoders']
            extra = (dict(depth=depth[name]) if key == 'numbered_photos'
                     else dict(max_fps=50 if name == 'gif' else 120, loop=0, alpha=False))
            assert native[key][name] == dict(encoder=codec.codec, pixel_format=codec.pix_fmt,
                                             extension=codec.extension, **extra)


def test_installed_camera_profile_and_photo_capabilities(worker):
    from timelapse_maker import lens

    capabilities = json.loads(worker.stdout)
    for feature in ('preflight', 'icc_sdr', 'still_preview', 'numbered_png_rgb16', 'exposure_analysis',
                    'exposure_channels', 'motion_analysis', 'stabilize', 'lens_correction',
                    'lens_vignetting', 'lens_tca'):
        assert capabilities[feature] is True, feature
    assert capabilities['lcms_version'] >= 2160
    assert capabilities['gpu_memory_policy'] == 'cgroup-v2-required'
    # A missing Lensfun database normally falls back to empty camera choices.
    database = Path(lens.__file__).resolve().parent / 'data/lensfun'
    assert database.resolve().is_relative_to('/app/')
    metadata = dict(camera_make='Panasonic', camera_model='DMC-G7',
                    lens='Lumix G 14mm f/2.5 Asph.', focal_length_mm=14)
    profile, = lens.lens_choices(metadata, (640, 480))
    assert profile.model == 'ptlens' and profile.model in capabilities['lens_models']
    assert profile.coefficients == (.0115556, -.0589829, .000154452)
    provenance = json.loads((database / 'provenance.json').read_text())
    _, xml, digest = profile.source.split(':')
    assert provenance['xml_sha256'][xml] == digest
    assert provenance['license'] == 'CC-BY-SA-3.0'
    assert 'Attribution-ShareAlike 3.0 Unported' in (database / 'LICENSE.txt').read_text()


def test_clean_payload_contains_complete_preference_schema():
    from gi.repository import Gio
    from timelapse_maker import APP_ID
    from timelapse_maker.preferences import DEFAULTS, SCHEMA_ID, WINDOW_KEYS

    # Load only the packaged cache: test/runtime schema overrides must not hide omissions.
    source = Gio.SettingsSchemaSource.new_from_directory('/app/share/glib-2.0/schemas', None, False)
    schema = source.lookup(SCHEMA_ID, False)
    assert schema is not None, 'Application schema is absent from the installed compiled cache'
    assert SCHEMA_ID == APP_ID == 'io.github.reelmesh.TimelapseMaker'
    assert schema.get_path() == '/' + APP_ID.replace('.', '/') + '/'
    assert set(schema.list_keys()) == set(DEFAULTS) | set(WINDOW_KEYS)
    window = {'window-maximized': False, 'window-width': 0, 'window-height': 0}
    assert set(window) == set(WINDOW_KEYS)
    for name, expected in {**DEFAULTS, **window}.items():
        actual = schema.get_key(name).get_default_value().unpack()
        assert type(actual) is type(expected) and actual == expected
