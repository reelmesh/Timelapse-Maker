"""Fixture-only checks for native packaging evidence, without builds or media."""
import importlib.util
import io
import json
from pathlib import Path
import re
import shutil
import tarfile
import xml.etree.ElementTree as ET

import pytest


spec = importlib.util.spec_from_file_location('inputs', Path(__file__).parents[1] / 'packaging/verify-native-inputs.py')
inputs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inputs)


def test_pinned_codec_archive_checks_notice_bytes_and_digest(tmp_path):
    archive = tmp_path / 'x265.tar.gz'
    notice = tmp_path / 'x265' / 'COPYING'
    notice.parent.mkdir()
    notice.write_bytes(b'upstream')
    with tarfile.open(archive, 'w:gz') as tar:
        entry = tarfile.TarInfo('x265_4.2/COPYING')
        entry.size = notice.stat().st_size
        tar.addfile(entry, io.BytesIO(notice.read_bytes()))
    source = {'type': 'archive', 'url': 'https://example.invalid/x265.tar.gz', 'sha256': inputs.digest(archive)}
    module = {'name': 'x265', 'sources': [source, {'type': 'file', 'path': 'build.sh'}]}
    report = inputs.archive_notices(module, tmp_path, tmp_path)
    assert report['notices'] == {'COPYING': inputs.digest(notice)}
    notice.write_bytes(b'other')
    with pytest.raises(ValueError, match='Changed notice'):
        inputs.archive_notices(module, tmp_path, tmp_path)
    archive.write_bytes(b'unverified archive')
    with pytest.raises(ValueError, match='Archive digest'):
        inputs.archive_notices(module, tmp_path, tmp_path)


def test_runtime_notice_absolute_link_stays_in_runtime(tmp_path):
    root = tmp_path / 'files'
    actual = root / 'share/licenses/common/LICENSE_abc'
    actual.parent.mkdir(parents=True)
    actual.write_text('runtime')
    link = root / 'share/licenses/freedesktop-sdk/aom/LICENSE'
    link.parent.mkdir(parents=True)
    link.symlink_to('/usr/share/licenses/common/LICENSE_abc')
    assert inputs.inside(root, link.relative_to(root)) == actual
    other = tmp_path / 'host'
    other.write_text('outside')
    (root / 'redirect').symlink_to(other)
    with pytest.raises(ValueError, match='redirected'):
        inputs.inside(root, 'redirect')


def test_private_rpath_required_even_when_sonames_match(monkeypatch):
    text = ('(RPATH) Library rpath: [$ORIGIN/../lib/timelapse-maker/ffmpeg]\n'
            '(NEEDED) Shared library: [libavcodec.so.62]\n')
    monkeypatch.setattr(inputs.subprocess, 'check_output', lambda *args, **kwargs: text)
    assert inputs.dynamic(Path('timelapse-render'), worker=True) == {'libavcodec.so.62'}
    text = text.replace('RPATH', 'RUNPATH')
    with pytest.raises(ValueError, match='private FFmpeg'):
        inputs.dynamic(Path('timelapse-render'), worker=True)


def test_configuration_matches_complete_quoted_ffmpeg_options(tmp_path):
    library = tmp_path / 'libavcodec.so.62'
    options = ['--disable-network', '--enable-encoder=libx264,libaom_av1']
    config = b'\0--prefix=/app --disable-network --enable-encoder=\'libx264,libaom_av1\'\0'
    library.write_bytes(config + b'libavcodec license: GPL version 2 or later\0')
    inputs.ffmpeg_options(library, options)
    with pytest.raises(ValueError, match='configuration'):
        inputs.ffmpeg_options(library, options[:-1])
    library.write_bytes(config)
    with pytest.raises(ValueError, match='license'):
        inputs.ffmpeg_options(library, options)


