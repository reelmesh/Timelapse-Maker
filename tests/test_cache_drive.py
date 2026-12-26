"""Drive loss, reoccupation and restart. Tiny synthetic windows, no native media job."""
import os
from pathlib import Path
from queue import Queue
import shutil
import stat
import threading
from types import SimpleNamespace

import pytest

from timelapse_maker import analysis_cache, cache_storage, scrub_cache as scrub
from test_analysis_cache import Writer, _fixture, _pass
from test_scrub_cache import _Chunk, _dedicated, _drain, _grey, _manager, _sequence


@pytest.mark.parametrize('drive_state', ['missing', 'replacement', 'redirected', 'unmarked'])
def test_missing_drive_during_preview_and_recovery(tmp_path, monkeypatch, drive_state):
    """A current GTK read must miss and release both edits, even on a plausible replacement."""
    roots = _dedicated(tmp_path)
    drive, offline = tmp_path / 'drive', tmp_path / 'offline'
    sequence = _sequence(tmp_path, 'A', 48)
    edits = [('first', sequence), ('copy', sequence)]
    events = Queue()
    monkeypatch.setattr(scrub, 'GLib', SimpleNamespace(idle_add=lambda *event: events.put(event)))
    manager, built = _manager(tmp_path, monkeypatch, roots=roots, disk_allowance=(1, False))
    try:
        manager.set_clips(edits, 'first', ranges={ref: (0, 5) for ref, _ in edits})
        _drain(manager)
        folder = manager.clip('first').directory
        assert folder.parent == roots[1] and len(built) == 1
        assert manager.frame('first', 3) and not scrub.clear_proxies(roots)
        window = folder / 'w000000.ptmproxy'
        original = window.read_bytes()
        if drive_state == 'unmarked':
            (roots[1].parent / '.owner').rename(drive / 'marker')
        else:
            drive.rename(offline)
            if drive_state == 'replacement':
                shutil.copytree(offline, drive)
                # Valid window header, valid ownership marker, wrong device contents.
                window.write_bytes(original[:-1] + b'!')
            elif drive_state == 'redirected':
                drive.symlink_to(offline, target_is_directory=True)
        shown = []
        assert manager.request_frame('first', 3, shown.append)
        callback, *args = events.get(timeout=5)
        assert callback(*args) is False and shown == [None]
        assert manager.usage() == (0, {'first': 0, 'copy': 0})
        assert not manager.request_frame('copy', 2, shown.append)
        manager.set_clips(edits, 'copy', ranges={})
        _drain(manager)
        assert manager.clip('copy').directory.parent == roots[-1]
        assert len(built) == 3 and _grey(manager.frame('first', 47), 47)
        assert manager.disk_usage() == scrub.proxy_usage(roots[-1])
        if drive_state == 'unmarked':
            (drive / 'marker').rename(roots[1].parent / '.owner')
        else:
            if drive_state == 'missing':
                assert not drive.exists()
            else:
                if drive_state == 'replacement':
                    assert window.read_bytes() == original[:-1] + b'!'
                drive.rename(tmp_path / 'displaced')
            offline.rename(drive)
        assert window.read_bytes() == original
    finally:
        manager.close()

    # A partial cache on the restored drive must not hide a verified complete local copy.
    assert scrub.proxy_coverage(roots, [sequence, sequence], 'medium').ready == (0, 1)
    reopened, new_builds = _manager(tmp_path, monkeypatch, roots=roots)
    try:
        reopened.set_clips(edits, 'first')
        _drain(reopened)
        assert not new_builds and _grey(reopened.frame('first', 47), 47)
        assert reopened.clip('first').directory.parent == roots[-1]
    finally:
        reopened.close()
    assert all(path.read_bytes() == b'x' for path in sequence.frames)


def test_drive_replaced_during_build_never_receives_the_pending_window(tmp_path, monkeypatch):
    roots = _dedicated(tmp_path)
    drive, offline = tmp_path / 'drive', tmp_path / 'offline'
    sequence = _sequence(tmp_path, 'A', 12)
    def replace_before_publication(sequence, start, *args, **kwargs):
        if not offline.exists():
            drive.rename(offline)
            shutil.copytree(offline, drive)
            folder, = roots[1].iterdir()
            (folder / 'meta.json').write_bytes(b'keep this document')
        return _Chunk(start)

    manager, _ = _manager(tmp_path, monkeypatch, roots=roots, prepare=replace_before_publication)
    try:
        manager.set_clips([('a', sequence)], 'a')
        _drain(manager)
        assert manager.clip('a').directory.parent == roots[-1] and _grey(manager.frame('a', 5), 5)
        document, = drive.rglob('meta.json')
        assert document.read_bytes() == b'keep this document'
        assert not list(drive.rglob('*.ptmproxy'))
    finally:
        manager.close()


