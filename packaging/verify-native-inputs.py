#!/usr/bin/env python3
"""Offline evidence for a staged Flatpak. Never load its libraries or execute its worker."""
import argparse
import configparser
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import shlex
import subprocess
import tarfile
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'packaging'
MEDIA = 'lib/timelapse-maker'
APP_ID = 'io.github.reelmesh.TimelapseMaker'
PRIVATE = ('libavcodec', 'libavformat', 'libavfilter', 'libavutil', 'libswscale')
RUNTIME = {
    'aom': ('LICENSE', 'libaom'),
    'dav1d': ('COPYING', 'libdav1d'),
    'libwebp': ('COPYING', 'libwebp', 'libwebpmux'),
    'libvpx': ('LICENSE', 'libvpx'),
    'lcms': ('LICENSE', 'liblcms2'),
    'libva': ('COPYING', 'libva', 'libva-drm'),
    'xz': ('COPYING', 'liblzma'),
    'zlib-ng': ('LICENSE.md', 'libz'),
}


def digest(path):
    with path.open('rb') as raw:
        return hashlib.file_digest(raw, 'sha256').hexdigest()


def check(condition, message):
    if not condition:
        raise ValueError(message)


def inside(root, relative):
    """Resolve Flatpak's absolute common-notice links inside the supplied runtime."""
    path = root / relative
    if path.is_symlink() and os.readlink(path).startswith('/usr/share/licenses/common/'):
        path = root / path.readlink().relative_to('/usr')
    resolved = path.resolve(strict=True)
    check(resolved.is_relative_to(root.resolve()) and resolved.is_file() and resolved.stat().st_size,
          f'Missing or redirected input: {relative}')
    return resolved


def executable(root, relative):
    path = inside(root, relative)
    # Validate the staged mode even on an offline host mounted with noexec.
    check(path.stat().st_mode & 0o111, f'Not executable: {relative}')
    return path


def worker_interpreter(worker, runtime):
    """Compare the worker ELF class, byte order and machine with the Platform loader."""
    text = subprocess.check_output(['readelf', '-lW', worker], text=True, env={**os.environ, 'LC_ALL': 'C'})
    match = re.search(r'\[Requesting program interpreter: (/[^\]]+)\]', text)
    check(match is not None, 'Missing worker program interpreter')
    name = match[1]
    check(re.fullmatch(r'/(?:usr/)?lib(?:64)?/(?:[\w-]+/)?ld-[\w.-]+', name),
          f'Unexpected worker program interpreter: {name}')
    loader = executable(runtime, name.removeprefix('/usr/').lstrip('/'))
    with worker.open('rb') as binary, loader.open('rb') as platform:
        first, second = binary.read(20), platform.read(20)
    check(len(first) == len(second) == 20 and first.startswith(b'\x7fELF') and
          first[:6] == second[:6] and first[18:] == second[18:], 'Worker and runtime architectures differ')
    return name


def desktop_identity(app):
    """Files with matching digests can still point at an obsolete launcher, icon or schema."""
    desktop = configparser.ConfigParser(interpolation=None)
    desktop.optionxform = str
    desktop.read_string(inside(app, f'share/applications/{APP_ID}.desktop').read_text())
    entry = desktop['Desktop Entry']
    check(entry.get('Type') == 'Application' and entry.get('Exec') == 'timelapse-maker'
          and entry.get('Icon') == APP_ID, 'Desktop entry does not match the launcher and icon')
    metadata = ET.parse(inside(app, f'share/metainfo/{APP_ID}.metainfo.xml')).getroot()
    check(metadata.get('type') == 'desktop-application' and metadata.findtext('id') == APP_ID
          and metadata.findtext("launchable[@type='desktop-id']") == APP_ID + '.desktop',
          'AppStream identity does not match the desktop entry')
    schema = ET.parse(inside(app, f'share/glib-2.0/schemas/{APP_ID}.gschema.xml')).find('schema')
    check(schema is not None and schema.get('id') == APP_ID and schema.get('path') == '/' + APP_ID.replace('.', '/') + '/',
          'Settings schema does not match the application ID')
    return [key.attrib['name'] for key in schema.iter('key')]


