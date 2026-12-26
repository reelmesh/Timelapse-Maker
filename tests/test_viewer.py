from types import SimpleNamespace

from timelapse_maker.viewer import Viewport, result_viewer, viewport, visible_tiles


def _viewers():
    w = SimpleNamespace(page='Framing', tool_settings=SimpleNamespace(mode=None),
                        proof=SimpleNamespace(quality='Auto'), _viewports={},
                        preview_area=object(), output_area=object(), export_preview=object(),
                        _deflicker_visible=lambda: False)
    w.tabs = {name: SimpleNamespace(get_active=lambda page=name: w.page == page)
              for name in ('Framing', 'Timing', 'Export')}
    return w


def test_result_view_follows_pages_and_comparisons_independently_of_source():
    w = _viewers()
    source = viewport(w, w.preview_area, create=True)
    source.scale = 2
    result = viewport(w, w.output_area, create=True)
    result.scale = 1
    result.pan(-80, -40, 500, 300, 2400, 1200)
    for page, area in [('Export', w.export_preview), ('Timing', w.preview_area), ('Framing', w.output_area)]:
        w.page = page
        assert result_viewer(w) is area
        assert viewport(w, area) is result
    assert viewport(w, w.preview_area) is source and source.scale == 2
    w.page = 'Timing'
    w._deflicker_visible = lambda: True
    assert viewport(w, w.preview_area) is source
    w.tool_settings = SimpleNamespace(mode='before', _area=lambda: w.preview_area)
    assert viewport(w, w.preview_area) is result
    w._viewports.clear()
    w.proof.quality = '1:1'
    assert viewport(w, w.preview_area).scale == 1 and not w._viewports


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


def test_hidden_or_not_yet_allocated_viewers_ignore_zoom_and_pan():
    for dimensions in ((0, 0), (0, 200), (300, 0)):
        for scale in (0, 1):
            view = Viewport(scale=scale, center_x=.35, center_y=.2)
            view.zoom(2, *dimensions, 4592, 2584)
            view.pan(-40, 35, *dimensions, 4592, 2584)
            assert view == Viewport(scale=scale, center_x=.35, center_y=.2)


def test_inspection_tiles_cover_visible_source_without_one_pixel_edges():
    view = Viewport(scale=1)
    origin = view.transform(1153, 1153, 4000, 3000)
    assert origin == (-1424, -924, 1)
    tiles = visible_tiles(1153, 1153, 4000, 3000, origin)
    assert len(tiles) == 4
    assert all(2 <= w <= 1152 and 2 <= h <= 1152 for x, y, w, h in tiles)
    assert sum(w*h for x,y,w,h in tiles) == 1153**2
    # A fractional transform must still cover both partial edge pixels.
    tiles = visible_tiles(1153, 1153, 4000, 3000, (-1423.5, -923.5, 1))
    assert sum(w*h for x,y,w,h in tiles) == 1154**2
    assert visible_tiles(600, 400, 4000, 3000, (0, 0, .5)) == ()
    assert visible_tiles(8000, 8000, 10000, 10000, (0, 0, 1)) == ()


def test_precision_panning_accumulates_small_steps_and_reports_no_change_at_the_edge():
    view = Viewport()
    size = 640, 400, 4592, 2584
    assert not view.pan(40, 0, *size) and view.center_x == .5
    view.scale = 1
    assert not view.pan(.25, 0, *size)
    assert view.pan(.4, 0, *size)
    assert view.transform(*size)[0] == -1975
    assert view.pan(9999, 0, *size) and view.transform(*size)[0] == 0
    assert not view.pan(9999, 0, *size)
    assert 0 < view.center_x < 1 and view.center_y == .5


def test_actual_size_does_not_upscale_a_small_source():
    assert Viewport(scale=1).transform(600, 400, 200, 100) == (200, 150, 1)
    view = Viewport(scale=1)
    view.zoom(.5, 600, 400, 200, 100)
    assert view.transform(600, 400, 200, 100)[2] == .5
    view.zoom(2, 600, 400, 200, 100)
    assert view.transform(600, 400, 200, 100)[2] == 1


def test_detail_worker_launch_failure_and_stale_result_do_not_stick_or_publish():
    from pathlib import Path
    from types import MethodType
    from timelapse_maker.app import MainWindow
    area = SimpleNamespace(get_width=lambda: 100, get_height=lambda: 100, queue_draw=lambda: None, get_mapped=lambda: True)
    window = _viewers()
    vars(window).update(_closed=False, _rendering=False, _playing=False, _detail_timeout=None,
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
    from timelapse_maker.app import MainWindow
    class Area:
        view_label = SimpleNamespace(set_label=lambda text: (_ for _ in ()).throw(AssertionError('Label changed during snapshot')))
    area = Area()
    window = _viewers()
    window._viewer_zoomable = lambda: True
    assert MainWindow._viewer_geometry(window, area, 600, 400, 1200, 600) == (0, 50, .5)  # fitted and centred
    assert window._viewports == {}
    window._viewports[area] = Viewport(scale=1)
    assert MainWindow._viewer_geometry(window, area, 600, 400, 1200, 600) == (-300, -100, 1)
