import importlib.util
from pathlib import Path
import subprocess

import pytest

spec=importlib.util.spec_from_file_location('history',Path(__file__).parents[1]/'packaging/reconcile-runtime-history.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)


def git(repo,*args):
    return subprocess.check_output(['/usr/bin/git','-C',str(repo),*args],stderr=subprocess.DEVNULL,text=True).strip()


@pytest.fixture
def repo(tmp_path):
    p=tmp_path/'repo';p.mkdir();git(p,'init','--quiet');git(p,'config','user.name','test');git(p,'config','user.email','test@example.invalid')
    (p/'file').write_text('one');git(p,'add','file');git(p,'commit','--quiet','-m','one')
    first=git(p,'rev-parse','HEAD');git(p,'tag','-a','v1','-m','v1')
    (p/'file').write_text('two');git(p,'commit','--quiet','-am','two')
    return p,p/'.git',first,git(p,'rev-parse','HEAD')


@pytest.mark.parametrize('value',['short','v1-0-gabc','v1-x-g'+'a'*40,'v1-000000000-g'+'a'*40,None])
def test_invalid_refs(value):
    with pytest.raises(ValueError):m.parse_ref(value)


def test_zero_offset_annotated_tag_and_missing_tag(repo,tmp_path):
    _,bare,first,_=repo;p=m.Probe(tmp_path)
    result=m.inspect(p,bare,'v1-0-g'+first)
    assert result['status']=='tag-history-metadata-verified'
    assert result['tag_object']!=first and result['tag_commit']==first
    assert not result['source_cache_ready'] and not result['object_closure_reverified']
    assert m.inspect(p,bare,'missing-0-g'+first)['status']=='tag-missing'


def test_tag_commit_and_offset_mismatch(repo,tmp_path):
    _,bare,first,second=repo;p=m.Probe(tmp_path)
    assert m.inspect(p,bare,'v1-0-g'+second)['status']=='tag-commit-mismatch'
    assert m.inspect(p,bare,'v1-2-g'+second)['status']=='tag-offset-mismatch'
    assert m.inspect(p,bare,'v1-1-g'+second)['status']=='tag-history-metadata-verified'


def test_shallow_zero_offset_can_pass_nonzero_is_unverified(repo,tmp_path):
    _,bare,first,second=repo;(bare/'shallow').write_text(second+'\n')
    p=m.Probe(tmp_path)
    assert m.inspect(p,bare,'v1-1-g'+second)['status']=='shallow-history-unverified'
    assert m.inspect(p,bare,'v1-0-g'+first)['status']=='tag-history-metadata-verified'


def test_commit_only_and_absent(repo,tmp_path):
    _,bare,first,_=repo;p=m.Probe(tmp_path)
    assert m.inspect(p,bare,first)['status']=='plain-commit-metadata-verified'
    assert m.inspect(p,bare,'a'*40)['status']=='commit-unavailable'


def test_deduplicate_and_retain_unmapped(repo,tmp_path):
    _,bare,first,_=repo
    row={'element':'a.bst','source_index':0,'kind':'git_repo','ref':'v1-0-g'+first,'resolved_url':'https://example.test/repo','status':'git-record-matched','material':{'repository':str(bare),'commit':first,'url':'https://example.test/repo'}}
    result=m.reconcile({'sources':[row,row|{'element':'b.bst'},row|{'status':'unmapped','element':'c.bst'}]},m.Probe(tmp_path))
    assert result['source_count']==3 and result['distinct_probes']==1
    assert result['counts']=={'tag-history-metadata-verified':2,'retained-identity-unmapped':1}
    row['material']['commit']='b'*40
    with pytest.raises(ValueError,match='identity'):m.reconcile({'sources':[row]},m.Probe(tmp_path))


def test_repository_and_alternate_boundaries(repo,tmp_path):
    _,bare,_,_=repo;p=m.Probe(tmp_path)
    link=tmp_path/'linked';link.symlink_to(bare,target_is_directory=True)
    with pytest.raises(ValueError):p.repository(link)
    alt=bare/'objects/info/alternates';alt.write_text('/tmp\n')
    with pytest.raises(ValueError):p.repository(bare)
    alt.unlink();(bare/'objects/info/http-alternates').write_text('https://example.test/objects')
    with pytest.raises(ValueError):p.repository(bare)


def test_command_and_history_bounds(repo,tmp_path):
    _,bare,first,second=repo
    with pytest.raises(ValueError,match='budget'):m.inspect(m.Probe(tmp_path,maximum=1),bare,first)
    assert m.inspect(m.Probe(tmp_path),bare,'v1-4097-g'+second)['status']=='history-bound-exceeded'


def test_invalid_tag_does_not_become_revision_expression(repo,tmp_path):
    _,bare,first,_=repo
    assert m.inspect(m.Probe(tmp_path),bare,'bad..tag-0-g'+first)['status']=='invalid-tag-name'


def test_merge_history_does_not_claim_dulwich_offset(repo,tmp_path):
    work,bare,first,second=repo
    branch=git(work,'branch','--show-current');git(work,'checkout','--quiet','-b','side',first)
    (work/'side').write_text('side');git(work,'add','side');git(work,'commit','--quiet','-m','side')
    git(work,'checkout','--quiet',branch);git(work,'merge','--quiet','--no-ff','side','-m','merge')
    tip=git(work,'rev-parse','HEAD')
    assert m.inspect(m.Probe(tmp_path),bare,'v1-3-g'+tip)['status']=='merge-history-offset-unverified'
