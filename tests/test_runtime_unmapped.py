import hashlib
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('unmapped', Path(__file__).resolve().parents[1]/'packaging/reconcile-runtime-unmapped.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)


def run(tmp_path, kind, config, ref, *, aliases=None, archives=(), git=(), oci=(), members=None):
    project = tmp_path/'projects'/'example'; project.mkdir(parents=True, exist_ok=True)
    source = {'element':'x.bst','source_index':0,'kind':kind,'config':config,'ref':ref,'status':'unmapped',
              'project_directory':str(project),'resolved_url':None}
    data = {'example':{'aliases':aliases or {},'members':members or {},'sha256':'archive'}}
    return m.reconcile({'sources':[source]},data,{'archives':list(archives)}, {'sources':list(git)},
                       {'relationships':[]},{'images':list(oci)},tmp_path)['records'][0]


@pytest.mark.parametrize('kind', ['cpan','pypi'])
def test_specialized_archive_url_and_hash(tmp_path, kind):
    ref={'suffix':'a/pkg.tar.gz','sha256sum':'a'*64}
    config={('index' if kind=='cpan' else 'url'):'mirror:'}
    row=run(tmp_path,kind,config,ref,aliases={'mirror':'https://host/'},
            archives=[{'url':'https://host/a/pkg.tar.gz','sha256':'a'*64,'status':'verified'}])
    assert row['status']=='archive-record-matched'


def test_wrong_host_same_hash_not_match(tmp_path):
    row=run(tmp_path,'pypi',{'url':'https://host/'},{'suffix':'pkg','sha256sum':'a'*64},
            archives=[{'url':'https://other/pkg','sha256':'a'*64,'status':'verified'}])
    assert row['status']=='unresolved'


def test_anitya_literal_version(tmp_path):
    row=run(tmp_path,'anitya',{'url':'mirror:pkg-{version}.tar.xz'},
            {'version':'1.2','sha256sum':'a'*64},aliases={'mirror':'https://host/'},
            archives=[{'url':'https://host/pkg-1.2.tar.xz','sha256':'a'*64,'status':'verified'}])
    assert row['status']=='archive-record-matched'


def test_cargo_mixed_gap_visible(tmp_path):
    ref=[{'kind':'registry','name':'lib','version':'1','sha':'a'*64},
         {'kind':'git','repo':'https://git/','commit':'b'*40}]
    row=run(tmp_path,'cargo2',{'url':'crates:crates/'},ref,aliases={'crates':'https://static.crates.io/'},
            archives=[{'url':'https://static.crates.io/crates/lib/lib-1.crate','sha256':'a'*64,'status':'verified'}])
    assert row['status']=='unresolved' and row['matched_identities']==1 and row['total_identities']==2
    assert row['missing_identities']==[{'git_url':'https://git/','commit':'b'*40}]


@pytest.mark.parametrize('kind', ['git_module','go_module'])
def test_plugin_git_identity(tmp_path, kind):
    ref={'git-ref':'a'*40} if kind=='go_module' else 'a'*40
    row=run(tmp_path,kind,{'url':'gh:owner/repo.git','path':'sub'},ref,aliases={'gh':'https://github.com/'},
            git=[{'url':'https://github.com/owner/repo.git','commit':'a'*40,'status':'verified'}])
    assert row['status']=='git-record-matched'
    assert 'staging' in row['reason']


def test_oci_requires_repository_and_digest(tmp_path):
    row=run(tmp_path,'docker',{'url':'registry:repo'},'a'*64,aliases={'registry':'https://registry/namespace/'},
            oci=[{'reference':'sha256:'+'a'*64,'repository':'namespace/repo'}])
    assert row['status']=='oci-record-matched'
    row=run(tmp_path,'docker',{'url':'registry:wrong'},'a'*64,aliases={'registry':'https://registry/namespace/'},
            oci=[{'reference':'sha256:'+'a'*64,'repository':'namespace/repo'}])
    assert row['status']=='unresolved'


def test_local_exact_bytes_modes_and_extra_files(tmp_path):
    p=tmp_path/'patches';p.mkdir();(p/'a').write_bytes(b'patch');(p/'a').chmod(0o644)
    material={'sha256':'archive','members':{
      'patches':{'kind':'directory','mode':0o755},
      'patches/a':{'kind':'file','mode':0o644,'bytes':5,'sha256':hashlib.sha256(b'patch').hexdigest()}}}
    assert m.local_proof(tmp_path,'patches',material)
    (p/'a').chmod(0o755);assert m.local_proof(tmp_path,'patches',material) is None
    (p/'a').chmod(0o644);(p/'extra').touch();assert m.local_proof(tmp_path,'patches',material) is None


def test_local_symlink_target_and_escape(tmp_path):
    (tmp_path/'link').symlink_to('target')
    material={'sha256':'archive','members':{'link':{'kind':'symlink','mode':0o777,'target':'target'}}}
    assert m.local_proof(tmp_path,'link',material)
    material['members']['link']['target']='other';assert m.local_proof(tmp_path,'link',material) is None
    with pytest.raises(ValueError):m.local_proof(tmp_path,'../escape',material)


def test_missing_alias_stays_unresolved(tmp_path):
    assert run(tmp_path,'pypi',{'url':'unknown:'},{'suffix':'pkg','sha256sum':'a'*64})['status']=='unresolved'


def test_new_workspace_report_only(tmp_path):
    root=tmp_path/'root';root.mkdir()
    assert m.report_path(root,root/'new.json')==root/'new.json'
    (root/'exists').touch()
    (root/'link').symlink_to(tmp_path,target_is_directory=True)
    for path in [root/'exists',tmp_path/'outside.json',root/'link'/'x.json']:
        with pytest.raises(ValueError):m.report_path(root,path)


def test_project_inline_aliases_are_read_and_override_includes(tmp_path):
    import io
    import tarfile
    archive_path=tmp_path/'project.tar.gz'
    files={'project.conf':b'name: extra\naliases:\n  cpan: https://cpan.metacpan.org/\n',
           'include/aliases.yml':b'aliases:\n  cpan: https://old.example/\n'}
    with tarfile.open(archive_path,'w:gz') as archive:
        for name,data in files.items():
            member=tarfile.TarInfo('project/'+name);member.size=len(data);member.mode=0o644
            archive.addfile(member,io.BytesIO(data))
    record={'archive_root':'project','size':archive_path.stat().st_size,'sha256':m.stager.sha(archive_path)}
    material=m.project_archive(archive_path,record)
    assert material['aliases']['cpan']=='https://cpan.metacpan.org/'


def test_supplement_admits_only_verified_exact_git_identity(tmp_path):
    valid={'url':'https://github.com/example/project.git','commit':'a'*40,'status':'verified','git_fsck_verified':True}
    assert m.supplemental_git({'sources':[valid,{'status':'failed'}]})==[valid]
    with pytest.raises(ValueError):m.supplemental_git({'sources':[valid|{'git_fsck_verified':False}]})
    with pytest.raises(ValueError):m.supplemental_git({'sources':[valid|{'commit':'short'}]})
    row=run(tmp_path,'git_repo',{'url':valid['url']},valid['commit'],git=m.supplemental_git({'sources':[valid]}))
    assert row['status']=='git-record-matched'
