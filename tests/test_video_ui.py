"""Source inspection and review in the local conversion dialog. No media runs."""
import pytest

from timelapse_maker import app, video_ui
from timelapse_maker.video_convert import review_conversion
from test_video_convert import local


def test_review_distinguishes_packed_and_continuous_conversion(local):
    source, output, report = local
    report['streams'][0].update(rotation=90, avg_rate='10/1', width=1920, height=1080)
    report['streams'].append(dict(index=1, type='audio', codec='aac', language='eng'))
    options = dict(mode='transcode', codec_id='prores_mov', output_fps='24000/1001',
                   omit_other_streams=True, start='0.1', end='0.5')
    destination = output.with_suffix('.mov')
    summary = review_conversion(source, destination, interval='0.125', **options).summary()
    text = video_ui.describe(summary)
    assert 'Output · 1080 × 1920 · ProRes 422 HQ MOV · 24000/1001 fps' in text
    assert '0.1 s to 0.5 s exclusive' in text and 'nonempty 0.125 s interval' in text
    assert 'play selected pictures consecutively' in text and 'about 4 frames' in text
    assert 'Source · MP4 · 0.5 s' in text and '1920 × 1080' in text and '90° rotation' in text
    assert 'Omit · 1 · audio · aac · eng' in text
    text = video_ui.describe(review_conversion(source, destination, **options).summary())
    assert 'preserve presentation timing' in text and 'consecutively' not in text


def test_review_distinguishes_extraction_from_complete_stream_copy(local):
    source, output, report = local
    text = video_ui.describe(review_conversion(source, output, indexes=[0, 3], format='tiff').summary())
    assert 'TIFF · lossless RGB16' in text and '2 selected · zero-based frames 0, 3' in text
    assert 'File size estimate unavailable' in text and 'about 2 frames' not in text
    assert 'interval' not in text and 'consecutively' not in text
    report['duration_us'] = None
    report['streams'][0]['decoder_available'] = False
    assert 'no packaged decoder' in video_ui.describe(report)
    review = review_conversion(source, output.with_suffix('.mov'), mode='rewrap')
    text = video_ui.describe(review.summary())
    assert 'MOV · copy complete streams' in text and 'Copy · 0 · video' in text
    assert 'duration unknown' in text and 'no packaged decoder' not in text


@pytest.mark.skipif(app.Gdk.Display.get_default() is None, reason='guarded Wayland only')
def test_inspect_ignores_invalid_frame_selection_and_never_arms_convert(local, monkeypatch):
    from test_m3_viewer import snapshot, until
    from test_relink_ui import window_drawn, window_for_test

    source, output, report = local
    report['bytes'] = source.stat().st_size
    monkeypatch.setattr(video_ui, 'inspect_video', lambda path, **kw: report)
    window = window_for_test()
    window.set_default_size(1024, 720)
    window.project_path = None
    window._submit_image_work = lambda callback: callback()
    dialog = video_ui.VideoDialog(window)
    try:
        dialog.source.set_text(str(source))
        dialog.indexes.set_text('0,')
        dialog.check(True)
        until(lambda: dialog.runner is None)
        assert 'metadata only' in dialog.note.get_text() and 'Source · MP4' in dialog.note.get_text()
        assert not dialog.submit.get_sensitive()
        dialog.target.set_text(str(output))
        dialog.check()
        assert 'comma-separated' in dialog.note.get_text()
        assert not dialog.submit.get_sensitive()
        dialog.indexes.set_text('0, 2, 4')
        dialog.check()
        until(lambda: dialog.runner is None)
        assert dialog.submit.get_sensitive() and '3 selected' in dialog.note.get_text()
        # Capture the completed static form. There is no playback rate target here.
        until(lambda: dialog.note.get_mapped() and dialog.submit.get_width() > 0)
        window_drawn(window, seconds=.75)
        snapshot(window, output.parent / 'video-review.png')
        dialog.indexes.set_text('0, 1')
        assert not dialog.submit.get_sensitive() and dialog.review is None
        assert not output.exists()
    finally:
        dialog.dialog.close()
        window.destroy()
