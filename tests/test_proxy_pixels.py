"""The fast proxy path preserves RGB rows, ownership and corrupt-window handling."""
import gc
from types import SimpleNamespace

import pytest

from timelapse_maker import app, scrub_cache as cache


def _rows(pixbuf):
    stride = pixbuf.get_rowstride()
    channels = pixbuf.get_n_channels()
    raw = bytes(pixbuf.get_pixels())
    return [b''.join(raw[y * stride + x * channels:y * stride + x * channels + 3]
                     for x in range(pixbuf.get_width())) for y in range(pixbuf.get_height())]


@pytest.mark.parametrize('width', [4, 5, 6, 7])
def test_shared_proxy_keeps_every_row_alive_after_loader_release(width, monkeypatch):
    stride = (width * 3 + 3) & ~3
    expected = [bytes([20 * k, 200 - k, 12]) * width for k in range(3)]
    # GdkPixbuf allows the last row to omit its trailing padding.
    raw = bytes([254] * (stride - width * 3)).join(expected)
    loaded = app.GdkPixbuf.Pixbuf.new_from_bytes(app.GLib.Bytes.new(raw),
        app.GdkPixbuf.Colorspace.RGB, False, 8, width, 3, stride)
    if stride == width * 3:
        def unexpected_copy(_):
            pytest.fail('A packed frame was copied through Python bytes')
        monkeypatch.setattr(app, 'GLib', SimpleNamespace(Bytes=SimpleNamespace(new=unexpected_copy)))
    pixels, texture, source = app._proxy_images((loaded, width, 3, (4592, 2584)))
    del loaded, raw
    gc.collect()
    assert pixels.get_rowstride() == stride and _rows(pixels) == expected
    assert source == (4592, 2584)
    del pixels
    gc.collect()
    assert _rows(app.Gdk.pixbuf_get_from_texture(texture)) == expected


@pytest.mark.parametrize('fault', [None, 'size', 'jpeg', 'window'])
def test_worker_only_prepares_checked_proxy_pixels(tmp_path, monkeypatch, fault):
    try:
        jpeg = cache._encode(bytes([125, 50, 25]) * 16 * 12, 16, 12, 88)
    except app.GLib.Error as error:
        pytest.skip(f'JPEG encoder unavailable: {error.message}')
    width = 17 if fault == 'size' else 16
    if fault == 'jpeg':
        jpeg = b'invalid jpeg'
    header = cache.WINDOW.pack(cache.MAGIC, cache.FORMAT, 1, width, 12)
    record = cache.ENTRY.pack(len(header) + cache.ENTRY.size, len(jpeg))
    data = header + record + jpeg
    clip = cache.Clip(SimpleNamespace(frame_count=1))
    clip.meta = dict(source_size=[4592, 2584], width=width, height=12)
    clip.directory = tmp_path
    clip.windows[0] = len(data)
    (tmp_path / 'w000000.ptmproxy').write_bytes(data[:-1] if fault == 'window' else data)
    if not fault:
        expected = clip.read(0)[0]
    monkeypatch.setattr(cache, '_decode', lambda *_: pytest.fail('Worker requested packed bytes'))
    calls = []

    def prepare(hit):
        calls.append(True)
        return app._proxy_images(hit)

    frame, error = cache._Read(clip, 'shoot', 0, tmp_path, 'signature', prepare, pixbuf=True).run()
    if fault:
        assert not frame and not calls and isinstance(error, (ValueError, OSError))
    else:
        assert calls == [True] and not error
        pixels, texture, source = frame
        assert source == (4592, 2584)
        assert b''.join(_rows(pixels)) == expected
        assert b''.join(_rows(app.Gdk.pixbuf_get_from_texture(texture))) == expected
