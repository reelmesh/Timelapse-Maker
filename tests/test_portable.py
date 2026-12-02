"""Core behavior checked on each OS without GTK, codecs or a GPU."""
from timelapse_maker.operations import missing_source_paths, scan_project
from pathlib import Path
import subprocess
import sys

from timelapse_maker.engine import RenderSettings, ffmpeg_command, find_sequences
from timelapse_maker.project import Crop, Project, SequenceRef, load_project, save_project
from timelapse_maker.relink import capture_sources, review_relink, apply_relink
from timelapse_maker.runner import FFmpegRunner


def test_core_imports_do_not_require_gui():
    script = '''
import importlib, sys
class NoGUI:
    def find_spec(self, name, *args):
        if name.split('.')[0] in {'gi', 'cairo'}:
            raise AssertionError('headless operation imported ' + name)
sys.meta_path.insert(0, NoGUI())
sys.path.insert(0, sys.argv[1])
for module in ('engine', 'project', 'presets', 'native', 'runner'):
    importlib.import_module('timelapse_maker.' + module)
'''
    subprocess.run([sys.executable, '-I', '-c', script, str(Path(__file__).resolve().parents[1])],
                   check=True, timeout=15)


def test_unicode_project_move_relink_save_as_and_plan(tmp_path, monkeypatch):
    source = tmp_path / 'Photos été $ [clip]'; source.mkdir()
    output = tmp_path / 'Output'; output.mkdir()
    for i in range(1, 4):
        (source / f'café_{i:04d}.png').write_bytes(b'placeholder; no decoder needed')
    seq = find_sequences(source)[0]
    ref = SequenceRef.of(seq)
    project = Project(input_folder=str(source), output_folder=str(output),
                      settings=RenderSettings(codec_id='prores_mov'), selected_sequences=(ref,),
                      active_sequence=ref, crops=((ref, Crop(True, 3, 5, 80, 60)),))
    project = capture_sources(project, [seq])
    original = tmp_path / 'Projet été.tlmaker'; save_project(project, original)
    assert load_project(original) == project
    relocated = tmp_path / 'Moved été $ [clip]'; source.rename(relocated)
    assert str(source) in missing_source_paths(load_project(original), scan_project(load_project(original)))
    review = review_relink(project, str(source), str(relocated))
    relinked = apply_relink(load_project(original), review, {project.clips[0].id: str(relocated)})
    saved_as = tmp_path / 'Projet relinked.tlmaker'; save_project(relinked, saved_as)
    restored = load_project(saved_as)
    assert restored == relinked and missing_source_paths(restored, scan_project(restored)) == []
    assert load_project(original) == project
    settings = restored.settings_for(restored.active_sequence)
    assert (settings.crop_x, settings.crop_y, settings.crop_width, settings.crop_height) == (3, 5, 80, 60)
    moved = find_sequences(relocated)[0]
    fallback, destination = ffmpeg_command(moved, output, settings)
    assert fallback[fallback.index('-i') + 1] == str(relocated / 'café_%04d.png')
    from timelapse_maker import native
    monkeypatch.setattr(native, 'native_executable', lambda: tmp_path / 'worker')
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cpu')
    command = native.native_command(moved, settings, destination, fallback)
    assert command[command.index('--input') + 1] == str(moved.pattern)
    assert command[command.index('--crop-x') + 1] == '3'
    assert Path(command[command.index('--temporary') + 1]).parent.parent == output


def test_real_child_progress_without_display_or_codec(tmp_path):
    script = 'import sys; print("frame=2"); print("progress=end"); print("child log",file=sys.stderr)'
    # The native protocol marker suppresses FFmpeg-specific arguments; preflight creates no output directory.
    command = [sys.executable, '-c', script, '--ptm-native=1', '--preflight', '1']
    updates = []; logs = []
    assert FFmpegRunner().run(command, 2, lambda frame, total: updates.append((frame, total)), logs.append) == 0
    assert updates == [(2, 2), (2, 2)] and logs == ['child log']
