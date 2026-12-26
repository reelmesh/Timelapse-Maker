"""Reusing an interrupted delivery as input must never erase the selected media."""
import errno
from unittest.mock import Mock

import pytest

from timelapse_maker import _scratch, photo_export, video_convert
from timelapse_maker.runner import FFmpegRunner
from test_photo_export import Runner, snapshot
from test_video_convert import local


def test_conversion_rechecks_recovered_source_before_sweeping_siblings(local, tmp_path):
    source, target, _ = local
    abandoned = tmp_path / '.ptm-job-interrupted'
    abandoned.mkdir()
    movie = source.rename(abandoned / 'finished.mp4')
    original = movie.read_bytes()
    review = video_convert.review_conversion(movie, target)

    # A name alone is not a lease. Make this job reclaimable after review.
    (abandoned / _scratch._MARKER).write_bytes(_scratch._MAGIC)
    runner = FFmpegRunner()
    runner.run = Mock(return_value=1)
    result = video_convert.convert_video(review, runner)
    assert not result.success and not target.exists()
    assert movie.read_bytes() == original
    runner.run.assert_not_called()
    with pytest.raises(ValueError):
        video_convert.review_conversion(movie, target)


def test_photo_export_rechecks_resolved_frame_before_sweeping_siblings(snapshot, tmp_path):
    project, clips = snapshot
    target = tmp_path / 'new-photos'
    abandoned = tmp_path / '.ptm-job-interrupted'
    source = abandoned / 'photos' / '0001'
    source.mkdir(parents=True)
    # A selected sequence may be assembled from links to several folders.
    frame = clips[0].frames[3]
    original = frame.read_bytes()
    recovered = frame.rename(source / 'frame-00000001.png')
    frame.symlink_to(recovered)
    review = photo_export.review_photos(project, clips, target)

    (abandoned / _scratch._MARKER).write_bytes(_scratch._MAGIC)
    runner = Runner()
    result = photo_export.render_photos(project, clips, target, runner, tmp_path / 'cache', review=review)
    assert not result.success and not target.exists()
    assert frame.read_bytes() == original
    assert not runner.commands
    # Full photo path resolution runs in the export worker, after GTK's immediate review.
    assert 'recovered source' in result.message.lower()


def test_cleanup_failure_after_publish_keeps_completed_path_and_warning(snapshot, tmp_path, monkeypatch):
    project, clips = snapshot
    target = tmp_path / 'finished'
    remove = _scratch._remove_directory
    failures = []

    def fail_after_publish(parent, name, directory):
        if target.is_dir() and not failures:
            failures.append(name)
            raise OSError(errno.EIO, 'Cannot remove scratch')
        return remove(parent, name, directory)

    monkeypatch.setattr(_scratch, '_remove_directory', fail_after_publish)
    result = photo_export.render_photos(project, clips, target, Runner(), tmp_path / 'cache')
    assert failures and result.completed == (target,), result
    assert result.success and not result.cancelled and result.failed is None
    assert 'cleanup' in result.message.lower() or 'temporary' in result.message.lower()
    photo = target / '0001' / 'frame-00000001.png'
    published = photo.read_bytes()
    with _scratch.scratch_directory(tmp_path, '.ptm-job-'):
        assert photo.read_bytes() == published
