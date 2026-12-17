import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile

import pytest

SPEC = importlib.util.spec_from_file_location('stage_projects', Path(__file__).parents[1]/'packaging/stage-runtime-projects.py')
stage = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(stage)


def archive(tmp_path, entries):
    path = tmp_path/'input.tar.gz'
    with tarfile.open(path, 'w:gz') as tar:
        for name, kind, value in entries:
            member = tarfile.TarInfo(name); member.mode = 0o755 if kind=='dir' else 0o644
            if kind == 'dir': member.type = tarfile.DIRTYPE
            elif kind == 'link': member.type = tarfile.SYMTYPE; member.linkname = value
            elif kind == 'hard': member.type = tarfile.LNKTYPE; member.linkname = value
            elif kind == 'fifo': member.type = tarfile.FIFOTYPE
            else: member.size = len(value)
            tar.addfile(member, io.BytesIO(value) if kind=='file' else None)
    return path, {'archive_root': 'project', 'size': path.stat().st_size,
                  'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def test_extract_preserves_internal_and_dangling_links(tmp_path):
    path, pin = archive(tmp_path, [('project','dir',None), ('project/docs/readme','file',b'hello'),
        ('project/sub','dir',None), ('project/sub/link','link','../docs/readme'),
        ('project/missing','link','not-present')])
    result = stage.extract_project(path, pin, tmp_path/'out')
    assert (tmp_path/'out/sub/link').readlink()==Path('../docs/readme')
    assert (tmp_path/'out/missing').is_symlink()
    assert (tmp_path/'out/docs/readme').read_bytes()==b'hello'
    assert len(result['symlinks'])==2


@pytest.mark.parametrize('entries', [
    [('project/../escape','file',b'bad')],
    [('/absolute','file',b'bad')],
    [('other/a','file',b'bad')],
    [('project/a','file',b'a'),('project/a','file',b'b')],
    [('project/a','link','../../escape')],
    [('project/a','link','/tmp/outside')],
    [('project/a','link','target'),('project/a/child','file',b'bad')],
    [('project/a','file',b'bad'),('project/a/child','file',b'bad')],
    [('project/a','link','b'),('project/b','link','c')],
    [('project/a','hard','project/b')],
    [('project/a','fifo',None)],
])
def test_reject_unsafe_archives(tmp_path, entries):
    path, pin = archive(tmp_path, entries)
    with pytest.raises(ValueError): stage.extract_project(path,pin,tmp_path/'out')
    assert not (tmp_path/'out').exists()


def test_archive_checksum_and_expansion_bounds(tmp_path, monkeypatch):
    path,pin=archive(tmp_path,[('project/a','file',b'abc')])
    with pytest.raises(ValueError,match='checksum'):stage.inspect_archive(path,pin|{'sha256':'0'*64})
    monkeypatch.setattr(stage,'MAX_EXPANDED',2)
    with pytest.raises(ValueError,match='expanded'):stage.inspect_archive(path,pin)


def test_does_not_overwrite_existing_destination(tmp_path):
    path,pin=archive(tmp_path,[('project/a','file',b'abc')]);out=tmp_path/'out';out.mkdir()
    (out/'keep').write_text('original')
    with pytest.raises(FileExistsError):stage.extract_project(path,pin,out)
    assert (out/'keep').read_text()=='original'


def test_patch_material_requires_before_patch_and_after_hashes(tmp_path):
    projects=tmp_path/'projects';gnome=projects/'gnome-build-meta';fd=projects/'freedesktop-sdk'
    raw=b'--- a/project.conf\n+++ b/project.conf\n@@ -1 +1 @@\n-before\n+after\n'
    patch=gnome/'patches/freedesktop-sdk/a.patch';patch.parent.mkdir(parents=True);patch.write_bytes(raw)
    fd.mkdir();(fd/'project.conf').write_bytes(b'before\n')
    h=lambda b:hashlib.sha256(b).hexdigest()
    records=[{'path':'patches/freedesktop-sdk/a.patch','sha256':h(raw),'files':[{'path':'project.conf','before_sha256':h(b'before\n'),'after_sha256':h(b'after\n')}]}]
    stage.apply_recorded_patches(tmp_path,projects,records)
    assert (fd/'project.conf').read_bytes()==b'after\n'
    with pytest.raises(ValueError,match='before/after'):stage.apply_recorded_patches(tmp_path,projects,records)


def test_config_uses_isolated_paths_empty_caches_and_no_recc(tmp_path):
    projects=tmp_path/'projects'
    names=['gnome-build-meta','freedesktop-sdk','buildstream_plugins-2.7.0','buildstream_plugins_community-2.4.0','buildstream-plugins','buildstream']
    for n in names:
        (projects/n).mkdir(parents=True)
        (projects/n/'project.conf').write_text('name: fixture\n')
    source=projects/'buildstream/src/buildstream/_workspaces.py';source.parent.mkdir(parents=True);source.write_text('BST_WORKSPACE_FORMAT_VERSION = 4\n')
    mapping=stage.configure(tmp_path)
    config=json.loads((tmp_path/'buildstream.conf').read_text())
    assert config['artifacts']=={'override-project-caches':True,'servers':[]}
    assert config['source-caches']==config['artifacts']
    assert config['projects']['gnome']['options']['recc']=='passthrough'
    assert config['scheduler']['builders']==config['build']['max-jobs']==1
    assert len(mapping)==5
    workspaces=json.loads((projects/'gnome-build-meta/.bst2/workspaces.yml').read_text())
    assert workspaces['format-version']==4
    assert all(Path(v['path']).is_relative_to(tmp_path) for v in workspaces['workspaces'].values())


def test_stage_rejects_existing_or_escaping_destination(tmp_path):
    with pytest.raises(ValueError,match='new directory'):stage.stage(tmp_path,tmp_path)
    with pytest.raises(ValueError,match='isolated'):stage.stage(tmp_path,tmp_path.parent/'outside-stage')


def test_regular_rejects_symlink_parent(tmp_path):
    (tmp_path/'real').mkdir();(tmp_path/'real/a').write_text('a');(tmp_path/'link').symlink_to('real')
    with pytest.raises(ValueError,match='traverses'):stage.regular(tmp_path,'link/a')


def test_junction_pin_must_match(tmp_path):
    (tmp_path/'junction.bst').write_text('sources:\n- ref: 1.0-0-g'+'a'*40+'\n')
    stage.check_junction_pin(tmp_path,'junction.bst','a'*40)
    with pytest.raises(ValueError,match='pin differ'):stage.check_junction_pin(tmp_path,'junction.bst','b'*40)


def test_extended_metadata_is_bounded_before_tar_parsing(tmp_path, monkeypatch):
    path=tmp_path/'pax.tar.gz'
    with tarfile.open(path,'w:gz',format=tarfile.PAX_FORMAT) as tar:
        member=tarfile.TarInfo('project/tiny');member.size=1
        member.pax_headers={'comment':'x'*8192}
        tar.addfile(member,io.BytesIO(b'x'))
    pin={'archive_root':'project','size':path.stat().st_size,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    monkeypatch.setattr(stage,'MAX_EXPANDED',1024)
    with pytest.raises(ValueError,match='expanded tar stream'):stage.inspect_archive(path,pin)


def test_patch_rejects_escaping_targets_before_execution(tmp_path, monkeypatch):
    projects=tmp_path/'projects';gnome=projects/'gnome-build-meta';fd=projects/'freedesktop-sdk'
    patch=gnome/'patches/freedesktop-sdk/a.patch';patch.parent.mkdir(parents=True)
    patch.write_bytes(b'--- a/../../escape\n+++ b/../../escape\n@@ -1 +1 @@\n-old\n+new\n')
    fd.mkdir();(fd/'project.conf').write_text('before\n')
    record={'path':'patches/freedesktop-sdk/a.patch','sha256':stage.sha(patch),
            'files':[{'path':'project.conf','before_sha256':stage.sha(fd/'project.conf'),'after_sha256':'0'*64}]}
    monkeypatch.setattr(stage.subprocess,'run',lambda *a,**k:pytest.fail('patch must not run'))
    with pytest.raises(ValueError):stage.apply_recorded_patches(tmp_path,projects,[record])
    assert (fd/'project.conf').read_text()=='before\n'


def supplemental_source(tmp_path):
    (tmp_path/'elements').mkdir();(tmp_path/'include').mkdir()
    (tmp_path/'include/aliases.yml').write_text('aliases:\n  gitlab: https://gitlab.com/\n')
    revision='a'*40
    (tmp_path/'elements/extra.bst').write_text('kind: junction\nsources:\n- kind: git_repo\n  url: gitlab:group/extra.git\n  ref: release-0-g'+revision+'\n')
    return {'revision':revision,'source_url':'https://gitlab.com/group/extra.git',
            'filename':'extra.tar.gz','url':'https://gitlab.com/group/extra/-/archive/'+revision+'/extra.tar.gz'}


def test_supplemental_junction_requires_source_and_archive_identity(tmp_path):
    record=supplemental_source(tmp_path)
    stage.check_supplemental_source(tmp_path,'extra.bst',record)
    for changed in ({'source_url':'https://gitlab.com/wrong/extra.git'},
                    {'url':'https://gitlab.com/wrong/archive.tar.gz'}, {'revision':'b'*40}):
        with pytest.raises(ValueError):stage.check_supplemental_source(tmp_path,'extra.bst',record|changed)


def test_supplemental_junction_rejects_unapplied_transformation(tmp_path):
    record=supplemental_source(tmp_path)
    p=tmp_path/'elements/extra.bst';p.write_text(p.read_text()+'- kind: patch_queue\n  path: patches/extra\n')
    with pytest.raises(ValueError,match='transformations'):stage.check_supplemental_source(tmp_path,'extra.bst',record)


def test_supplemental_manifest_is_explicit_and_hash_checked(tmp_path):
    path,pin=archive(tmp_path,[('project/project.conf','file',b'name: extra\n')])
    record=pin|{'filename':path.name,'name':'extra','revision':'a'*40}
    manifest=tmp_path/'junctions.json'
    value={'local_directory':'.','junctions':[{'element':'extra.bst','archive':record}]}
    manifest.write_text(json.dumps(value))
    items,directory=stage.supplemental_junctions(tmp_path,manifest,['original'])
    assert len(items)==1 and directory==tmp_path
    assert stage.supplemental_junctions(tmp_path,None,['original'])==([],None)
    with pytest.raises(ValueError,match='Duplicate'):stage.supplemental_junctions(tmp_path,manifest,['extra'])
    value['junctions'][0]['archive']['sha256']='0'*64;manifest.write_text(json.dumps(value))
    with pytest.raises(ValueError,match='checksum'):stage.supplemental_junctions(tmp_path,manifest,['original'])


def test_supplemental_workspace_cannot_replace_existing(tmp_path):
    with pytest.raises(ValueError,match='replaces'):stage.configure(tmp_path,{'freedesktop-sdk.bst':'other'})
