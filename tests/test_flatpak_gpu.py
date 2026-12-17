"""App-scope admission tests; no deliberate memory pressure or OOM probes."""
from pathlib import Path
import pytest
from timelapse_maker.runner import _with_memory_scope


@pytest.mark.parametrize('field,value', [(None,None),('memory.max','max'),('memory.max','0'),
    ('memory.max','4294967296'),('memory.swap.max','1'),('memory.oom.group','0'),('memory.max','invalid'),
    ('membership','bad')])
def test_flatpak_requires_effective_scope_limits(monkeypatch,field,value):
    values={'membership':'0::/app.slice/test.scope\n','memory.max':'2147483648',
            'memory.swap.max':'0','memory.oom.group':'1'}
    if field: values[field]=value
    def read(path,*_,**__):
        if str(path)=='/proc/self/cgroup':return values['membership']
        assert str(path).startswith('/sys/fs/cgroup/app.slice/test.scope/')
        return values[path.name]
    monkeypatch.setattr(Path,'read_text',read)
    monkeypatch.setattr('timelapse_maker.runner.os.path.exists',lambda _:True)
    command=['worker','--ptm-native=1','--backend','cuda','--memory-mib','2048']
    if field:
        with pytest.raises(ValueError,match='containment is not available'): _with_memory_scope(command)
    else: assert _with_memory_scope(command) is command


def test_flatpak_missing_controller_is_refused(monkeypatch):
    def absent(*_,**__):raise FileNotFoundError()
    monkeypatch.setattr(Path,'read_text',absent)
    monkeypatch.setattr('timelapse_maker.runner.os.path.exists',lambda _:True)
    with pytest.raises(ValueError,match='containment is not available'):
        _with_memory_scope(['worker','--ptm-native=1','--backend','cuda','--memory-mib','2048'])
