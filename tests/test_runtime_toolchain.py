import importlib.util
import os
from pathlib import Path
import signal
import shlex
import subprocess
import sys

import pytest


SPEC = importlib.util.spec_from_file_location('runtime_toolchain', Path(__file__).parents[1]/'packaging/qualify-runtime-toolchain.py')
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)


@pytest.mark.parametrize('text,expected', [('buildbox-casd 1.4.25\n', '1.4.25'), ('2.8.1', '2.8.1'), ('unknown', None)])
def test_reported_version(text, expected):
    assert tool.version(text) == expected


def test_host_minimum_distinct_from_target_recipe():
    assert tool.host_versions_ok('2.8.1', '1.4.25')
    assert tool.host_versions_ok('2.8.1', '1.3.41')
    assert not tool.host_versions_ok('2.8.1', '1.3.40')
    assert not tool.host_versions_ok('2.7.0', '1.4.30')
    assert not tool.host_versions_ok('2.8.1', None)


def test_environment_isolated(tmp_path, monkeypatch):
    for key in ('BST_TEST_SUITE', 'PYTHONPATH', 'GIT_CONFIG_GLOBAL', 'LD_PRELOAD', 'BASH_ENV'):
        monkeypatch.setenv(key, 'unwanted')
    env = tool.environment(tmp_path, tmp_path/'venv', tmp_path/'box')
    assert env['PATH'].split(':')[:2] == [str(tmp_path/'box'), str(tmp_path/'venv/bin')]
    assert env['XDG_CONFIG_HOME'] == str(tmp_path/'config')
    assert env['XDG_CACHE_HOME'] == str(tmp_path/'cache')
    assert env['TMPDIR'] == '/tmp'  # BuildStream makes a private short Unix-socket directory.
    assert all(key not in env for key in ('BST_TEST_SUITE','PYTHONPATH','GIT_CONFIG_GLOBAL','LD_PRELOAD','BASH_ENV'))


def test_fixture_has_no_remote_sources_or_endpoints(tmp_path):
    project, config = tool.fixture(tmp_path)
    data = config.read_text()
    assert data.count('override-project-caches: true') == 2
    assert data.count('servers: []') == 2
    assert 'builders: 1' in data and 'max-jobs: 1' in data
    assert 'remote-execution' not in data and 'http' not in data
    assert (project/'payload/proof.txt').read_bytes() == tool.PAYLOAD
    assert 'kind: local' in (project/'elements/import.bst').read_text()
    assert 'root-read-only: true' in (project/'elements/smoke.bst').read_text()


def test_source_checkout_proof_layout(tmp_path):
    expected = tmp_path/'source-checkout/import/proof.txt'
    expected.parent.mkdir(parents=True)
    expected.write_bytes(tool.PAYLOAD)
    assert tool.proof_matches(expected, tool.PAYLOAD)
    assert not tool.proof_matches(tmp_path/'source-checkout/proof.txt', tool.PAYLOAD)


@pytest.mark.parametrize('kind', ['missing', 'directory', 'different', 'oversized', 'symlink'])
def test_missing_or_changed_proof_is_failure_not_exception(tmp_path, kind):
    path = tmp_path/'proof.txt'
    if kind == 'directory':
        path.mkdir()
    elif kind == 'different':
        path.write_bytes(b'wrong')
    elif kind == 'oversized':
        path.write_bytes(tool.PAYLOAD+b'extra')
    elif kind == 'symlink':
        target = tmp_path/'target'; target.write_bytes(tool.PAYLOAD); path.symlink_to(target)
    assert not tool.proof_matches(path, tool.PAYLOAD)


def test_shell_library_parsing():
    text = 'linux-vdso.so.1 (0x123)\n libc.so.6 => /lib64/libc.so.6 (0x234)\n /lib64/ld-linux-x86-64.so.2 (0x567)\n'
    assert tool.shell_paths(text) == [Path('/lib64/ld-linux-x86-64.so.2'), Path('/lib64/libc.so.6')]


def test_copy_mode_launcher_keeps_same_binary_and_arguments(tmp_path):
    binary = tmp_path/"tools with spaces'/buildbox-run"
    binary.parent.mkdir()
    binary.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    binary.chmod(0o755)
    launcher = tool.copy_mode_launcher(tmp_path, binary)
    text = launcher.read_text()
    assert shlex.quote(str(binary)) in text
    assert '--disable-localcas' not in text and '--bind-mount' not in text
    result = subprocess.check_output([launcher, '--action', 'a b'], text=True)
    assert result.splitlines() == ['--staging-mode=copy-or-link', '--action', 'a b']
    assert binary.read_text() == '#!/bin/sh\nprintf "%s\\n" "$@"\n'


@pytest.mark.parametrize('text', ['libbad.so => not found', 'libbad.so => /tmp/evil (0x123)', '/lib64/../tmp/evil (0x123)', 'linux-vdso (0x123)'])
def test_bad_shell_dependency_rejects(text):
    with pytest.raises(ValueError):
        tool.shell_paths(text)


def test_existing_output_is_not_overwritten(tmp_path):
    (tmp_path/'sentinel').write_text('preserve')
    with pytest.raises(FileExistsError):
        tool.qualify(tmp_path/'venv', tmp_path)
    assert (tmp_path/'sentinel').read_text() == 'preserve'


def test_dangling_output_link_rejected_before_creation(tmp_path):
    link = tmp_path/'output'
    link.symlink_to(tmp_path/'outside')
    with pytest.raises(FileExistsError):
        tool.qualify(tmp_path/'venv', link)
    assert not (tmp_path/'outside').exists()


def test_output_ancestor_link_rejected(tmp_path):
    target = tmp_path/'target'; target.mkdir()
    link = tmp_path/'link'; link.symlink_to(target)
    with pytest.raises(ValueError):
        tool.new_path(link/'new-output')
    assert not (target/'new-output').exists()


def test_cleanup_kills_separate_group_even_if_leader_exits():
    code = '''import os,signal,time
pid=os.fork()
if pid==0:
 os.setpgid(0,0)
 signal.signal(signal.SIGTERM,signal.SIG_IGN)
 print(os.getpid(),flush=True)
 while True:time.sleep(.1)
while True:time.sleep(.1)
'''
    process = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE,
                               text=True, start_new_session=True)
    unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'],
                                 start_new_session=True)
    try:
        child = int(process.stdout.readline())
        assert child in tool.session_groups(process.pid)
        tool.terminate_session(process)
        assert not tool.session_groups(process.pid)
        assert unrelated.poll() is None
    finally:
        if process.poll() is None:
            tool.terminate_session(process)
        os.killpg(unrelated.pid, signal.SIGKILL); unrelated.wait()