def installed_application(app, runtime):
    """Check installed paths against the candidate source and its runtime, without importing it."""
    launcher = executable(app, 'bin/timelapse-maker')
    check(digest(launcher) == digest(PACKAGE / 'timelapse-maker'), 'Changed Flatpak launcher')
    for binary in ('env', 'sh'):
        executable(runtime, 'bin/' + binary)
    python = executable(runtime, 'bin/python3').name
    version = re.fullmatch(r'python3\.(\d+)', python)
    check(version and int(version[1]) >= 11, f'Unsupported Flatpak Python: {python}')
    site = Path('lib') / python / 'site-packages'
    for package in ('gi', 'cairo'):
        inside(runtime, site / package / '__init__.py')
    for library in ('Gtk', 'Gdk', 'Gsk'):
        inside(app, f'lib/girepository-1.0/{library}-4.0.typelib')
    adw = list(runtime.glob('lib/*-linux-gnu/girepository-1.0/Adw-1.typelib'))
    check(len(adw) == 1, 'Expected one Platform Adw-1.typelib')
    inside(runtime, adw[0].relative_to(runtime))
    for package in ('mcp', 'pydantic', 'anyio'):
        inside(app, site / package / '__init__.py')

    source = ROOT / 'timelapse_maker'
    package = site / source.name
    modules = list(source.glob('*.py'))
    files = {path: package / path.name for path in modules}
    for folder in ('icons', 'data'):
        for path in (source / folder).rglob('*'):
            if path.is_file():
                files[path] = package / path.relative_to(source)
    schemas = Path('share/glib-2.0/schemas')
    schema = ROOT / f'data/schemas/{APP_ID}.gschema.xml'
    files.update({
        source / 'workspace.css': package / 'workspace.css',
        ROOT / 'data/branding/timelapse-maker-mark.svg': package / 'timelapse-maker-mark.svg',
        schema: schemas / schema.name,
        ROOT / f'data/{APP_ID}.desktop': f'share/applications/{APP_ID}.desktop',
        ROOT / f'data/metainfo/{APP_ID}.metainfo.xml': f'share/metainfo/{APP_ID}.metainfo.xml',
        ROOT / f'data/icons/hicolor/256x256/apps/{APP_ID}.png': f'share/icons/hicolor/256x256/apps/{APP_ID}.png',
    })
    keys = desktop_identity(app)
    for original, relative in files.items():
        check(digest(inside(app, relative)) == digest(original), f'Stale application file: {relative}')
    cache = inside(app, schemas / 'gschemas.compiled').read_bytes()
    check(cache.startswith(b'GVariant') and APP_ID.encode() in cache and all(key.encode() in cache for key in keys),
          'Missing application settings in compiled cache')
    return {'app_id': APP_ID, 'launcher_sha256': digest(launcher), 'python': python, 'modules': len(modules),
            'assets': len(files) - len(modules), 'schema_keys': len(keys)}


def archive_notices(module, archives, licenses):
    """Compare installed notices with files inside the exact pinned archive, without extracting it."""
    source, = (item for item in module['sources'] if item['type'] == 'archive')
    archive = inside(archives, source['url'].rsplit('/', 1)[-1])
    check(digest(archive) == source['sha256'], f'Archive digest differs: {archive.name}')
    name = module['name']
    notices = {'ffmpeg': ['COPYING.GPLv2', 'COPYING.GPLv3', 'COPYING.LGPLv2.1', 'COPYING.LGPLv3', 'LICENSE.md'],
               'nv-codec-headers': ['README']}.get(name, ['COPYING'])
    matched = {}
    with tarfile.open(archive, 'r|*') as tar:
        for item in tar:
            relative = item.name.partition('/')[2]
            if relative not in notices and not (name == 'nv-codec-headers' and
                                                 re.fullmatch(r'include/ffnvcodec/[^/]+\.h', relative)):
                continue
            check(item.isfile(), f'Unexpected notice type: {item.name}')
            filename = Path(relative).name
            expected = hashlib.sha256(tar.extractfile(item).read()).hexdigest()
            check(expected == digest(inside(licenses, Path(name) / filename)), f'Changed notice: {item.name}')
            matched[filename] = expected
    check(set(notices) <= matched.keys() and (name != 'nv-codec-headers' or len(matched) == 6),
          f'Incomplete notice inventory: {name}')
    return {'archive': archive.name, 'sha256': source['sha256'], 'notices': matched}


def dynamic(path, *, worker=False):
    text = subprocess.check_output(['readelf', '-dW', path], text=True, env={**os.environ, 'LC_ALL': 'C'})
    if worker:
        check(re.findall(r'\(RPATH\).*?\[(.*?)\]', text) == [f'$ORIGIN/../{MEDIA}/ffmpeg']
              and '(RUNPATH)' not in text, 'Worker must search the private FFmpeg directory first')
    return set(re.findall(r'\(NEEDED\).*?\[(.*?)\]', text))


def linked(needed, library):
    matches = [item for item in needed if re.fullmatch(re.escape(library) + r'\.so\.\d+', item)]
    check(len(matches) == 1, f'Expected one linked {library} library')
    return matches[0]


def ffmpeg_options(path, options):
    with path.open('rb') as raw, mmap.mmap(raw.fileno(), 0, access=mmap.ACCESS_READ) as data:
        start = data.find(b'--prefix=/app ')
        end = data.find(b'\0', start, start + 65536)
        check(0 <= start < end and shlex.split(data[start:end].decode()) == ['--prefix=/app', *options],
              f'FFmpeg configuration differs from native-dependencies.json: {path.name}')
        check(data.find(b'license: GPL version 2 or later') >= 0, f'Unexpected FFmpeg license: {path.name}')