def test_optional_bundled_libraries_are_accounted_for_and_cannot_shadow_codecs(tmp_path):
    private = tmp_path / inputs.MEDIA / 'ffmpeg'
    private.mkdir(parents=True)
    options = ['--disable-network']
    assert inputs.auxiliary_libraries(tmp_path, options) == {}
    library = private / 'libavdevice.so.62.3'
    library.write_bytes(b'--prefix=/app --disable-network\0libavdevice license: GPL version 2 or later\0')
    (private / 'libavdevice.so.62').symlink_to(library.name)
    archive = tmp_path / 'lib/libx265.a'
    archive.write_bytes(b'static library')
    assert inputs.auxiliary_libraries(tmp_path, options) == {
        library.name: inputs.digest(library), archive.name: inputs.digest(archive)}
    with pytest.raises(ValueError, match='configuration'):
        inputs.auxiliary_libraries(tmp_path, [])
    for name in ('libx264.so.165', 'libx265.so.216'):
        codec = tmp_path / 'lib' / name
        codec.write_bytes(b'codec')
        assert inputs.bundled_codec(tmp_path, name) == codec
        (private / name).symlink_to('/app/unexpected/' + name)
        with pytest.raises(ValueError, match='shadows'):
            inputs.bundled_codec(tmp_path, name)


def test_worker_requires_executable_platform_loader_and_matching_architecture(tmp_path, monkeypatch):
    worker = tmp_path / 'timelapse-render'
    loader = tmp_path / 'lib64/ld-linux-x86-64.so.2'
    loader.parent.mkdir()
    header = b'\x7fELF\x02\x01' + bytes(12)
    worker.write_bytes(header + b'\x3e\x00')
    loader.write_bytes(worker.read_bytes())
    loader.chmod(0o644)
    name = '/lib64/ld-linux-x86-64.so.2'
    monkeypatch.setattr(inputs.subprocess, 'check_output', lambda *args, **kwargs:
                        f'[Requesting program interpreter: {name}]')
    with pytest.raises(ValueError, match='executable'):
        inputs.worker_interpreter(worker, tmp_path)
    loader.chmod(0o755)
    assert inputs.worker_interpreter(worker, tmp_path) == name
    loader.write_bytes(header + b'\xb7\x00')
    with pytest.raises(ValueError, match='architectures'):
        inputs.worker_interpreter(worker, tmp_path)
    name = '/tmp/other'
    with pytest.raises(ValueError, match='Unexpected worker'):
        inputs.worker_interpreter(worker, tmp_path)


def test_static_application_check_uses_installed_module_asset_and_schema_locations(tmp_path):
    app, runtime = tmp_path / 'app', tmp_path / 'platform'
    root = inputs.ROOT
    app_id = inputs.APP_ID
    site = Path('lib/python3.14/site-packages')
    package = app / site / 'timelapse_maker'
    package.mkdir(parents=True)
    # Copy only the modules listed for installation so new omissions fail without building.
    meson = (root / 'meson.build').read_text()
    for relative in re.findall(r"'(timelapse_maker/\w+\.py)'", meson):
        shutil.copyfile(root / relative, app / site / relative)
    for directory in ('icons', 'data'):
        shutil.copytree(root / 'timelapse_maker' / directory, package / directory)
    for source, target in (
        ('packaging/timelapse-maker', app / 'bin/timelapse-maker'),
        ('timelapse_maker/workspace.css', package / 'workspace.css'),
        ('data/branding/timelapse-maker-mark.svg', package / 'timelapse-maker-mark.svg'),
        (f'data/schemas/{app_id}.gschema.xml', app / f'share/glib-2.0/schemas/{app_id}.gschema.xml'),
        (f'data/{app_id}.desktop', app / f'share/applications/{app_id}.desktop'),
        (f'data/metainfo/{app_id}.metainfo.xml', app / f'share/metainfo/{app_id}.metainfo.xml'),
        (f'data/icons/hicolor/256x256/apps/{app_id}.png', app / f'share/icons/hicolor/256x256/apps/{app_id}.png'),
    ):
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / source, target)
    (app / 'bin/timelapse-maker').chmod(0o755)
    for path in (runtime / 'bin/env', runtime / 'bin/sh', runtime / 'bin/python3.14',
                 runtime / 'lib/x86_64-linux-gnu/girepository-1.0/Adw-1.typelib',
                 *(runtime / site / name / '__init__.py' for name in ('gi', 'cairo')),
                 *(app / f'lib/girepository-1.0/{name}-4.0.typelib' for name in ('Gtk', 'Gdk', 'Gsk')),
                 *(app / site / name / '__init__.py' for name in ('mcp', 'pydantic', 'anyio'))):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'fixture')
        path.chmod(0o755)
    (runtime / 'bin/python3').symlink_to('python3.14')
    schema = root / f'data/schemas/{app_id}.gschema.xml'
    keys = [key.attrib['name'] for key in ET.parse(schema).iter('key')]
    compiled = app / 'share/glib-2.0/schemas/gschemas.compiled'
    compiled.write_bytes(b'GVariant\0' + app_id.encode())
    with pytest.raises(ValueError, match='compiled cache'):
        inputs.installed_application(app, runtime)
    compiled.write_bytes(compiled.read_bytes() + '\0'.join(keys).encode())
    record = inputs.installed_application(app, runtime)
    assert record['app_id'] == app_id
    assert record['python'] == 'python3.14' and record['schema_keys'] == len(keys)
    assert record['modules'] == len(list((root / 'timelapse_maker').glob('*.py')))
    (package / 'workspace.css').write_text('stale')
    with pytest.raises(ValueError, match='workspace.css'):
        inputs.installed_application(app, runtime)


