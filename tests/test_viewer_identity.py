"""Finished-frame identities, independent of the native worker or a large JPEG fixture."""
from collections import OrderedDict
from dataclasses import replace
import os
from types import SimpleNamespace

import pytest

from timelapse_maker import deflicker, metadata, stabilize
from timelapse_maker.engine import RenderSettings, find_sequences, trimmed_sequence
from timelapse_maker.native import finished_window_recipe
from timelapse_maker.project import Project, ProjectHistory, SequenceRef


CROP = RenderSettings(crop_enabled=True, crop_width=2048, crop_height=1152)
RED, GREEN, BLUE = bytes((255, 0, 0)), bytes((0, 255, 0)), bytes((0, 0, 255))


@pytest.fixture
def takes(tmp_path, monkeypatch):
    """Same filenames, geometry and crop. Each stand-in stores the RGB of its first pixel."""
    monkeypatch.setenv('TIMELAPSE_PREVIEW_BACKEND', 'cpu')
    monkeypatch.setattr(metadata, 'inspect_file', lambda path: {'width': 4592, 'height': 2584})

    def take(name, first):
        folder = tmp_path / name
        folder.mkdir()
        for i, pixel in enumerate((first, GREEN, first, GREEN), 101):
            (folder / f'F{i:04d}.jpg').write_bytes(pixel)
        return find_sequences(folder)[0]

    return take('red', RED), take('blue', BLUE)


def replace_photo(path, pixel):
    """A re-developed copy can keep both its length and its original modification date."""
    info = path.stat()
    replacement = path.with_suffix('.tmp')
    replacement.write_bytes(pixel)
    os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
    replacement.replace(path)


def recipe(clip, settings=CROP, **kwargs):
    return finished_window_recipe(trimmed_sequence(clip, settings), settings, **kwargs)


def test_same_crop_in_two_folders_is_not_the_same_picture(takes):
    red, blue = takes
    assert recipe(red)[0] != recipe(blue)[0]


def test_changed_in_and_source_revision_invalidate_relative_frame_zero(takes):
    red, _ = takes
    before = recipe(red)[0]
    assert recipe(red, replace(CROP, trim_start=1))[0] != before
    assert recipe(red, replace(CROP, output_basename='renamed'))[0] == before
    replace_photo(red.frames[0], BLUE)
    assert recipe(red)[0] != before


def test_cancelled_recipe_does_no_header_io(takes, monkeypatch):
    monkeypatch.setattr(metadata, 'inspect_file', lambda path: pytest.fail('read a superseded request'))
    assert recipe(takes[0], cancelled=lambda: True) is None


def test_finished_recipe_rejected_if_a_photo_changes_before_the_window_build(takes, tmp_path):
    pytest.importorskip('gi')
    from timelapse_maker import scrub_cache

    clip = takes[0]
    ready = scrub_cache.Recipe(*recipe(clip))
    replace_photo(clip.frames[1], BLUE)
    with pytest.raises(ValueError, match='Source changed'):
        scrub_cache._prepare(tmp_path, clip, 88, ready)


