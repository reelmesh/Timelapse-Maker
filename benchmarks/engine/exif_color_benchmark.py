"""Compare EXIF-tag normalization with the previous renderer, inside the existing resource guards."""
from collections import deque
from pathlib import Path
import argparse
import hashlib
import json
import os
import subprocess
import time

from gui_catalog_benchmark import inventory


def decoded_hashes(path):
    result = subprocess.run([
        'ffmpeg', '-v', 'error', '-nostdin', '-threads', '2', '-i', str(path),
        '-map', '0:v:0', '-pix_fmt', 'yuv422p10le', '-c:v', 'rawvideo', '-threads', '2',
        '-f', 'framemd5', 'pipe:1'], capture_output=True, text=True, check=True, timeout=120)
    assert not result.stderr, result.stderr
    rows = [line.split(',') for line in result.stdout.splitlines() if line and not line.startswith('#')]
    assert 0 < len(rows) <= 32
    return [row[-1].strip() for row in rows]


def metadata(path):
    probe = subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(path)], timeout=30)
    stream = json.loads(probe)['streams'][0]
    keys = ('codec_name', 'profile', 'pix_fmt', 'width', 'height', 'color_primaries',
            'color_transfer', 'color_space', 'color_range', 'sample_aspect_ratio', 'r_frame_rate')
    return {key: stream.get(key) for key in keys}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--baseline', type=Path, required=True)
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    assert source != output and source not in output.parents and output not in source.parents
    assert os.environ['TIMELAPSE_MEMORY_MIB'] == '2048'
    from timelapse_maker.combined import combined_path, render_combined
    from timelapse_maker.deflicker import ExposureSession
    from timelapse_maker.engine import RenderSettings, Sequence, TimingMap
    from timelapse_maker.native import native_command
    from timelapse_maker.project import Project, SequenceRef, Crop, Timing
    from timelapse_maker.runner import FFmpegRunner
    output.mkdir(parents=True, exist_ok=False)
    before = inventory(source)
    clips = [Sequence(source, prefix, '.JPG', 1, 4,
                      tuple(source / f'{prefix}{i:04}.JPG' for i in range(1, 9))) for prefix in ('P128', 'P135')]
    def source_hashes():
        result = {}
        for clip in clips:
            for path in clip.frames:
                with path.open('rb') as handle: result[path.name] = hashlib.file_digest(handle, 'sha256').hexdigest()
        return result
    originals = source_hashes()
    refs = tuple(map(SequenceRef.of, clips))
    project = Project(settings=RenderSettings(codec_id='prores_mov', scale='4k'), combine_sequences=True,
        selected_sequences=tuple(reversed(refs)),
        crops=tuple((ref, Crop(True, 240 + i*16, 140, 4096, 2304)) for i, ref in enumerate(refs)),
        timings=tuple((ref, Timing(trim_start=1, trim_end=6, hold_seconds=2/24,
            deflicker_enabled=True, deflicker_strength=.5 + i*.1, deflicker_window=5)) for i, ref in enumerate(refs)))
    expected = sum(TimingMap(project.settings_for(ref), 8).output_frames for ref in refs)
    assert expected == 16
    candidate = os.environ['TIMELAPSE_RENDERER']
    rows = []
    for backend in ('cpu', 'cuda'):
        os.environ['TIMELAPSE_BACKEND'] = backend
        paths = {}; logs = deque(maxlen=100); start = time.monotonic()
        for version, renderer in (('baseline', str(args.baseline.resolve())), ('candidate', candidate)):
            os.environ['TIMELAPSE_RENDERER'] = renderer
            folder = output/backend/version
            print(f'Starting {backend} {version}: 4K ProRes + Deflicker', flush=True)
            assert render_combined(project, clips, folder, FFmpegRunner(), folder/'cache', log=logs.append) == 0, list(logs)
            assert not list((folder/'cache').iterdir()) and not list(folder.glob('.ptm-job-*'))
            paths[version] = combined_path(project, folder)
        old, new = (metadata(paths[key]) for key in ('baseline', 'candidate'))
        assert old['color_primaries'] is None and old['color_transfer'] is None, old
        assert new['color_primaries'] == 'bt709' and new['color_transfer'] == 'iec61966-2-1', new
        assert {k:v for k,v in old.items() if k not in ('color_primaries','color_transfer')} == {
            k:v for k,v in new.items() if k not in ('color_primaries','color_transfer')}
        actual = decoded_hashes(paths['candidate'])
        assert len(actual) == expected and actual == decoded_hashes(paths['baseline'])
        separate = []
        for index, clip in enumerate(project.ordered_sequences(clips)):
            settings = project.settings_for(SequenceRef.of(clip)); session = ExposureSession()
            path = output/backend/f'separate-{index}.mov'; cache = output/backend/'separate-cache'
            try:
                session.prepare(clip, settings, cache, FFmpegRunner())
                assert FFmpegRunner().run(native_command(clip, settings, path, [], exposure=session), on_log=logs.append) == 0, list(logs)
                assert metadata(path) == new
                separate.extend(decoded_hashes(path))
            finally:
                session.close()
            assert not list(cache.iterdir())
        assert actual == separate
        rows.append(dict(backend=backend, seconds=time.monotonic()-start, frames=expected,
                         baseline_metadata=old, candidate_metadata=new, decoded_pixel_hashes=actual,
                         baseline_and_separate_pixels_equal=True))
        print(json.dumps(rows[-1]), flush=True)
    after = inventory(source)
    assert after == before and source_hashes() == originals
    assert not list(output.rglob('.ptm-job-*'))
    (output/'results.json').write_text(json.dumps(dict(rows=rows, source_before=before, source_after=after,
        selected_source_sha256=originals), indent=2) + '\n')


if __name__ == '__main__':
    main()
