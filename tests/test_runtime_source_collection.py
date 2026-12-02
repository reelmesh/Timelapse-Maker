import hashlib
import importlib.util
import json
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('runtime_sources', Path(__file__).parents[1]/'packaging/collect-runtime-sources.py')
sources = importlib.util.module_from_spec(spec); spec.loader.exec_module(sources)


def row(data=b'archive'):
    sha = hashlib.sha256(data).hexdigest()
    return {'url': 'https://example.org/a.tar.gz', 'sha256': sha, 'filename': sha+'.source'}


def test_inventory_deduplicates_and_retains_other_kinds(tmp_path):
    s = row(); s.update(type='archive'); s.pop('filename')
    p = tmp_path/'manifest.json';p.write_text(json.dumps({'//NOTE':'not runnable','modules':[
        {'name':'one','sources':[s,{'type':'git','url':'https://example.org/git','commit':'fixed'}]},
        {'name':'two','sources':[s,{'type':'patch','path':'fix.patch'}]}]}))
    result=sources.inventory([p])
    assert len(result['archives'])==1 and len(result['archives'][0]['owners'])==2
    assert len(result['other_sources'])==2
    assert result['manifests'][0]['source_occurrences']=={'archive':2,'git':1,'patch':1}
    s2=dict(s,sha256='0'*64)
    p.write_text(json.dumps({'modules':[{'name':'conflict','sources':[s,s2]}]}))
    with pytest.raises(ValueError,match='Conflicting'):sources.inventory([p])


@pytest.mark.parametrize('url',['http://example.org/a','file:///tmp/a','https://user:pass@example.org/a','https://example.org/a#fragment'])
def test_bad_endpoints(url):
    with pytest.raises(ValueError):sources.check_url(url)


def test_verified_cache_never_fetches_and_rejects_corruption(tmp_path):
    r=row();assert sources.collect(r,tmp_path,lambda _:b'archive')==(7,'downloaded')
    assert sources.collect(r,tmp_path,lambda _:pytest.fail('network'))==(7,'cached')
    p=tmp_path/r['filename'];p.write_bytes(b'corrupt')
    with pytest.raises(ValueError,match='checksum'):sources.collect(r,tmp_path,lambda _:b'archive')
    assert p.read_bytes()==b'corrupt'


def test_bad_download_not_published(tmp_path):
    with pytest.raises(ValueError,match='checksum'):sources.collect(row(),tmp_path,lambda _:b'bad')
    assert list(tmp_path.iterdir())==[]


def test_symlink_and_competing_file_preserved(tmp_path):
    r=row();target=tmp_path/'target';target.write_bytes(b'precious');p=tmp_path/r['filename'];p.symlink_to(target)
    with pytest.raises(OSError):sources.collect(r,tmp_path,lambda _:b'archive')
    assert target.read_bytes()==b'precious';p.unlink()
    def competing(_):p.write_bytes(b'competing');return b'archive'
    with pytest.raises(FileExistsError):sources.collect(r,tmp_path,competing)
    assert p.read_bytes()==b'competing'
    assert not list(tmp_path.glob('.runtime-source-*'))


def test_parent_symlink_refused(tmp_path):
    (tmp_path/'real').mkdir();(tmp_path/'link').symlink_to(tmp_path/'real',target_is_directory=True)
    with pytest.raises(OSError):sources.collect(row(),tmp_path/'link',lambda _:b'archive')
    assert list((tmp_path/'real').iterdir())==[]


def test_zero_transfer_budget_never_opens(monkeypatch):
    monkeypatch.setattr(sources.urllib.request,'build_opener',lambda *_:pytest.fail('network'))
    with pytest.raises(ValueError,match='budget'):sources.DownloadBudget(0).fetch('https://example.org/a')


def test_stream_budget_counts_failed_transfer(monkeypatch):
    import io
    class Response(io.BytesIO):
        headers={}
        def geturl(self):return 'https://example.org/a'
    class Opener:
        def open(self,*a,**k):return Response(b'abcdefghijk')
    monkeypatch.setattr(sources.urllib.request,'build_opener',lambda *_:Opener())
    budget=sources.DownloadBudget(5)
    with pytest.raises(ValueError,match='bound'):budget.fetch('https://example.org/a')
    assert budget.used==5


def test_deadline_interrupts_blocked_fetch_and_restores_handler(monkeypatch):
    import signal
    import time
    old=signal.getsignal(signal.SIGALRM)
    class Opener:
        def open(self,*a,**k):time.sleep(.5);pytest.fail('deadline did not interrupt')
    monkeypatch.setattr(sources.urllib.request,'build_opener',lambda *_:Opener())
    with pytest.raises(TimeoutError,match='deadline'):
        sources.DownloadBudget(20,time.monotonic()+.02).fetch('https://example.org/a')
    assert signal.getsignal(signal.SIGALRM)==old and signal.getitimer(signal.ITIMER_REAL)==(0,0)


def test_broken_http_retained_in_report_and_continuation_skips_it(tmp_path,monkeypatch):
    import http.client
    import sys
    source=row();source.update(type='archive');source.pop('filename')
    manifest=tmp_path/'manifest.json';manifest.write_text(json.dumps({'modules':[{'name':'one','sources':[source]}]}))
    first=tmp_path/'first.json';second=tmp_path/'second.json';out=tmp_path/'archives'
    monkeypatch.setattr(sys,'argv',['collector','--manifests',str(manifest),'--output',str(out),'--report',str(first)])
    def broken(*_):raise http.client.IncompleteRead(b'partial')
    monkeypatch.setattr(sources.DownloadBudget,'fetch',broken)
    assert sources.main()==0
    assert json.loads(first.read_text())['archives'][0]['status']=='unresolved'
    monkeypatch.setattr(sys,'argv',['collector','--manifests',str(manifest),'--output',str(out),'--report',str(second),'--continue-report',str(first)])
    monkeypatch.setattr(sources.DownloadBudget,'fetch',lambda *_:pytest.fail('retried failure'))
    assert sources.main()==0
    assert json.loads(second.read_text())['archives'][0]['retained_from_previous_report']


def test_partial_http_bytes_charge_transfer_budget(monkeypatch):
    import http.client
    import io
    class Response(io.BytesIO):
        headers={}
        def geturl(self):return 'https://example.org/a'
        def read(self,_):raise http.client.IncompleteRead(b'part')
    class Opener:
        def open(self,*a,**k):return Response()
    monkeypatch.setattr(sources.urllib.request,'build_opener',lambda *_:Opener())
    budget=sources.DownloadBudget(20)
    with pytest.raises(http.client.IncompleteRead):budget.fetch('https://example.org/a')
    assert budget.used==4