@pytest.mark.parametrize('new_window', [False, True], ids=['shown-texture', 'shared-ram'])
def test_gtk_finished_pixels_follow_clip_in_undo_and_replacement(takes, monkeypatch, new_window):
    pytest.importorskip('gi')
    from timelapse_maker import app

    red, blue = takes
    history = ProjectHistory(Project(settings=CROP))
    ram = OrderedDict()
    monkeypatch.setattr(app._FINISHED_RAM, 'frames', ram)
    reads = []

    def viewer():
        return SimpleNamespace(_preview_index=0, _render_note=lambda text: None,
                               _closed=False, _still_generation=0, _finished_memo=object(),
                               output_area=SimpleNamespace(queue_draw=lambda: None),
                               _remember_finished=ram.__setitem__)

    def show(view, clip, expected):
        settings = history.current.settings
        key = recipe(clip, settings)[0]
        source = settings.trim_start

        queued = []

        def request_frame(ref, index, ready, *, prepare, pixbuf):
            reads.append((ref, index))
            assert pixbuf
            data = app.GLib.Bytes.new(clip.frames[source + index].read_bytes() * 4)
            image = app.GdkPixbuf.Pixbuf.new_from_bytes(data, app.GdkPixbuf.Colorspace.RGB, False, 8, 2, 2, 6)
            queued.append((ready, prepare((image, 2, 2, (2, 2)))))
            return True

        view._source_preview_index = lambda tick: source
        view._finished_cache = SimpleNamespace(request_frame=request_frame)
        view._finished_target = lambda display: (view._finished_cache, SequenceRef.of(clip), 0, key)
        texture = app.MainWindow._finished_frame(view, settings)
        if texture is None:
            (ready, pixels), = queued
            ready(pixels)
            texture = app.MainWindow._finished_frame(view, settings)
        assert isinstance(texture, app.Gdk.MemoryTexture)
        assert bytes(app.Gdk.pixbuf_get_from_texture(texture).get_pixels())[:3] == expected
        assert view._finished_shown[0] == (key, source)
        assert bytes(ram[key, source].get_pixels())[:3] == expected

    view = viewer()
    show(view, red, RED)
    if new_window:
        view = viewer()
    show(view, blue, BLUE)
    history.commit(replace(history.current, settings=replace(CROP, trim_start=1)))
    show(view, blue, GREEN)
    history.undo()
    show(view, blue, BLUE)
    assert len(reads) == 3   # undo reuses only the matching picture
    replace_photo(blue.frames[0], RED)
    show(view, blue, RED)
    assert len(reads) == 4


def test_warm_effect_reads_follow_the_output_clock_after_a_timing_change(monkeypatch):
    pytest.importorskip("gi")
    from timelapse_maker import app
    from timelapse_maker.scrub_cache import Recipe

    reads = []
    src = SimpleNamespace(frame_count=60)
    rebuilt = Recipe('same pixels', (1280, 4), lambda *_: None)
    clip = SimpleNamespace(sequence=src, cached=lambda _: True, recipe=rebuilt._replace(command=lambda *_: None))
    manager = SimpleNamespace(active='edit', clip=lambda _: clip, PREFETCH_READS=('next', 'later', 'last'),
                              clear_reads=lambda *_: None,
                              request_frame=lambda _, index, *a, **k: reads.append((k['lane'], index)))
    view = SimpleNamespace(_finished_cache=manager, _finished_memo=((replace(CROP, trim_start=5), id(src)), src, rebuilt),
                           active_ref='edit', _preview_sequence=lambda: src, proof=SimpleNamespace(quality='Auto'),
                           output_area=SimpleNamespace(get_mapped=lambda: True), _playing=True,
                           _proxy_ahead=lambda _: (None, [6, 6, 10, 12, 12, 5]))
    monkeypatch.setattr(app._FINISHED_RAM, 'frames', {})
    app.MainWindow._read_effects_ahead(view, 6)
    assert reads == [('current', 1), ('next', 5), ('later', 7), ('last', 0)]
    reads.clear()
    clip.recipe = rebuilt._replace(key='different pixels')
    app.MainWindow._read_effects_ahead(view, 6)
    assert not reads


def test_obsolete_finished_frame_read_cannot_publish_after_seek(monkeypatch):
    pytest.importorskip('gi')
    from timelapse_maker import app

    pending = []
    def request_frame(_ref, _index, ready, **_):
        pending.append(ready)
        return True

    ram = OrderedDict()
    redraws = []
    monkeypatch.setattr(app._FINISHED_RAM, 'frames', ram)
    manager = SimpleNamespace(request_frame=request_frame)
    view = SimpleNamespace(_preview_index=0, _render_note=lambda text: None, _closed=False,
                           _still_generation=0, _finished_memo=object(), _finished_cache=manager,
                           _source_preview_index=lambda tick: tick, _remember_finished=ram.__setitem__,
                           output_area=SimpleNamespace(queue_draw=lambda: redraws.append('draw')))
    view._finished_target = lambda _: (manager, 'A', view._preview_index, 'recipe')
    assert app.MainWindow._finished_frame(view, CROP) is None
    view._preview_index, view._still_generation = 1, 1
    assert app.MainWindow._finished_frame(view, CROP) is None
    pending[1](('current', 'current texture', (2, 2)))
    pending[0](('obsolete', 'obsolete texture', (2, 2)))
    assert app.MainWindow._finished_frame(view, CROP) == 'current texture'
    assert ram == {('recipe', 1): 'current'} and redraws == ['draw']