def test_empty_mount_point_after_inventory_is_not_claimed(tmp_path, monkeypatch):
    roots = _dedicated(tmp_path)
    manager, _ = _manager(tmp_path, monkeypatch, roots=roots)
    try:
        _drain(manager)
        drive = tmp_path / 'drive'
        drive.rename(tmp_path / 'offline')
        drive.mkdir()
        manager.set_clips([('a', _sequence(tmp_path, 'A', 12))], 'a')
        _drain(manager)
        assert not list(drive.iterdir())
        assert manager.clip('a').directory.parent == roots[-1] and _grey(manager.frame('a', 5), 5)
    finally:
        manager.close()


@pytest.mark.parametrize('legacy', [False, True])
def test_restart_remembers_used_drive_across_cache_types_without_claiming_bare_mount(tmp_path, legacy):
    drive, offline = tmp_path / 'take-private', tmp_path / 'offline'
    drive.mkdir()
    settings = {'cache-roots': str(drive)}
    roots = cache_storage.cache_locations(tmp_path / 'local/proxies', settings)
    claim = cache_storage._drive_claim(drive)
    if legacy:
        roots[0].mkdir(parents=True)
        (roots[0].parent / '.owner').write_bytes(cache_storage._MARK)
    assert cache_storage.cache_drive_ready(roots[0])
    assert cache_storage.available_locations(roots) == ((roots[0],) if legacy else ())
    assert not claim.parent.exists()  # Read-only checks never register a folder.
    assert cache_storage.available_locations(roots, create=True) == roots
    assert list(claim.parent.iterdir()) == [claim]
    assert stat.S_IMODE(claim.parent.stat().st_mode) == 0o700 and stat.S_IMODE(claim.stat().st_mode) == 0o600
    assert len(claim.name) == 64 and drive.name not in claim.name and claim.read_bytes() == b''
    assert scrub.clear_proxies(roots) == 0
    drive.rename(offline)
    drive.mkdir()

    # A fresh inventory, even with a different local cache, must not write to the bare mount.
    for kind in ('renders', 'proxies'):
        restarted = cache_storage.cache_locations(tmp_path / 'new-local' / kind, settings)
        assert not cache_storage.cache_drive_ready(restarted[0])
        assert cache_storage.available_locations(restarted, create=True) == (restarted[-1],)
        assert not list(drive.iterdir())
    replacement = drive / 'new-cache'
    replacement.mkdir()
    new = cache_storage.cache_locations(roots[-1], {'cache-roots': str(replacement)})
    assert cache_storage.available_locations(new, create=True) == new
    drive.rename(tmp_path / 'replacement')
    offline.rename(drive)
    assert cache_storage.cache_drive_ready(roots[0])
    assert cache_storage.available_locations(roots, create=True) == roots


@pytest.mark.parametrize('unavailable', ['redirected', 'public', 'occupied', 'read-only', 'denied'])
def test_unusable_state_does_not_initialize_drive(tmp_path, monkeypatch, unavailable):
    drive = tmp_path / 'drive'
    drive.mkdir()
    roots = cache_storage.cache_locations(tmp_path / 'local/proxies', {'cache-roots': str(drive)})
    claim = cache_storage._drive_claim(drive)
    other = tmp_path / 'personal'
    other.mkdir()
    if unavailable == 'redirected':
        claim.parent.parent.mkdir(parents=True)
        claim.parent.symlink_to(other, target_is_directory=True)
    elif unavailable == 'public':
        claim.parent.mkdir(parents=True)
        claim.parent.chmod(0o755)
    elif unavailable == 'occupied':
        claim.parent.mkdir(mode=0o700, parents=True)
        claim.symlink_to(other / 'missing')
    elif unavailable == 'read-only':
        claim.parent.parent.mkdir(parents=True)
        access = os.access
        monkeypatch.setattr(os, 'access', lambda path, mode: path != claim.parent.parent and access(path, mode))
    else:
        def denied(**_kwargs):
            raise PermissionError('State is read-only')
        monkeypatch.setattr(cache_storage, 'TemporaryDirectory', denied)
    assert cache_storage.available_locations(roots, create=True) == (roots[-1],)
    assert not list(drive.iterdir()) and not list(other.iterdir())
    if unavailable != 'denied':
        assert not cache_storage.cache_drive_ready(roots[0])


