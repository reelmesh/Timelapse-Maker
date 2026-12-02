#!/usr/bin/env python3
"""Read-only Git tag/history metadata audit for the evaluated runtime graph."""
import argparse
from collections import Counter
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
MAX_JSON = 16 * 1024**2
MAX_COMMANDS = 2000
MAX_OUTPUT = 1024**2
MAX_HISTORY = 4096
spec = importlib.util.spec_from_file_location('runtime_git', ROOT/'packaging/collect-runtime-git.py')
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


def parse_ref(ref):
    if not isinstance(ref, str):
        raise ValueError('Git ref must be text')
    if re.fullmatch('[0-9a-f]{40}', ref):
        return None, 0, ref
    match = re.fullmatch(r'([^\s]+)-([0-9]+)-g([0-9a-f]{40})', ref)
    if not match or len(match[1]) > 240 or len(match[2]) > 8:
        raise ValueError('Expected full commit or bounded git-describe ref')
    return match[1], int(match[2]), match[3]


class Probe:
    def __init__(self, root=ROOT, *, timeout=10, maximum=MAX_COMMANDS):
        self.root, self.timeout, self.maximum = Path(root).resolve(), timeout, maximum
        self.commands = 0
        self.env = collector.git_environment()
        self.env.update(GIT_ALLOW_PROTOCOL='', GIT_OPTIONAL_LOCKS='0')

    def repository(self, value):
        path = Path(value).absolute()
        if path != path.resolve() or not path.is_relative_to(self.root) or not path.is_dir():
            raise ValueError('Repository must be a nonsymlink workspace directory')
        if (path/'objects/info/http-alternates').exists():
            raise ValueError('HTTP alternates rejected')
        alternates = path/'objects/info/alternates'
        if alternates.exists():
            if alternates.is_symlink() or alternates.stat().st_size > 65536:
                raise ValueError('Unsafe alternates metadata')
            for name in alternates.read_text().splitlines():
                target = (path/'objects'/name).absolute()
                resolved = target.resolve()
                if not resolved.is_relative_to(self.root) or not resolved.is_dir():
                    raise ValueError('Alternate store escapes workspace')
        return path

    def run(self, repo, *args):
        self.commands += 1
        if self.commands > self.maximum:
            raise ValueError('Git command budget exceeded')
        command = ['/usr/bin/git', '--no-lazy-fetch', '-c', 'core.hooksPath=/dev/null',
                   '-c', 'gc.auto=0', '-c', 'protocol.allow=never', '--git-dir='+str(repo), *args]
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            process = subprocess.Popen(command, env=self.env, stdout=out, stderr=err, start_new_session=True)
            started = time.monotonic()
            try:
                while process.poll() is None:
                    if out.tell()+err.tell() > MAX_OUTPUT:
                        raise ValueError('Git output bound exceeded')
                    if time.monotonic()-started > self.timeout:
                        raise TimeoutError('Git probe timeout')
                    time.sleep(.01)
                out.seek(0);err.seek(0)
                data,error = out.read(MAX_OUTPUT+1),err.read(MAX_OUTPUT+1)
                if len(data)+len(error)>MAX_OUTPUT:
                    raise ValueError('Git output bound exceeded')
                return process.returncode,data.decode('utf8','replace').strip(),error.decode('utf8','replace')[-1000:]
            finally:
                try:os.killpg(process.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                process.wait(timeout=3)


def inspect(probe, repository, ref):
    tag, offset, commit = parse_ref(ref)
    repo = probe.repository(repository)
    result = {'repository':str(repo),'commit':commit,'tag':tag,'offset':offset,
              'status':'commit-unavailable','source_cache_ready':False,'object_closure_reverified':False}
    code,actual,_ = probe.run(repo,'rev-parse','--verify',commit+'^{commit}')
    if code or actual!=commit:return result
    result['commit_present']=True
    code,shallow,_=probe.run(repo,'rev-parse','--is-shallow-repository')
    if code or shallow not in ('true','false'):
        result['status']='shallow-state-unverified';return result
    result['shallow']=shallow=='true'
    if not tag:
        result['status']='plain-commit-metadata-verified';return result
    if probe.run(repo,'check-ref-format','refs/tags/'+tag)[0]:
        result['status']='invalid-tag-name';return result
    code,tag_object,_=probe.run(repo,'show-ref','--verify','--hash','refs/tags/'+tag)
    if code:
        result['status']='tag-missing';return result
    result['tag_object']=tag_object
    code,base,_=probe.run(repo,'rev-parse','--verify','refs/tags/'+tag+'^{commit}')
    if code or not re.fullmatch('[0-9a-f]{40}',base):
        result['status']='tag-not-a-commit';return result
    result['tag_commit']=base
    if offset==0:
        result['status']='tag-history-metadata-verified' if base==commit else 'tag-commit-mismatch'
        return result
    if offset>MAX_HISTORY:
        result['status']='history-bound-exceeded';return result
    if result['shallow']:
        # shortcut: conservative for nonzero shallow refs; upgrade with explicit bounded parent/tree closure before staging.
        result['status']='shallow-history-unverified';return result
    code,_,_=probe.run(repo,'merge-base','--is-ancestor',base,commit)
    if code:
        result['status']='tag-ancestry-unverified';return result
    code,history,_=probe.run(repo,'rev-list','--parents','--max-count='+str(MAX_HISTORY+1),commit,'^'+base)
    if code:
        result['status']='history-unavailable';return result
    lines=history.splitlines() if history else []
    count=len(lines)
    if any(len(line.split())>2 for line in lines):
        result['status']='merge-history-offset-unverified';return result
    result['observed_offset']=count
    result['status']=('history-bound-exceeded' if count>MAX_HISTORY else
                      'tag-history-metadata-verified' if count==offset else 'tag-offset-mismatch')
    return result


def reconcile(mapping, probe):
    records, cache = [], {}
    for row in mapping['sources']:
        if row['kind'] not in ('git','git_repo'):continue
        if len(records)>=10000:raise ValueError('Git source count bound exceeded')
        result={k:row[k] for k in ('element','source_index','kind','ref','resolved_url')}
        material=row.get('material')
        if row.get('status')!='git-record-matched' or not material:
            result['status']='retained-identity-unmapped'
        else:
            _,_,commit=parse_ref(row['ref'])
            if material.get('url')!=row['resolved_url'] or material.get('commit')!=commit:
                raise ValueError('Mapped Git identity disagrees with source')
            key=material['repository'],row['ref']
            if key not in cache:cache[key]=inspect(probe,*key)
            result.update(cache[key])
        records.append(result)
    return {'schema':1,'scope':'Read-only Git tag/history metadata reconciliation',
            'source_count':len(records),'distinct_probes':len(cache),'git_commands':probe.commands,
            'counts':dict(Counter(r['status'] for r in records)),'sources':records,
            'network_used':False,'source_cache_ready':False,'runtime_rebuild_qualified':False,
            'complete_corresponding_source':False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mapping',type=Path,default=ROOT/'build-native-m7-offline/qualification/mapping-v2.json')
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    with args.mapping.open('rb') as f:raw=f.read(MAX_JSON+1)
    if len(raw)>MAX_JSON:raise ValueError('Mapping JSON bound exceeded')
    report=args.report.absolute()
    if report!=report.resolve() or not report.is_relative_to(ROOT) or report.exists():
        raise ValueError('Report must be a new nonsymlink workspace file')
    result=reconcile(json.loads(raw),Probe())
    result['mapping_sha256']=hashlib.sha256(raw).hexdigest()
    with report.open('x') as f:json.dump(result,f,indent=2);f.write('\n')
    print(json.dumps({'source_count':result['source_count'],'counts':result['counts'],'git_commands':result['git_commands']}))


if __name__=='__main__':main()