@pytest.mark.parametrize('correction', ['exposure', 'stabilize'])
def test_analysis_snapshot_tracks_developed_photo_revision(takes, tmp_path, correction):
    clip, _ = takes
    count = clip.frame_count
    files = tmp_path / 'recipes'
    if correction == 'exposure':
        settings = replace(CROP, deflicker_enabled=True)
        session = deflicker.ExposureSession()
        session.curve_key = deflicker.curve_key(settings)
        artifact = session.curve = tmp_path / 'exposure.ptm'
        header = deflicker.HEADER.pack(b'PTMEXPO1', count, deflicker.GAIN.size)
        old, new = (header + deflicker.GAIN.pack(gain) * count for gain in (0.5, 2.0))
    else:
        settings = replace(CROP, stabilize_enabled=True)
        session = stabilize.StabilizeSession()
        session.offsets_key = stabilize.offsets_key(settings)
        artifact = session.path = tmp_path / 'offsets.ptm'
        header = deflicker.HEADER.pack(b'PTMSTAB1', count, stabilize.OFFSET.size)
        old, new = (header + stabilize.OFFSET.pack(dx, 0.) * count for dx in (0., 8.))
    session.key = session.analysis_key(clip, settings)

    def snapshot():
        return recipe(clip, settings, files=files, **{correction: session})

    def prepare(contents):
        artifact.write_bytes(contents)
        signature = deflicker._signature(clip, lambda: False)
        session.analysis = deflicker.Analysis(None, signature, count, clip.first_number, None)
        return files / snapshot()[0] / artifact.name

    first = prepare(old)
    # A pass written again at the same path can change even before a new develop.
    revised = prepare(new)
    assert first != revised and first.read_bytes() == old
    revised.write_bytes(b'partial')
    assert prepare(new).read_bytes() == new
    region = 'deflicker_region' if correction == 'exposure' else 'stabilize_region'
    other_area = replace(settings, **{region: (0, 0, 1024, 1024)})
    assert recipe(clip, other_area, files=files, **{correction: session}) is None
    replace_photo(clip.frames[-1], BLUE)
    assert snapshot() is None   # a stale pass must never be attached to a changed take
    second = prepare(new)
    assert second not in (first, revised)
    assert second.read_bytes() == new
    assert first.read_bytes() == old   # an in-flight window still owns the original correction


@pytest.mark.parametrize('tool', ['deflicker', 'color_drift', 'ramp'])
def test_gtk_switch_to_warp_keeps_enabled_exposure_ready(takes, monkeypatch, tool):
    pytest.importorskip('gi')
    from timelapse_maker.app import Gdk, Gtk
    from timelapse_maker.deflicker_ui import DeflickerEditor

    if Gdk.Display.get_default() is None:
        pytest.skip('requires guarded Wayland')
    clip, _ = takes
    timing, framing = Gtk.ToggleButton(active=True), Gtk.ToggleButton()
    owner = SimpleNamespace(tabs={'Timing': timing, 'Framing': framing}, source_heading=Gtk.Label(),
                            _deflicker_visible=lambda: timing.get_active() and tool == 'deflicker',
                            _preview_size=None)
    editor = DeflickerEditor(owner)
    requests = []
    monkeypatch.setattr(editor, '_schedule', lambda: requests.append(editor._wanted))
    settings = replace(CROP, **{f'{tool}_enabled': True})
    editor.set_context(clip, settings)
    assert len(requests) == 1
    editor._result_key = requests[0]   # a completed analysis, no media processing needed
    assert editor.ready
    timing.set_active(False)
    framing.set_active(True)
    editor.set_context(clip, settings)
    assert editor.ready
    assert len(requests) == 1
    editor.set_context(replace(clip), settings)
    assert not editor.ready and len(requests) == 2   # same paths following a rescan need verification
    editor.set_context(clip, CROP)
    assert not editor.ready
    assert len(requests) == 2   # the bypassed tool stays quiet when hidden
