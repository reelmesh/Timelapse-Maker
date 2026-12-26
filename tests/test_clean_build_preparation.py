"""Offline preparation only: no builds, installations or network requests."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest

from test_release_preparation import release, repository

spec = importlib.util.spec_from_file_location('clean_build', Path(__file__).parents[1] / 'packaging/prepare-clean-build.py')
clean = importlib.util.module_from_spec(spec)
spec.loader.exec_module(clean)


@pytest.fixture
def inputs(repository, tmp_path):
    (repository / 'packaging/runtime-baseline.json').write_text(json.dumps({
        'architecture': 'x86_64', 'branch': '51', 'platform_commit': 'platform-pin', 'sdk_commit': 'sdk-pin'}))
    (repository / 'packaging/build-helper.sh').write_text('echo fixture\n')
    (repository / 'packaging/workspace.patch').write_text('patch fixture\n')
    snapshot = tmp_path / 'snapshot'; release.prepare(repository, snapshot)
    artifacts = tmp_path / 'artifacts'; artifacts.mkdir()
    (artifacts / 'dependency.tar.xz').write_bytes(b'pinned source')
    checksum = clean.digest(artifacts / 'dependency.tar.xz')
    manifest = {'id': 'example.App', 'runtime': 'org.gnome.Platform', 'sdk': 'org.gnome.Sdk', 'runtime-version': '51',
                'modules': [
                    {'name': 'dependency', 'config-opts': ['--enable-nvenc'], 'sources': [
                        {'type': 'archive', 'url': 'https://example.invalid/dependency.tar.xz', 'sha256': checksum},
                        {'type': 'file', 'path': 'build-helper.sh'}, {'type': 'patch', 'path': 'workspace.patch'}]},
                    {'name': 'timelapse-maker', 'run-tests': True,
                     'config-opts': ['-Dnative_renderer=enabled', '-Dcuda=disabled', '-Dhip=disabled'],
                     'sources': [{'type': 'dir', 'path': '.'}]}]}
    return snapshot, artifacts, manifest


def make(inputs, destination, **pins):
    snapshot, artifacts, manifest = inputs
    return clean.prepare(snapshot, [artifacts], destination, resolve=lambda _: manifest, **pins)


def test_preparation_copies_pins_and_retains_cpu_nvenc_configuration(inputs, tmp_path):
    output = tmp_path / 'prepared'
    record = make(inputs, output)
    manifest = json.loads((output / 'manifest.json').read_text())
    sources = [s for m in clean.modules(manifest) for s in m['sources']]
    assert all('url' not in s and not Path(s['path']).is_absolute() for s in sources)
    assert sources[1]['path'] == 'application/packaging/build-helper.sh'
    assert sources[2] == {'type': 'patch', 'path': 'application/packaging/workspace.patch'}
    assert sources[3]['path'] == 'application'
    assert '--enable-nvenc' in manifest['modules'][0]['config-opts']
    assert manifest['modules'][1]['run-tests'] is True
    assert manifest['modules'][1]['config-opts'] == inputs[2]['modules'][1]['config-opts']
    assert not record['release_ready'] and record['application_snapshot']['dirty']
    assert record['runtime_pin_source'] == 'historical-baseline'
    assert record['runtime_commits'] == record['historical_runtime_commits']
    assert all(clean.digest(output / name) == value for name, value in record['files'].items())
    script = (output / 'BUILD.sh').read_text()
    for required in ('--disable-download', '--disable-cache', '--disable-tests', '--jobs=2', 'test ! -e build', 'test ! -e state'):
        assert required in script
    assert '--force-clean' not in script and '--install' not in script


@pytest.mark.parametrize('platform,sdk', [
    ('a' * 64, None), (None, 'b' * 64), ('', ''), ('a' * 63, 'b' * 64),
    ('a' * 64, 'x' * 64), ('a' * 64, 'B' * 64), ('a' * 64 + '\n', 'b' * 64),
])
def test_explicit_qualification_requires_both_exact_commits(tmp_path, platform, sdk):
    output = tmp_path / 'prepared'
    with pytest.raises(ValueError, match='both Platform and SDK'):
        clean.prepare(tmp_path, [], output, platform_commit=platform, sdk_commit=sdk)
    assert not output.exists()


def test_explicit_qualification_keeps_history_and_rejects_runtime_or_sdk_drift(inputs, tmp_path):
    output = tmp_path / 'prepared'
    platform, sdk = 'a' * 64, 'b' * 64
    record = make(inputs, output, platform_commit=platform, sdk_commit=sdk)
    assert record['runtime_pin_source'] == 'explicit-qualification'
    assert record['runtime_commits'] == {'org.gnome.Platform/x86_64/51': platform, 'org.gnome.Sdk/x86_64/51': sdk}
    assert record['historical_runtime_commits'] == {
        'org.gnome.Platform/x86_64/51': 'platform-pin', 'org.gnome.Sdk/x86_64/51': 'sdk-pin'}
    assert json.loads((output / 'application/packaging/runtime-baseline.json').read_text())['sdk_commit'] == 'sdk-pin'
    # Exercise the generated verifier against fixture commits without calling the real Flatpak client.
    client = tmp_path / 'flatpak'
    client.write_text('''#!/bin/sh
case "$*" in
    "info --user org.gnome.Platform/x86_64/51 --show-commit") echo "$PLATFORM" ;;
    "info --user org.gnome.Sdk/x86_64/51 --show-commit") echo "$SDK" ;;
    *) exit 2 ;;
esac
''')
    client.chmod(0o755)
    for changed in (None, 'PLATFORM', 'SDK'):
        env = dict(os.environ, PATH=str(tmp_path), PLATFORM=platform, SDK=sdk)
        if changed:
            env[changed] = 'c' * 64
        result = subprocess.run([sys.executable, str(output / 'verify-inputs.py')], env=env,
                                capture_output=True, text=True, timeout=10)
        if changed:
            assert result.returncode and 'differs from pinned commit' in result.stderr
        else:
            assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('problem', ['missing', 'corrupt', 'escape', 'gpu', 'ambiguous', 'patch-escape'])
def test_bad_input_fails_without_leaving_partial_bundle(inputs, tmp_path, problem):
    snapshot, artifacts, manifest = inputs
    if problem == 'missing': (artifacts / 'dependency.tar.xz').unlink()
    if problem == 'corrupt': (artifacts / 'dependency.tar.xz').write_bytes(b'changed')
    if problem == 'escape': manifest['modules'][0]['sources'][1]['path'] = '../build-helper.sh'
    if problem == 'patch-escape': manifest['modules'][0]['sources'][2]['path'] = '../workspace.patch'
    if problem == 'gpu': manifest['modules'][1]['config-opts'].remove('-Dcuda=disabled')
    if problem == 'ambiguous': manifest['modules'][0]['sources'][1]['path'] = 'missing.sh'
    output = tmp_path / 'prepared'
    with pytest.raises(ValueError): make(inputs, output)
    assert not output.exists()


def test_existing_output_is_not_removed(inputs, tmp_path):
    output = tmp_path / 'prepared'; output.mkdir(); (output / 'keep').write_text('keep')
    with pytest.raises(FileExistsError): make(inputs, output)
    assert (output / 'keep').read_text() == 'keep'


@pytest.mark.parametrize('kind', ['traversal', 'symlink', 'contents'])
def test_tar_member_validation_even_with_updated_archive_checksum(inputs, tmp_path, kind):
    snapshot, _, _ = inputs
    archive_path = snapshot / 'timelapse-maker-source.tar.gz'
    with tarfile.open(archive_path) as archive:
        members = [(member, archive.extractfile(member).read()) for member in archive]
    with tarfile.open(archive_path, 'w:gz') as archive:
        for member, data in members:
            if member.name == 'timelapse-maker/README.md':
                if kind == 'traversal': member.name = 'timelapse-maker/../escape'
                elif kind == 'symlink': member.type = tarfile.SYMTYPE; member.linkname = '/tmp/escape'
                else: data = b'X' * len(data)
            archive.addfile(member, io.BytesIO(data))
    (snapshot / 'SHA256SUMS').write_text(''.join(f'{clean.digest(snapshot / name)}  {name}\n'
        for name in ('timelapse-maker-source.tar.gz', 'source-manifest.json')))
    output = tmp_path / 'prepared'
    with pytest.raises(ValueError): make(inputs, output)
    assert not output.exists() and not (tmp_path / 'escape').exists()


def test_runtime_preflight_rejects_drift_and_changed_source(inputs, tmp_path):
    output = tmp_path / 'prepared'; make(inputs, output)
    tools = tmp_path / 'tools'; tools.mkdir()
    flatpak = tools / 'flatpak'
    flatpak.write_text('#!/bin/sh\ncase "$*" in *Platform*) echo platform-pin;; *) echo sdk-pin;; esac\n')
    flatpak.chmod(0o755)
    environment = {**os.environ, 'PATH': str(tools) + os.pathsep + os.environ['PATH']}
    def run():
        return subprocess.run([sys.executable, str(output / 'verify-inputs.py')], env=environment, capture_output=True, text=True)
    assert run().returncode == 0
    flatpak.write_text('#!/bin/sh\necho wrong-commit\n')
    result = run(); assert result.returncode and 'Runtime/SDK differs' in result.stderr
    (output / 'application/README.md').write_text('changed')
    result = run(); assert result.returncode and 'Build input changed' in result.stderr


def test_preflight_rejects_added_unhashed_source(inputs, tmp_path):
    output = tmp_path / 'prepared'; make(inputs, output)
    (output / 'application/injected.py').write_text('untracked after preparation')
    result = subprocess.run([sys.executable, str(output / 'verify-inputs.py')], capture_output=True, text=True)
    assert result.returncode and 'Build input file set changed' in result.stderr