def test_unmarked_cache_namespace_does_not_register_or_block_a_later_first_use(tmp_path):
    drive = tmp_path / 'drive'
    roots = cache_storage.cache_locations(tmp_path / 'local/proxies', {'cache-roots': str(drive)})
    namespace = roots[0].parent
    namespace.mkdir(parents=True)
    (namespace / 'original').write_bytes(b'keep')
    assert cache_storage.available_locations(roots, create=True) == (roots[-1],)
    assert not cache_storage._drive_claim(drive).exists()
    assert not (namespace / '.owner').exists() and (namespace / 'original').read_bytes() == b'keep'
    namespace.rename(drive / 'personal')
    assert cache_storage.available_locations(roots, create=True) == roots


def test_error_during_external_lookup_does_not_hide_verified_local_windows(tmp_path, monkeypatch):
    roots = _dedicated(tmp_path)
    sequence = _sequence(tmp_path, 'A', 12)
    manager, _ = _manager(tmp_path, monkeypatch, roots=roots)
    try:
        _drain(manager)
        unavailable = roots[1] / scrub._fingerprint(sequence, scrub.QUALITY['medium'])
        original = Path.is_symlink
        def disconnected(path):
            if path == unavailable:
                raise OSError('Device disappeared')
            return original(path)
        monkeypatch.setattr(Path, 'is_symlink', disconnected)
        manager.set_clips([('a', sequence)], 'a')
        _drain(manager)
        assert manager.clip('a').directory.parent == roots[-1] and _grey(manager.frame('a', 5), 5)
        assert scrub.proxy_coverage(roots, [sequence], 'medium').ready == (0,)
        total, by_clip = scrub.project_proxy_usage(roots, [sequence], 'medium')
        assert total > 0 and by_clip == (total,)
    finally:
        manager.close()


def test_idle_eviction_and_scratch_cleanup_respect_folder_identity(tmp_path, monkeypatch):
    roots = _dedicated(tmp_path)
    sequence = _sequence(tmp_path, 'A', 12)
    seed, _ = _manager(tmp_path, monkeypatch, roots=roots)
    try:
        seed.set_clips([('a', sequence)], 'a')
        _drain(seed)
        folder = seed.clip('a').directory
        os.utime(folder / 'meta.json', (1, 1))
    finally:
        seed.close()
    manager, _ = _manager(tmp_path, monkeypatch, roots=roots, idle_days=1)
    try:
        manager._future.result(timeout=5)
        drive, offline = tmp_path / 'drive', tmp_path / 'offline'
        drive.rename(offline)
        shutil.copytree(offline, drive)
        assert (folder / 'meta.json').stat().st_mtime == 1
        scratch = Path(manager.directory.name)
        scratch.rename(tmp_path / 'parked')
        scratch.mkdir()
        (scratch / '.lock').touch()
        photo = scratch / 'frame.jpg'
        photo.write_bytes(b'original')
        _drain(manager)
        assert (folder / 'w000000.ptmproxy').is_file()
    finally:
        manager.close()
    assert photo.read_bytes() == b'original'


def test_analysis_cache_refuses_redirected_ancestor_and_preserves_existing_measurements(tmp_path):
    sequence, _ = _fixture(tmp_path)
    root = tmp_path / 'cache' / 'analyses'
    writer = Writer(root)
    _pass(sequence, writer)
    entry, = root.iterdir()
    expected = entry.read_bytes()
    root.parent.rename(tmp_path / 'elsewhere')
    root.parent.symlink_to(tmp_path / 'elsewhere', target_is_directory=True)
    _pass(sequence, writer)
    assert writer.calls == 2 and entry.read_bytes() == expected


def test_analysis_eviction_and_publish_stay_on_locked_directory(tmp_path, monkeypatch):
    from timelapse_maker.deflicker import HEADER, SAMPLE
    sequence, writer = _fixture(tmp_path)
    root = writer.analysis_cache
    root.mkdir()
    usage = analysis_cache.shutil.disk_usage
    parked = tmp_path / 'parked'
    def swap(path):
        if not parked.exists():
            root.rename(parked)
            root.mkdir()
            (root / ('a' * 64 + '.ptmanalysis')).write_bytes(b'keep this')
        return usage(path)
    monkeypatch.setattr(analysis_cache.shutil, 'disk_usage', swap)
    monkeypatch.setattr(analysis_cache, '_CAP', 32 + HEADER.size + SAMPLE.size * sequence.frame_count)
    _pass(sequence, writer)
    original, = root.iterdir()
    assert original.read_bytes() == b'keep this'
    assert len(list(parked.glob('*.ptmanalysis'))) == 1


