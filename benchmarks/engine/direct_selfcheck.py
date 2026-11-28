#!/usr/bin/env python3
"""Exercise native ownership and sequence boundaries, optionally under sanitizers."""
import argparse
import json
from pathlib import Path
import subprocess as sp
import tempfile
import time


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--binary',type=Path,required=True)
    p.add_argument('--sequence-info',type=Path,required=True)
    p.add_argument('--results',type=Path,required=True)
    args=p.parse_args()
    seq=json.loads(args.sequence_info.read_text())
    checks=[]
    def run(command,expected=0):
        r=sp.run([str(x) for x in command],capture_output=True)
        assert r.returncode==expected,(r.returncode,r.stderr.decode())
        assert b'ERROR: AddressSanitizer' not in r.stderr and b'runtime error:' not in r.stderr and b'LeakSanitizer' not in r.stderr,r.stderr
        return r
    with tempfile.TemporaryDirectory(prefix='ptm-direct-check-') as folder:
        root=Path(folder);output=root/'cycles.mov'
        command=[args.binary,seq['pattern'],seq['start'],2,6,output,6]
        run(command)
        hashes=run(['ffmpeg','-v','error','-i',output,'-f','framemd5','-']).stdout.decode()
        hashes=[line.rsplit(',',1)[1].strip() for line in hashes.splitlines() if not line.startswith('#')]
        assert len(hashes)==6 and hashes[0]!=hashes[1] and hashes==hashes[:2]*3
        checks.append('exact two-frame boundary repeated three times')
        before=output.read_bytes();run(command,1);assert before==output.read_bytes()
        checks.append('existing output preserved')
        invalid=root/'bad0001.JPG';invalid.write_bytes(b'bad image')
        run([args.binary,root/'bad%04d.JPG',1,1,1,root/'invalid.mov',1],1)
        assert not list(root.glob('*.partial.mov'))
        checks.append('corrupt input clean failure')
        run([args.binary,seq['pattern'],seq['start'],2,1,root/'missing'/'output.mov',1],1)
        checks.append('unwritable destination clean failure')
        cancel=root/'cancel.mov'
        with tempfile.TemporaryFile() as log:
            process=sp.Popen([str(x) for x in [args.binary,seq['pattern'],seq['start'],2,10000,cancel,6]],stdout=sp.DEVNULL,stderr=log)
            try:
                deadline=time.monotonic()+10
                while not Path(str(cancel)+'.partial.mov').exists() and process.poll() is None:
                    assert time.monotonic()<deadline
                    time.sleep(.01)
                process.terminate();assert process.wait(timeout=5)==130
                log.seek(0);text=log.read()
                assert b'ERROR: AddressSanitizer' not in text and b'runtime error:' not in text and b'LeakSanitizer' not in text,text
                assert not cancel.exists() and not Path(str(cancel)+'.partial.mov').exists()
            finally:
                if process.poll() is None:process.kill()
                process.wait()
        checks.append('cooperative cancellation releases ownership and partial output')
    args.results.write_text(json.dumps({'binary':args.binary.name,'checks_passed':checks},indent=2)+'\n')
    print(f'{len(checks)} direct-library ownership/boundary checks passed ({args.binary.name}).')


if __name__=='__main__':main()