def auxiliary_libraries(app, options):
    """Include optional unlinked FFmpeg libraries and x265 development archive if shipped."""
    ffmpeg = app / MEDIA / 'ffmpeg'
    assets = {}
    for library in ('libavdevice', 'libswresample'):
        for candidate in ffmpeg.glob(library + '.so*'):
            if not re.fullmatch(r'\w+\.so(?:\.\d+)*', candidate.name):
                continue
            path = inside(ffmpeg, candidate.name)
            if path.name not in assets:
                ffmpeg_options(path, options)
                assets[path.name] = digest(path)
    if (app / 'lib/libx265.a').is_file():
        assets['libx265.a'] = digest(inside(app, 'lib/libx265.a'))
    return assets


def bundled_codec(app, filename):
    # The worker's RPATH also applies to the private FFmpeg libraries' dependencies.
    candidates = [app / MEDIA / 'ffmpeg' / filename, *app.glob(f'lib/*-linux-gnu/{filename}')]
    check(not any(path.exists() or path.is_symlink() for path in candidates),
          f'App shadows a bundled codec: {filename}')
    return inside(app, 'lib/' + filename)


def components(tree):
    document = json.loads(inside(tree, 'manifest.json').read_text())
    return {Path(row['name']).stem: row for row in document['modules']}


def runtime_inputs(runtime, sdk, needed, app):
    platform, build = components(runtime), components(sdk)
    captures = json.loads((PACKAGE / 'runtime-git-captures.json').read_text())['sources']
    indexed = {(row['url'], row['commit']) for row in captures if row.get('status') == 'verified'}
    result = {}
    for name, (notice, *libraries) in RUNTIME.items():
        sources = platform[name]['sources']
        check(sources == build[name]['sources'], f'Different SDK and runtime inputs: {name}')
        git, = (item for item in sources if item['type'] == 'git')
        row = result[name] = {
            'version': platform[name]['x-cpe']['version'], 'sources': sources,
            'git_in_capture_index': (git['url'], git['commit'][-40:]) in indexed,
            'notice_sha256': digest(inside(runtime, f'share/licenses/freedesktop-sdk/{name}/{notice}')),
            'libraries': {},
        }
        for library in libraries:
            filename = linked(needed, library)
            shadow = [app / 'lib' / filename, app / MEDIA / 'ffmpeg' / filename,
                      *app.glob(f'lib/*-linux-gnu/{filename}')]
            check(not any(path.exists() or path.is_symlink() for path in shadow),
                  f'App shadows a runtime library: {filename}')
            paths = list(runtime.glob(f'lib/*-linux-gnu/{filename}'))
            check(len(paths) == 1, f'Expected one runtime library: {filename}')
            path, = paths
            row['libraries'][filename] = digest(inside(runtime, path.relative_to(runtime)))
    return result


def verify(app, runtime, sdk, archives):
    licenses = app / 'share/licenses/timelapse-maker'
    ffmpeg = app / MEDIA / 'ffmpeg'
    for folder in (licenses, ffmpeg):
        check(folder.resolve().is_relative_to(app.resolve()), f'Redirected app folder: {folder.name}')
    manifest = PACKAGE / 'native-dependencies.json'
    for source in (ROOT / 'LICENSE', manifest, PACKAGE / 'native-media-notices.md',
                   PACKAGE / 'ffv1-packet.patch'):
        check(digest(source) == digest(inside(licenses, 'app/' + source.name)), f'Changed app notice: {source.name}')
    recipe = json.loads(manifest.read_text())
    inputs = {module['name']: archive_notices(module, archives, licenses) for module in [recipe, *recipe['modules']]}
    worker = executable(app, 'bin/timelapse-render')
    direct = dynamic(worker, worker=True)
    needed = set(direct)
    bundled = {}
    for library in PRIVATE:
        filename = linked(direct, library)
        path = inside(ffmpeg, filename)
        ffmpeg_options(path, recipe['config-opts'])
        needed.update(dynamic(path))
        bundled[filename] = digest(path)
    for library in ('libx264', 'libx265'):
        filename = linked(needed, library)
        bundled[filename] = digest(bundled_codec(app, filename))
    return {
        'scope': 'Static application and native media input checks only', 'release_ready': False,
        'worker_interpreter': worker_interpreter(worker, runtime),
        'application': installed_application(app, runtime),
        'auxiliary': auxiliary_libraries(app, recipe['config-opts']),
        'worker_sha256': digest(worker), 'manifest_sha256': digest(manifest), 'bundled': bundled,
        'pins': inputs, 'runtime': runtime_inputs(runtime, sdk, needed, app),
        'platform_manifest_sha256': digest(runtime / 'manifest.json'), 'sdk_manifest_sha256': digest(sdk / 'manifest.json'),
        'development_backups': sorted(str(p.relative_to(app)) for folder in ('bin', MEDIA)
                                      for p in (app / folder).glob('*.pre-*')),
        'optional_gpu_files': {p.name: digest(inside(app, p.relative_to(app))) for p in (app / MEDIA).glob('timelapse-*')
                               if p.suffix in ('.so', '.ptx')},
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('app', 'runtime', 'sdk', 'archives'):
        parser.add_argument('--' + key, required=True, type=Path)
    try:
        print(json.dumps(verify(**vars(parser.parse_args())), indent=2, sort_keys=True))
    except (OSError, ValueError, KeyError, configparser.Error, ET.ParseError,
            tarfile.TarError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
