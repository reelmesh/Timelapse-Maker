from timelapse_maker import presets
from timelapse_maker.engine import RenderSettings


def test_find_preset_finds_saved_and_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(presets, "preset_dir", lambda: tmp_path)
    presets.save_preset("MyRender", RenderSettings())

    found = presets.find_preset("MyRender")
    assert found is not None and found.is_file()
    assert presets.find_preset("nonexistent") is None
