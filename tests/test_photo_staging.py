"""Batch checks across callbacks, with real scratch folders and a tiny fake encoder."""
from pathlib import Path

import pytest

from timelapse_maker import photo_export, rendering
from timelapse_maker.photo_export import render_photos
from test_photo_export import Runner, _png, snapshot


class FinalProgressRunner(Runner):
    def run(self, command, *args, **kwargs):
        result = super().run(command, *args, **kwargs)
        if '--preflight' not in command:
            total, progress, _ = args
            progress(total, total)
        return result


@pytest.mark.parametrize('point', ['checking', 'rendered', 'batch', 'earlier-clip', 'nested', 'cancel'])
def test_foreign_folder_survives_abort_and_next_export(snapshot, tmp_path, point):
    project, clips = snapshot
    target = tmp_path / 'photos'
    other = tmp_path / 'other'
    other.mkdir()
    (other / 'keep').write_bytes(b'original')
    runner = FinalProgressRunner()
    moved = []

    def status(phase, index, count, name, frame, total):
        if point == 'checking':
            trigger = phase == 'Checking' and index == 1
        elif point == 'rendered':
            trigger = phase == 'Rendering' and frame == total
        else:
            trigger = phase == 'Verifying' and index == count and frame == total
        if not trigger or moved:
            return
        batch, = tmp_path.glob('.ptm-job-*/photos')
        path = batch if point in ('checking', 'batch') else batch / '0001'
        if point == 'nested':
            path = path / 'other'
        else:
            path.rename(tmp_path / 'displaced')
        moved.append(other.rename(path))
        if point == 'cancel':
            runner.cancel()

    result = render_photos(project, clips, target, runner, tmp_path / 'cache', status=status)
    assert not result.success and not result.completed and not target.exists(), result
    assert result.cancelled is (point == 'cancel')
    folder, = moved
    assert [item.name for item in folder.iterdir()] == ['keep']
    assert render_photos(project, clips, target, Runner(), tmp_path / 'cache').success
    assert (folder / 'keep').read_bytes() == b'original'


def test_failed_worker_progress_does_not_claim_a_conflicting_folder(snapshot, tmp_path):
    project, clips = snapshot
    target = tmp_path / 'photos'
    other = tmp_path / 'other'
    other.mkdir()
    (other / 'keep').write_bytes(b'original')
    moved = []

    class Collision(Runner):
        def run(self, command, *args, **kwargs):
            if '--preflight' in command:
                return 0
            total, progress, _ = args
            path = Path(command[command.index('--output') + 1])
            moved.append(other.rename(path))
            progress(total, total)
            return 1

    result = render_photos(project, clips, target, Collision(), tmp_path / 'cache')
    assert not result.success and not result.cancelled and not target.exists(), result
    folder, = moved
    assert (folder / 'keep').read_bytes() == b'original'


@pytest.mark.parametrize('name', ['frames.csv', 'manifest.json', '0001.gif'])
def test_early_sidecar_or_animation_collision_preserves_unrelated_file(snapshot, tmp_path, name):
    project, clips = snapshot
    target = tmp_path / 'photos'
    other = tmp_path / 'other'
    other.write_bytes(b'original')
    moved = []

    def status(phase, *_):
        if phase == 'Checking' and not moved:
            batch, = tmp_path.glob('.ptm-job-*/photos')
            moved.append(other.rename(batch / name))

    result = render_photos(project, clips, target, Runner(), tmp_path / 'cache', status=status,
                           format='gif' if name.endswith('.gif') else 'png')
    assert not result.success and not result.cancelled and not target.exists(), result
    path, = moved
    assert path.read_bytes() == b'original'


@pytest.mark.parametrize('entry', ['frame', 'sidecar', 'same-inode', 'folder'])
def test_final_queue_callback_cannot_publish_unverified_output(snapshot, tmp_path, entry):
    project, clips = snapshot
    target = tmp_path / 'photos'
    changed = []

    class Checkpoint:
        def before_publish(self, stage, destination):
            assert destination == target and (stage / 'manifest.json').is_file()
            path = stage / '0001' / 'frame-00000001.png'
            if entry == 'sidecar':
                path = stage / 'frames.csv'
            elif entry == 'folder':
                path = path.parent
            if entry == 'same-inode':
                path.write_bytes(_png(173))
            else:
                path.rename(tmp_path / 'verified')
                if entry == 'folder':
                    path.mkdir()
                    path = path / 'keep'
                path.write_bytes(b'other file')
            changed.append(path)

        def published(self, *_):
            raise AssertionError('Changed output was published.')

    token = rendering._CHECKPOINT.set(Checkpoint())
    try:
        result = render_photos(project, clips, target, Runner(), tmp_path / 'cache')
    finally:
        rendering._CHECKPOINT.reset(token)
    assert not result.success and not result.cancelled and not result.completed and not target.exists(), result
    path, = changed
    if entry != 'same-inode':
        assert path.read_bytes() == b'other file'


@pytest.mark.parametrize('phase', ['Rendering', 'Verifying', 'final'])
def test_cancellation_through_final_validation_cleans_owned_batch(snapshot, tmp_path, monkeypatch, phase):
    project, clips = snapshot
    runner = FinalProgressRunner()
    target = tmp_path / 'photos'
    check = photo_export._check_numbered

    def status(current, index, count, name, frame, total):
        if current == phase and frame == total and index == count:
            runner.cancel()

    def cancel_after_check(directory, *args):
        check(directory, *args)
        if phase == 'final' and directory.name == '0002':
            runner.cancel()

    monkeypatch.setattr(photo_export, '_check_numbered', cancel_after_check)
    result = render_photos(project, clips, target, runner, tmp_path / 'cache', status=status)
    assert result.cancelled and not result.success and not result.completed and not target.exists(), result
    assert not list(tmp_path.glob('.ptm-job-*'))
