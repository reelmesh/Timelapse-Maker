#!/usr/bin/env python3
"""Small edge-case checks; run after building the two prototypes."""
import argparse
from pathlib import Path
import subprocess as sp
import tempfile


def main():
    p=argparse.ArgumentParser()
    p.add_argument('build',type=Path)
    p.add_argument('--sanitized',action='store_true')
    args=p.parse_args()
    languages=['cpp','rust']+(['cpp-sanitized'] if args.sanitized else [])
    count=0
    with tempfile.TemporaryDirectory(prefix='ptm-check-') as temp:
        source=Path(temp)/'input.rgb'
        for sw,sh,dw,dh in [(2,2,2,2),(31,23,17,7),(9,5,33,29)]:
            data=bytes((i*37+11)%256 for i in range(sw*sh*3))
            source.write_bytes(data)
            expected=None
            for lang in languages:
                for workers in [1,6,64]:
                    cmd=[str(args.build/lang),str(source),'-',*map(str,(sw,sh,dw,dh,workers,1,0))]
                    run=sp.run(cmd,capture_output=True,check=True)
                    assert len(run.stdout)==dw*dh*3
                    if expected is None:expected=run.stdout
                    assert expected==run.stdout,(lang,workers)
                    cmd[1]='-';cmd[-2]='3'
                    run=sp.run(cmd,input=data*3,capture_output=True,check=True)
                    assert run.stdout==expected*3
                    count+=2
                for dims,content in [((0,sh,dw,dh),data),((sw,sh,dw,dh),data[:-1])]:
                    cmd=[str(args.build/lang),'-','none',*map(str,(*dims,1,1,0))]
                    run=sp.run(cmd,input=content,capture_output=True)
                    assert run.returncode!=0
                    count+=1
    print(f'{count} edge/stream/input checks passed across {languages}')


if __name__=='__main__':main()