@pytest.mark.parametrize('file,original,error', [
    ('applications/{id}.desktop', 'Exec=timelapse-maker', 'Desktop entry'),
    ('applications/{id}.desktop', 'Icon={id}', 'Desktop entry'),
    ('metainfo/{id}.metainfo.xml', '<id>{id}</id>', 'AppStream'),
    ('metainfo/{id}.metainfo.xml', '{id}.desktop', 'AppStream'),
    ('glib-2.0/schemas/{id}.gschema.xml', 'id="{id}"', 'Settings schema'),
    ('glib-2.0/schemas/{id}.gschema.xml', '/io/github/reelmesh/TimelapseMaker/', 'Settings schema'),
])
def test_desktop_and_schema_identity_must_agree(tmp_path, file, original, error):
    app_id = inputs.APP_ID
    for source, folder in (('', 'applications'), ('metainfo', 'metainfo'), ('schemas', 'glib-2.0/schemas')):
        target = tmp_path / 'share' / folder
        target.mkdir(parents=True)
        for path in (inputs.ROOT / 'data' / source).glob(app_id + '.*'):
            shutil.copyfile(path, target / path.name)
    assert inputs.desktop_identity(tmp_path)
    target = tmp_path / 'share' / file.format(id=app_id)
    token = original.format(id=app_id)
    target.write_text(target.read_text().replace(token, token.replace('timelapse-maker', 'obsolete')
                                               .replace('TimelapseMaker', 'Obsolete')))
    with pytest.raises(ValueError, match=error):
        inputs.desktop_identity(tmp_path)


def test_runtime_reports_unindexed_sources_and_rejects_build_or_link_drift(tmp_path, monkeypatch):
    runtime, sdk, app = (tmp_path / name for name in ('runtime', 'sdk', 'app'))
    library = runtime / 'lib/x86_64-linux-gnu/libaom.so.3'
    library.parent.mkdir(parents=True)
    library.write_bytes(b'libaom')
    notice = runtime / 'share/licenses/freedesktop-sdk/aom/LICENSE'
    notice.parent.mkdir(parents=True)
    notice.write_text('notice')
    sdk.mkdir()
    monkeypatch.setattr(inputs, 'RUNTIME', {'aom': ('LICENSE', 'libaom')})
    module = {'name': 'components/aom.bst', 'x-cpe': {'version': '1'},
              'sources': [{'type': 'git', 'url': 'example.invalid', 'commit': '0' * 40}]}
    for root in (runtime, sdk):
        (root / 'manifest.json').write_text(json.dumps({'modules': [module]}))
    args = runtime, sdk, {library.name}, app
    assert inputs.runtime_inputs(*args)['aom']['git_in_capture_index'] is False
    (app / 'lib').mkdir(parents=True)
    (app / 'lib' / library.name).write_bytes(b'private')
    with pytest.raises(ValueError, match='shadows'):
        inputs.runtime_inputs(*args)
    module['sources'][0]['commit'] = '1' * 40
    (sdk / 'manifest.json').write_text(json.dumps({'modules': [module]}))
    with pytest.raises(ValueError, match='Different SDK'):
        inputs.runtime_inputs(*args)
