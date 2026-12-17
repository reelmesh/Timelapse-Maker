#!/usr/bin/env python3
"""Qualify an isolated BuildStream toolchain using tiny, local-only fixtures."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import time

PROOF = b'm7-sandbox-ok\n'
PAYLOAD = b'm7-local-source-cas\n'


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def proof_matches(path, expected):
    if path.is_symlink():
        return False
    try:
        with path.open('rb') as stream:
            return stream.read(len(expected)+1) == expected
    except OSError:
        return False


def version(text):
    match = re.search(r'(?<![\d.])(\d+\.\d+\.\d+)(?![\d.])', text)
    return match.group(1) if match else None


def host_versions_ok(bst, casd):
    return bst == '2.8.1' and casd is not None and tuple(map(int, casd.split('.'))) >= (1, 3, 41)


def environment(output, venv, buildbox):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('BST_', 'PYTHON', 'GIT_', 'LD_')) and k not in ('BASH_ENV', 'ENV')}
    env.update(PATH=os.pathsep.join([str(buildbox), str(venv/'bin'), '/usr/bin', '/bin']),
               XDG_CONFIG_HOME=str(output/'config'), XDG_CACHE_HOME=str(output/'cache'),
               XDG_DATA_HOME=str(output/'data'), TMPDIR='/tmp',
               PYTHONNOUSERSITE='1', LC_ALL='C.UTF-8')
    return env


def fixture(output):
    for name in ('config', 'cache', 'data', 'logs', 'project/elements', 'project/payload'):
        (output/name).mkdir(parents=True, exist_ok=True)
    project = output/'project'
    (project/'project.conf').write_text('name: m7-toolchain-smoke\nmin-version: "2.8"\nelement-path: elements\n')
    (project/'payload/proof.txt').write_bytes(PAYLOAD)
    (project/'elements/import.bst').write_text('kind: import\nsources:\n- kind: local\n  path: payload\n')
    (project/'elements/shell.bst').write_text('kind: import\nsources:\n- kind: local\n  path: shell\n')
    (project/'elements/smoke.bst').write_text('''kind: script
build-depends:
- shell.bst
config:
  root-read-only: true
  commands:
  - printf 'm7-sandbox-ok\\n' > '%{install-root}/proof.txt'
''')
    config = output/'config/buildstream.conf'
    # JSON scalar quoting is valid YAML and preserves spaces/special characters in paths.
    config.write_text(''.join(f'{key}: {json.dumps(str(output/value))}\n' for key, value in (
        ('cachedir', 'cache/buildstream'), ('sourcedir', 'cache/sources'),
        ('logdir', 'logs/buildstream'), ('workspacedir', 'workspaces'))) + '''
artifacts:
  override-project-caches: true
  servers: []
source-caches:
  override-project-caches: true
  servers: []
scheduler:
  fetchers: 1
  builders: 1
  pushers: 1
  network-retries: 0
build:
  max-jobs: 1
cache:
  quota: 256M
  reserved-disk-space: 5G
''')
    return project, config


def shell_paths(text):
    paths = set()
    for line in text.splitlines():
        if 'not found' in line:
            raise ValueError('Host shell dependency unavailable')
        match = re.search(r'(?:=>\s+|^\s*)(/\S+)\s+\(', line)
        if match:
            path = Path(match.group(1))
            if not str(path).startswith(('/lib/', '/lib64/', '/usr/lib/', '/usr/lib64/')):
                raise ValueError('Unexpected host shell library path')
            if '..' in path.parts:
                raise ValueError('Unsafe host shell library path')
            paths.add(path)
    if not paths:
        raise ValueError('No dynamic host shell dependencies found')
    return sorted(paths)


def copy_shell(output, dependencies):
    source_paths = [(Path('/bin/sh'), Path('bin/sh'))] + [(p, Path(str(p).lstrip('/'))) for p in dependencies]
    if sum(p.stat().st_size for p, _ in source_paths) > 8*1024**2:
        raise ValueError('Host shell fixture exceeds 8 MiB bound')
    records = []
    for source, relative in source_paths:
        target = output/'project/shell'/relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open('rb') as original, target.open('xb') as destination:
            shutil.copyfileobj(original, destination, 1024*1024)
        target.chmod(0o755)
        records.append({'host_path': str(source), 'fixture_path': str(relative), 'sha256': sha(target)})
    return records


def copy_mode_launcher(output, executable):
    directory = output/'launcher'
    directory.mkdir()
    launcher = directory/'buildbox-run'
    with launcher.open('x') as stream:
        stream.write('#!/bin/sh\nexec '+shlex.quote(str(executable))+' --staging-mode=copy-or-link "$@"\n')
    launcher.chmod(0o755)
    return launcher


def session_groups(session):
    groups = set()
    for item in Path('/proc').iterdir():
        if not item.name.isdecimal():
            continue
        try:
            fields = (item/'stat').read_text().rsplit(')', 1)[1].split()
            if fields[0] != 'Z' and int(fields[3]) == session:
                groups.add(int(fields[2]))
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            pass
    return groups


def terminate_session(process):
    # CASD creates its own process group, so terminating only the frontend group leaks it.
    for group in session_groups(process.pid):
        try:
            os.killpg(group, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic()+1
    while session_groups(process.pid) and time.monotonic() < deadline:
        time.sleep(.05)
    for group in session_groups(process.pid):
        try:
            os.killpg(group, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait(timeout=3)
    deadline = time.monotonic()+1
    while session_groups(process.pid) and time.monotonic() < deadline:
        time.sleep(.01)
    if session_groups(process.pid):
        raise RuntimeError('Owned command session did not terminate')


class Runner:
    def __init__(self, output, env):
        self.output, self.env, self.records = output, env, []

    def run(self, label, command):
        log = self.output/'logs'/f'{len(self.records):02d}-{label}.log'
        started = time.monotonic()
        with log.open('xb') as stream:
            process = subprocess.Popen(command, cwd=self.output, env=self.env, stdout=stream,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            try:
                while process.poll() is None:
                    if time.monotonic()-started > 90 or log.stat().st_size > 8*1024**2:
                        raise RuntimeError('Command time/output bound reached')
                    time.sleep(.1)
            finally:
                terminate_session(process)
        record = {'label': label, 'command': list(map(str, command)), 'returncode': process.returncode,
                  'seconds': round(time.monotonic()-started, 3), 'log': str(log), 'sha256': sha(log)}
        self.records.append(record)
        return process.returncode, log.read_text(errors='replace')


def new_path(path):
    path = path.absolute()
    if path.exists() or path.is_symlink():
        raise FileExistsError('New output path required')
    if any(parent.is_symlink() for parent in path.parents):
        raise ValueError('Symlink output ancestor rejected')
    return path


def qualify(venv, output):
    output = new_path(output)
    output.mkdir()
    project, config = fixture(output)
    python = venv/'bin/python'; bst = venv/'bin/bst'
    runner = Runner(output, environment(output, venv, venv/'bin'))
    result = {'schema': 1, 'scope': 'Isolated pinned toolchain and tiny local-only CAS/sandbox smoke',
              'runtime_rebuild_qualified': False, 'versions_match_recipe': False, 'host_version_requirements_met': False,
              'buildstream_required_casd_minimum': '1.3.41', 'fdsdk_buildbox_recipe_version': '1.4.30',
              'minimum_evidence': 'Pinned BuildStream src/buildstream/_cas/casdprocessmanager.py _REQUIRED_CASD constants; runner uses capability checks',
              'historical_builder_provenance_verified': False,
              'source_checkout_verified': False, 'cas_roundtrip_verified': False,
              'sandbox_action_verified': False, 'blockers': [], 'commands': runner.records,
              'config_sha256': sha(config), 'fixture_payload_sha256': sha(project/'payload/proof.txt')}
    code, text = runner.run('locate-bundle', [python, '-c',
        'import importlib.metadata as m; print(m.distribution("BuildStream").locate_file("buildstream/subprojects/buildbox"))'])
    if code:
        result['blockers'].append('BuildStream distribution unavailable'); return result
    bundled = Path(text.strip())
    versions = {}
    for name, executable in [('bst', bst)] + [(name, bundled/name) for name in ('buildbox-casd', 'buildbox-run', 'buildbox-fuse')]:
        code, text = runner.run('bundled-'+name, [executable, '--version'])
        versions[name] = {'path': str(executable), 'reported': text.strip(), 'version': version(text) if not code else None,
                          'sha256': sha(executable)}
    selected = {name: versions[name] for name in ('buildbox-casd', 'buildbox-run', 'buildbox-fuse')}
    runner.env = environment(output, venv, bundled)
    result.update(bundled_versions=versions, selected_buildbox=selected,
                  versions_match_recipe=versions['bst']['version']=='2.8.1' and all(v['version']=='1.4.30' for v in selected.values()),
                  host_version_requirements_met=host_versions_ok(versions['bst']['version'], selected['buildbox-casd']['version']))
    if not result['host_version_requirements_met']:
        result['blockers'].append('Selected host tools do not meet pinned BuildStream2.8.1 / casd>=1.3.41 requirements')
        return result
    launcher = copy_mode_launcher(output, bundled/'buildbox-run')
    runner.env['PATH'] = str(launcher.parent)+os.pathsep+runner.env['PATH']
    result['runner_launcher'] = {'path': str(launcher), 'sha256': sha(launcher),
        'binary': selected['buildbox-run'], 'staging_mode': 'copy-or-link',
        'note': 'Same bundled bubblewrap runner; no FUSE requirement or sandbox relaxation.'}
    code, text = runner.run('capabilities', [launcher, '--capabilities'])
    result['buildbox_run_capabilities'] = text.splitlines()
    if code:
        result['blockers'].append('BuildBox runner capabilities failed'); return result
    base = [bst, '--config', config, '--directory', project, '--no-interactive']
    steps = [('source-checkout', ['source', 'checkout', '--directory', output/'source-checkout', 'import.bst']),
             ('import-build', ['build', '--ignore-project-artifact-remotes', '--ignore-project-source-remotes', 'import.bst']),
             ('import-checkout', ['artifact', 'checkout', '--no-integrate', '--ignore-project-artifact-remotes', '--directory', output/'import-checkout', 'import.bst'])]
    for label, args in steps:
        code, _ = runner.run(label, base+args)
        if code:
            result['blockers'].append(label+' failed'); return result
        if label == 'source-checkout':
            result['source_checkout_verified'] = proof_matches(output/'source-checkout/import/proof.txt', PAYLOAD)
            if not result['source_checkout_verified']:
                result['blockers'].append('Source checkout payload missing or different'); return result
        if label == 'import-checkout':
            result['cas_roundtrip_verified'] = proof_matches(output/'import-checkout/proof.txt', PAYLOAD)
    if not result['source_checkout_verified'] or not result['cas_roundtrip_verified']:
        result['blockers'].append('Local source/CAS payload mismatch'); return result
    code, text = runner.run('host-shell-libraries', ['/usr/bin/ldd', '/bin/sh'])
    if code:
        result['blockers'].append('Host shell dependencies unavailable'); return result
    result['host_shell_fixture'] = copy_shell(output, shell_paths(text))
    code, _ = runner.run('sandbox-build', base+['build', '--ignore-project-artifact-remotes', '--ignore-project-source-remotes', 'smoke.bst'])
    if code:
        result['blockers'].append('Actual local sandbox action failed'); return result
    code, _ = runner.run('sandbox-checkout', base+['artifact', 'checkout', '--deps', 'none', '--no-integrate',
        '--ignore-project-artifact-remotes', '--directory', output/'sandbox-checkout', 'smoke.bst'])
    if code:
        result['blockers'].append('Sandbox artifact checkout failed'); return result
    result['sandbox_action_verified'] = proof_matches(output/'sandbox-checkout/proof.txt', PROOF)
    if not result['sandbox_action_verified']:
        result['blockers'].append('Sandbox artifact payload mismatch')
    return result


def interrupted(signum, frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--venv', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    output, report = new_path(args.output), new_path(args.report)
    signal.signal(signal.SIGTERM, interrupted); signal.signal(signal.SIGINT, interrupted)
    result = qualify(args.venv.resolve(), output)
    with report.open('x') as stream:
        json.dump(result, stream, indent=2); stream.write('\n')
    print(json.dumps({k: result[k] for k in ('host_version_requirements_met', 'versions_match_recipe', 'source_checkout_verified', 'cas_roundtrip_verified', 'sandbox_action_verified', 'blockers')}))


if __name__ == '__main__':
    main()
