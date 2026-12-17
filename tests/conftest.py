import pytest


@pytest.fixture(autouse=True)
def private_export_lock(tmp_path, monkeypatch):
    """Exports take a machine-wide lock; tests must not contend with a real export running on this machine."""
    from timelapse_maker import rendering
    monkeypatch.setattr(rendering, "_export_lock_path", lambda: tmp_path / "export.lock")


@pytest.fixture(scope="session")
def image_loader():
    """GdkPixbuf decodes through glycin loaders started by flatpak-spawn, which needs a session bus and portal
    that `flatpak build` in headless CI does not have."""
    import tempfile
    from pathlib import Path
    from gi.repository import GdkPixbuf, GLib
    with tempfile.TemporaryDirectory() as directory:
        try:
            GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 2, 2).savev(str(Path(directory) / "probe.png"), "png", [], [])
        except GLib.Error as error:
            pytest.skip(f"image loaders unavailable: {error.message.splitlines()[0]}")
