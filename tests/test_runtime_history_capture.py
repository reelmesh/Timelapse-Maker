import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('history_capture', Path(__file__).parents[1]/'packaging/collect-runtime-history.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
COMMIT = 'a'*40
BASE = 'b'*40
TAG = 'c'*40
ROW = {'url':'https://example.test/project.git', 'source_ref':'v1-0-g'+COMMIT, 'commit':COMMIT}


class FakeCollector:
    def __init__(self, output, **limits):
        self.output = Path(output); self.output.mkdir(); self.budget_stopped = False
        self.calls = []; self.offset = 0; self.base = COMMIT; self.tag_type = 'tag'; self.fail = None
        self.merges = b''; self.limits = limits

    def guard(self, repo): pass

    def run(self, repo, *args):
        self.calls.append(args)
        if args[0] == self.fail: raise ValueError('simulated failure')
        if args[0] == 'fetch':
            (repo/'objects').mkdir(); (repo/'objects/data').write_bytes(b'verified fixture')
        if args[0] == 'rev-parse':
            if args[-1] == COMMIT+'^{commit}': return COMMIT.encode()
            if args[-1].endswith('^{commit}'): return self.base.encode()
            if args[-1].endswith('^{tree}'): return ('d'*40).encode()
            return TAG.encode()
        if args[0] == 'cat-file': return self.tag_type.encode()
        if args[0] == 'rev-list': return self.merges if '--merges' in args else str(self.offset).encode()
        return b''


@pytest.mark.parametrize('change', [
    {'url':'file:///tmp/repo'}, {'url':'https://user:password@example.test/repo'},
    {'commit':BASE}, {'source_ref':'v1-17-g'+COMMIT}, {'source_ref':COMMIT},
])
def test_selection_rejects_unsafe_or_unbounded_identity(change):
    with pytest.raises(ValueError): m.selection({'sources':[ROW | change]})


def test_selection_count_and_duplicates():
    for rows in [[], [ROW,ROW], [ROW]*17]:
        with pytest.raises(ValueError):m.selection({'sources':rows})
    assert m.selection({'sources':[ROW]}) == [ROW]


@pytest.mark.parametrize('tag_type', ['tag','commit'])
def test_zero_offset_capture_retains_actual_tag_and_hashes(tmp_path, tag_type):
    c = FakeCollector(tmp_path/'capture'); c.tag_type=tag_type
    r = m.capture(c,ROW)
    assert r['status']=='verified' and r['tag_object']==TAG and r['tag_type']==tag_type
    assert r['tag_commit']==COMMIT and r['git_fsck_verified']
    assert not r['full_repository_history'] and not r['source_cache_ready']
    assert list(r['files'])==['objects/data'] and r['files']['objects/data']['bytes']==16
    fetch=next(x for x in c.calls if x[0]=='fetch')
    assert '--depth=1' in fetch and COMMIT not in fetch
    assert fetch[-1]=='refs/tags/v1:refs/tags/v1'
    assert ('fsck','--full','--strict') in c.calls


def test_nonzero_capture_binds_commit_count_and_ancestry(tmp_path):
    c=FakeCollector(tmp_path/'capture');c.offset=6;c.base=BASE
    r=m.capture(c,ROW|{'source_ref':'v1-6-g'+COMMIT})
    assert r['tag_to_tip_linear_commits']==6
    assert ('merge-base','--is-ancestor',BASE,COMMIT) in c.calls
    assert ('rev-list','--count','--max-count=7',BASE+'..'+COMMIT) in c.calls
    fetch=next(x for x in c.calls if x[0]=='fetch');assert '--depth=7' in fetch and COMMIT in fetch


@pytest.mark.parametrize('issue', ['wrong-tag','wrong-count','merge','ancestry','fsck'])
def test_capture_rejects_unverified_tag_history_or_objects(tmp_path, issue):
    c=FakeCollector(tmp_path/'capture');row=ROW
    if issue=='wrong-tag':c.base=BASE
    if issue in ('wrong-count','merge','ancestry'):
        row=ROW|{'source_ref':'v1-6-g'+COMMIT};c.base=BASE;c.offset=5 if issue=='wrong-count' else 6
    if issue=='merge':c.merges=(COMMIT+'\n').encode()
    if issue=='ancestry':c.fail='merge-base'
    if issue=='fsck':c.fail='fsck'
    with pytest.raises(ValueError):m.capture(c,row)


def test_output_is_new_and_nonsymlink(tmp_path):
    (tmp_path/'existing').mkdir();(tmp_path/'link').symlink_to(tmp_path/'existing',target_is_directory=True)
    with pytest.raises(FileExistsError):m.new_path(tmp_path,tmp_path/'existing')
    with pytest.raises(ValueError):m.new_path(tmp_path,tmp_path/'link/new')
    with pytest.raises(ValueError):m.new_path(tmp_path,tmp_path.parent/'outside')
    assert m.new_path(tmp_path,tmp_path/'new') == tmp_path/'new'


def test_budget_failure_retained_and_remaining_skipped(tmp_path):
    holder=[]
    class Stops(FakeCollector):
        def run(self,repo,*args):
            if args[0]=='fetch':self.budget_stopped=True;raise ValueError('Batch byte limit exceeded')
            return super().run(repo,*args)
    def factory(output,**kwargs):
        c=Stops(output,**kwargs);holder.append(c);return c
    r=m.collect([ROW,ROW|{'source_ref':'v2-0-g'+COMMIT}],tmp_path/'capture',factory=factory)
    assert r['counts']=={'failed':1,'skipped-budget':1}
    assert holder[0].limits=={'timeout':45,'max_source':32*1024**2,'max_batch':128*1024**2}
    assert not r['source_cache_ready'] and not r['complete_corresponding_source']
