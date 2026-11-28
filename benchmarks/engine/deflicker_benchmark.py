"""Guarded installed CPU analysis check on 115 original photos and one million scalar samples."""
import argparse
import json
import math
import os
from pathlib import Path
import threading
import time

from gui_catalog_benchmark import inventory, process_memory, read_kib, stop_reason


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    if source == output or source in output.parents or output in source.parents:
        parser.error('Results must be outside original photos')
    output.mkdir(parents=True, exist_ok=False)
    from timelapse_maker import deflicker as module
    from timelapse_maker.deflicker import HEADER, SAMPLE, GAIN, analyze_sequence, write_corrections, with_exposure
    from timelapse_maker.engine import RenderSettings, scan_tree
    from timelapse_maker.native import still_preview_command
    from timelapse_maker.runner import FFmpegRunner
    assert module.__file__.startswith('/app/'), module.__file__
    assert os.environ.get('TIMELAPSE_MEMORY_MIB') == '2048'
    before = inventory(source)
    sequence = next(s for s in scan_tree(source) if s.frame_count == 115 and s.first_number == 1290001)
    stop = threading.Event(); errors = []; runner = None; phase = 'start'; peaks = {}; minimum_available = float('inf')
    started = time.monotonic()
    def monitor():
        nonlocal minimum_available
        try:
            while not stop.wait(.05):
                _, total, swap, _ = process_memory(os.getpid())
                available = read_kib(Path('/proc/meminfo'), {'MemAvailable'})['MemAvailable']
                minimum_available = min(minimum_available, available)
                peaks[phase] = max(peaks.get(phase, 0), total)
                reason = stop_reason(total, available)
                if not total: reason = 'Memory monitor unavailable'
                if swap: reason = 'Unexpected swap use'
                if time.monotonic() - started > 240: reason = '240-second deadline'
                if reason:
                    errors.append(reason)
                    if runner: runner.cancel()
                    return
        except Exception as error:
            errors.append(str(error))
            if runner: runner.cancel()
    watcher = threading.Thread(target=monitor); watcher.start(); runs = []
    try:
        for region in (None, (64,64,512,512)):
            phase = 'full_frame' if region is None else 'reference_area'
            runner = FFmpegRunner(); begin = time.monotonic()
            with analyze_sequence(sequence, RenderSettings(), output/'cache', runner, region=region) as analysis:
                elapsed = time.monotonic()-begin
                curve = analysis.samples.parent/'correction.ptm'
                summary = write_corrections(analysis.samples, curve, window=25, strength=.7, cancelled=lambda: bool(errors))
                values = list(SAMPLE.iter_unpack(analysis.samples.read_bytes()[HEADER.size:]))
                corrections = [v[0] for v in GAIN.iter_unpack(curve.read_bytes()[HEADER.size:])]
                assert len(values) == len(corrections) == 115
                assert all(math.isfinite(v) and abs(v)<=1 for v in corrections)
                # Exercise the installed correction path on the beginning, middle and end.
                for i in (0,57,114):
                    runner = FFmpegRunner()
                    path = output/f'{phase}-{i}.png'
                    assert runner.run(with_exposure(still_preview_command(sequence.frames[i],path),curve,start=i)) == 0
                    assert path.stat().st_size > 0
                runs.append({'region':region, 'analysis_seconds':elapsed, 'frames_per_second':115/elapsed,
                             'source_signature':analysis.source_signature, 'summary':summary,
                             'analysis_bytes':analysis.samples.stat().st_size,'curve_bytes':curve.stat().st_size,
                             'brightness_and_confidence':values,'correction_stops':corrections})
            assert not list((output/'cache').glob('deflicker-*'))
            assert not errors, errors
        phase = 'million_samples'; count = 1_000_000
        samples = output/'million.ptm'; curve = output/'million-curve.ptm'
        with samples.open('wb') as f:
            f.write(HEADER.pack(b'PTMLUMA1',count,SAMPLE.size))
            for i in range(count): f.write(SAMPLE.pack(-3+i*1e-8,1))
        begin = time.monotonic()
        summary = write_corrections(samples,curve,window=301,strength=1,cancelled=lambda:bool(errors))
        elapsed = time.monotonic()-begin; maximum = 0
        with curve.open('rb') as f:
            f.seek(HEADER.size)
            for _ in range(count): maximum = max(maximum,abs(GAIN.unpack(f.read(GAIN.size))[0]))
        assert maximum < 1e-8 and summary['frames']==count
        million = {'frames':count,'seconds':elapsed,'maximum_ramp_correction_stops':maximum,
                   'samples_bytes':samples.stat().st_size,'curve_bytes':curve.stat().st_size}
        samples.unlink();curve.unlink()
        assert not errors,errors
        after = inventory(source); assert before==after
    finally:
        stop.set();watcher.join()
    assert not errors, errors
    report={'installed_module':module.__file__,'source':str(source),'inventory_before':before,'inventory_after':after,
            'runs':runs,'million_samples':million,'phase_peak_mib':{p:v/1024 for p,v in peaks.items()},
            'minimum_host_available_mib':minimum_available/1024,'guard_errors':errors,'cleanup_verified':True,
            'elapsed_seconds':time.monotonic()-started,
            'limitations':['The reference area is a test fixture, not a user-approved stable region.',
                           'These checks exercise the CPU foundation, not GUI controls, GPU correction or artistic acceptance.']}
    (output/'results.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:report[k] for k in ('million_samples','phase_peak_mib','minimum_host_available_mib','guard_errors','elapsed_seconds')}),flush=True)


if __name__=='__main__':main()
