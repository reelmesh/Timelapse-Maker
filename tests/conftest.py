import pytest


@pytest.fixture(autouse=True)
def private_export_lock(tmp_path, monkeypatch):
    """Exports take a machine-wide lock; tests must not contend with a real export running on this machine."""
    from timelapse_maker import rendering
    monkeypatch.setattr(rendering, "_export_lock_path", lambda: tmp_path / "export.lock")
