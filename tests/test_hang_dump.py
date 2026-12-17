"""Hang diagnostics without a terminal."""

def test_sigusr1_appends_thread_stacks_to_cache_file(tmp_path):
    import os, subprocess, sys
    code = ("import os, signal, time\nfrom timelapse_maker.app import _register_hang_dump\n"
            "print(_register_hang_dump())\nos.kill(os.getpid(), signal.SIGUSR1); time.sleep(.2)")
    result = subprocess.run([sys.executable, '-c', code], env={**os.environ, 'XDG_CACHE_HOME': str(tmp_path)},
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    dump = (tmp_path / 'timelapse-maker/hang-dump.txt').read_text()
    assert result.stdout.strip() == str(tmp_path / 'timelapse-maker/hang-dump.txt')
    assert '--- pid' in dump and 'Current thread' in dump and '<string>' in dump
