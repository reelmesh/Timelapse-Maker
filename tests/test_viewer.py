from timelapse_maker.viewer import Viewport, visible_tiles


def test_fit_zoom_pan_and_reset_never_change_source_geometry():
    view = Viewport()
    assert view.transform(600, 400, 1200, 600) == (0, 50, .5)
    assert view.transform(600, 400, 1200, 600, top=True) == (0, 0, .5)
    view.zoom(2, 600, 400, 1200, 600)
    assert view.transform(600, 400, 1200, 600) == (-300, -100, 1)
    view.pan(10000, -10000, 600, 400, 1200, 600)
    assert view.transform(600, 400, 1200, 600) == (0, -200, 1)
    view.scale = 0
    assert view.transform(600, 400, 1200, 600) == (0, 50, .5)


def test_inspection_tiles_cover_visible_source_without_one_pixel_edges():
    view = Viewport(scale=1)
    tiles = visible_tiles(1153, 1153, 4000, 3000, view.transform(1153, 1153, 4000, 3000))
    assert len(tiles) == 4
    assert all(2 <= w <= 1152 and 2 <= h <= 1152 for x, y, w, h in tiles)
    assert sum(w*h for x,y,w,h in tiles) == 1154**2
    assert visible_tiles(600, 400, 4000, 3000, (0, 0, .5)) == ()
    assert visible_tiles(8000, 8000, 10000, 10000, (0, 0, 1)) == ()


def test_actual_size_does_not_upscale_a_small_source():
    assert Viewport(scale=1).transform(600, 400, 200, 100) == (200, 150, 1)
    view = Viewport(scale=1)
    view.zoom(.5, 600, 400, 200, 100)
    assert view.transform(600, 400, 200, 100)[2] == .5
    view.zoom(2, 600, 400, 200, 100)
    assert view.transform(600, 400, 200, 100)[2] == 1


def test_detail_worker_launch_failure_and_stale_result_do_not_stick_or_publish():
    from pathlib import Path
    from types import MethodType, SimpleNamespace
    from timelapse_maker.app import MainWindow
    area = SimpleNamespace(get_width=lambda: 100, get_height=lambda: 100, queue_draw=lambda: None)
    window = SimpleNamespace(_closed=False, _rendering=False, _playing=False, _detail_timeout=None,
        _still_runner=None, _detail_runner=None, _detail_key=None, _detail_generation=4,
        _preview_size=(200, 200), _preview_path=Path('source.png'), preview_pixbuf=object(), preview_area=area,
        _viewer_enabled=lambda: True, _viewer_geometry=lambda *args: (-50, -50, 1), _corrected_source=lambda: False,
        _submit_image_work=lambda *args: (_ for _ in ()).throw(RuntimeError('No worker thread')),
        _detail_worker=lambda *args: None, _update_view_labels=lambda: None)
    window._detail_done = MethodType(MainWindow._detail_done, window)
    MainWindow._start_detail(window)
    assert window._detail_runner is None and window._detail_tiles == ()
    assert window._detail_error == 'Detail unavailable'
    window._detail_tiles = ('newer tiles',)
    window._detail_done(3, [('stale pixels', object())], None)
    assert window._detail_tiles == ('newer tiles',)


def test_snapshot_geometry_does_not_change_labels_or_view_state():
    from types import SimpleNamespace
    from timelapse_maker.app import MainWindow
    class Area:
        view_label = SimpleNamespace(set_label=lambda text: (_ for _ in ()).throw(AssertionError('Label changed during snapshot')))
    area = Area()
    window = SimpleNamespace(tabs={'Framing': SimpleNamespace(get_active=lambda: True)},
                             _viewer_enabled=lambda: True, _viewer_zoomable=lambda: True, _viewports={})
    assert MainWindow._viewer_geometry(window, area, 600, 400, 1200, 600) == (0, 50, .5)  # fitted and centred
    assert window._viewports == {}
    window._viewports[area] = Viewport(scale=1)
    assert MainWindow._viewer_geometry(window, area, 600, 400, 1200, 600) == (-300, -100, 1)