def test_proxy_dialog_refresh_reports_unavailable_drive_without_probing_on_gtk(tmp_path, monkeypatch):
    from timelapse_maker.app import Gdk
    from timelapse_maker import cache_ui
    from timelapse_maker.engine import Sequence
    from timelapse_maker.project import Project, SequenceRef
    from test_relink_ui import window_for_test, settle
    if Gdk.Display.get_default() is None:
        pytest.skip('Requires a GTK display')
    drive = tmp_path / 'detached'
    monkeypatch.setattr(cache_ui, 'runtime_values', lambda: {'cache-roots': str(drive)})
    probes = []
    def probe(root):
        probes.append(threading.current_thread())
        return cache_storage.cache_drive_ready(root)
    monkeypatch.setattr(cache_ui, 'cache_drive_ready', probe)
    window = window_for_test()
    fake = _sequence(tmp_path, 'A', 2)
    take = Sequence(fake.directory, fake.prefix, fake.suffix, 0, 4, fake.frames)
    ref = SequenceRef.of(take)
    window.history = SimpleNamespace(current=Project(selected_sequences=(ref,)))
    window.sequences, window.active_ref = [take], ref
    window._sequence_indices = {ref: 0}
    window._proxy_root = lambda: tmp_path / 'local'
    window._choosing_sequences = lambda: False
    try:
        dialog = cache_ui.present_cache(window)
        settle()
        assert dialog.drive_status.get_visible() and not drive.exists()
        drive.mkdir()
        dialog.refresh.emit('clicked')
        settle()
        assert not dialog.drive_status.get_visible() and not list(drive.iterdir())
        assert len(probes) == 2 and threading.main_thread() not in probes
    finally:
        cache_ui.cancel_cache(window)
        settle()
        window.destroy()
        settle()


@pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='Requires the guarded native queue')
def test_native_preview_recovers_locally_after_cache_drive_loss(tmp_path, monkeypatch, image_loader):
    """Exercise the installed viewer, its asynchronous disk miss and the normal still fallback."""
    from timelapse_maker.app import Gdk, GdkPixbuf
    from test_scrub_gui import _open, _until, settle, window_for_test
    if Gdk.Display.get_default() is None:
        pytest.skip('Requires the guarded Wayland display')
    roots = _dedicated(tmp_path)
    photos = tmp_path / 'photos'
    photos.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    originals = {}
    for i in range(6):
        image.fill(((32 + i * 32) * 0x01010100) | 0xff)
        path = photos / f'S{i:03}.png'
        image.savev(str(path), 'png', [], [])
        originals[path] = path.read_bytes()
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_proxy_roots', lambda: roots)
    try:
        _open(window, photos, tmp_path, monkeypatch)
        def filled():
            window._start_still_preview()
            manager = window._scrub_cache
            return manager is not None and manager.ready(window.active_ref, 0, 5)
        assert _until(filled)
        manager, ref, project = window._scrub_cache, window.active_ref, window.history.current
        assert manager.clip(ref).directory.parent == roots[1]
        drive, offline = tmp_path / 'drive', tmp_path / 'offline'
        drive.rename(offline)
        index = 5 if window._preview_index < 3 else 0
        window.preview_slider.set_value(index)

        def shown(i):
            return (window._shown_path == photos / f'S{i:03}.png' and window.preview_pixbuf is not None
                    and not window._still_runner and not window._still_pending and not window._scrub_waiting
                    and abs(window.preview_pixbuf.get_pixels()[0] - (32 + i * 32)) <= 3)
        assert _until(lambda: shown(index))
        assert _until(lambda: manager.ready(ref, 0, 5) and manager.clip(ref).directory.parent == roots[-1])
        assert not drive.exists() and list(offline.rglob('*.ptmproxy'))
        offline.rename(drive)
        window.preview_slider.set_value(5 - index)
        assert _until(lambda: shown(5 - index))
        assert window.history.current == project and not window.play_button.get_active()
    finally:
        window._stop_background_work()
        window.destroy()
        settle()
    assert all(path.read_bytes() == data for path, data in originals.items())
