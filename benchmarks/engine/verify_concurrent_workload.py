"""After GUI exit, compare exports and displayed pixels with isolated native runs."""
from dataclasses import replace
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import uuid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('gui', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    report = json.loads((args.gui/'results.json').read_text())
    workload = report.get('export_workflow') or report['concurrent_workload']
    assert report['completed'] and workload['completed']
    args.output.mkdir(exist_ok=False)
    from timelapse_maker import native
    from timelapse_maker.runner import FFmpegRunner
    assert native.__file__.startswith('/app/')
    runner = FFmpegRunner()
    result = {'completed': False, 'exports': [], 'preview': []}

    def invoke(command):
        completed = subprocess.run(command, capture_output=True, text=True, check=True, timeout=60)
        assert not completed.stderr, completed.stderr
        return completed.stdout

    def packet_digest(path):
        text = invoke(['ffmpeg', '-v', 'error', '-nostdin', '-i', str(path), '-map', '0:v:0',
                       '-c', 'copy', '-f', 'framemd5', 'pipe:1'])
        rows = [line.strip() for line in text.splitlines() if line and not line.startswith('#')]
        assert len(rows) == 115
        return hashlib.sha256('\n'.join(rows).encode()).hexdigest()

    try:
        calls = [r for r in workload['calls'] if r['kind']=='encode' and r['returncode']==0]
        assert len(calls) == 2
        curves = {hashlib.sha256(Path(r['saved_curve']).read_bytes()).hexdigest() for r in calls}
        assert len(curves) == 1
        result['analysis_curves_equal'] = True
        for row in calls:
            command = row['command'].copy()
            backend = command[command.index('--backend')+1]
            original = Path(command[command.index('--output')+1])
            destination = args.output/(backend+'.mov')
            for flag, value in {'--output': destination, '--temporary': args.output/('.ptm-job-'+uuid.uuid4().hex)/destination.name,
                                '--exposure-file': row['saved_curve']}.items():
                command[command.index(flag)+1] = str(value)
            logs = []
            assert runner.run(command, on_log=logs.append) == 0, logs
            digest = packet_digest(original)
            assert digest == packet_digest(destination), backend
            streams = []
            for path in (original, destination):
                data = json.loads(invoke(['ffprobe', '-v', 'error', '-err_detect', 'explode', '-threads', '2',
                                         '-count_frames', '-select_streams', 'v:0', '-show_streams', '-of', 'json', str(path)]))
                stream = data['streams'][0]
                assert int(stream['nb_read_frames']) == 115 and stream['pix_fmt'] == 'yuv422p10le'
                assert (stream['width'], stream['height'], stream['r_frame_rate']) == (3840,2160,'24/1')
                streams.append(stream)
            result['exports'].append(dict(backend=backend, encoded_packets_equal=True, packet_digest=digest,
                                          streams=streams, command=command, logs=logs))
            print(json.dumps({'verified_export': backend}), flush=True)
        result['preview'] = verify_preview(report, calls[0]['saved_curve'], args.output, runner)
        result['completed'] = True
    except Exception as error:
        result['failure'] = str(error)
    finally:
        runner.cancel()
        result['job_cleanup'] = not list(args.output.rglob('.ptm-job-*'))
        (args.output/'results.json').write_text(json.dumps(result,indent=2)+'\n')
    assert result['completed'] and result['job_cleanup'], result.get('failure')


def verify_preview(report, curve, output, runner):
    from timelapse_maker import native
    from timelapse_maker.deflicker import with_exposure
    from timelapse_maker.engine import scan_tree
    from timelapse_maker.playback import HEADER
    verified = []
    sequence = next(s for s in scan_tree(Path(report['source'])) if s.first_number==1290001 and s.frame_count==115)
    assert set(report['preview_pixel_samples']) == {'0','57','114'}
    for key, sample in report['preview_pixel_samples'].items():
        index = int(key)
        part = replace(sequence, first_number=sequence.first_number+index, frames=sequence.frames[index:index+1])
        path = output/(key+'.ptmcache')
        command = with_exposure(native.playback_cache_command(part,path), curve, start=index)
        command[command.index('--backend')+1] = report['preview_backend']
        logs = []
        assert runner.run(command, on_log=logs.append) == 0, logs
        with path.open('rb') as stream:
            magic, version, sw, sh, width, height, count = HEADER.unpack(stream.read(HEADER.size))
            assert (magic,version,count,sw,sh)==(b'PTMCACHE',1,1,4592,2584)
            assert (width,height,width*3)==(sample['width'],sample['height'],sample['rowstride'])
            pixels = stream.read(width*height*3)
            assert len(pixels)==width*height*3 and not stream.read(1)
            assert hashlib.sha256(pixels).hexdigest()==sample['sha256']
        verified.append(dict(index=index, pixels_equal=True, sha256=sample['sha256']))
    return verified


if __name__ == '__main__':
    main()
