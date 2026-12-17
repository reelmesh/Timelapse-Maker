from dataclasses import replace
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from timelapse_maker import rendering
from timelapse_maker.combined import combined_path
from timelapse_maker.engine import CODECS, RenderSettings, Sequence, _safe_slug, _source_id, legacy_output_path, output_path
from timelapse_maker.naming import DEFAULT_TEMPLATE, LEGACY_TEMPLATE, disambiguate, render_name, validate_template
from timelapse_maker.project import Project, SequenceRef

VALUES = dict(prefix="Night sky", sequence="P1290001", folder="photos", codec="h264", fps="24fps", size="original")


def sequence(directory, prefix="P", first=1290001):
    frames = tuple(directory / f"{prefix}{first + i}.JPG" for i in range(3))
    return Sequence(directory, prefix, ".JPG", first, 7, frames)


@pytest.mark.parametrize("template, message", [
    ("", "empty"), ("   ", "empty"), ("{nope}", "Unknown"), ("{prefix:>9}", "Unknown"), ("{}", "Unknown"),
    ("{prefix", "unbalanced"), ("prefix}", "unbalanced"), ("x" * 201, "200"), ("a/{prefix}", "cannot contain"),
    ("a\\{prefix}", "cannot contain"), ("a\0b", "cannot contain"), (" – ", "empty file name"),
])
def test_validate_template_rejects_with_readable_messages(template, message):
    with pytest.raises(ValueError, match=message):
        validate_template(template)


@pytest.mark.parametrize("template", [DEFAULT_TEMPLATE, LEGACY_TEMPLATE, "{folder} {sequence} {codec} {fps} {size}", "Shot"])
def test_validate_template_accepts(template):
    validate_template(template)


def test_render_name_defaults_and_dangling_separators():
    assert render_name(DEFAULT_TEMPLATE, **VALUES) == "Night sky – P1290001"
    assert render_name(DEFAULT_TEMPLATE, **{**VALUES, "prefix": ""}) == "P1290001"
    assert render_name("{sequence} – {prefix}", **{**VALUES, "prefix": ""}) == "P1290001"
    assert render_name("{prefix} – {codec} – {sequence}", **{**VALUES, "codec": ""}) == "Night sky – P1290001"
    assert render_name("Shot {prefix}_{sequence}", **{**VALUES, "prefix": ""}) == "Shot P1290001"
    assert render_name("{prefix}", **{**VALUES, "prefix": ""}) == "timelapse"


def test_render_name_is_filesystem_safe_and_bounded():
    name = render_name(DEFAULT_TEMPLATE, **{**VALUES, "prefix": 'a/b\\c:d*e?"f<g>h|i\x01j  k.'})
    assert name == "a_b_c_d_e__f_g_h_i_j k – P1290001"
    assert render_name("{prefix}", **{**VALUES, "prefix": "..hidden.."}) == "hidden"
    assert render_name("{prefix}", **{**VALUES, "prefix": "CON"}) == "CON_"
    long = render_name(DEFAULT_TEMPLATE, **{**VALUES, "prefix": "é" * 300})
    assert len(long.encode()) <= 200 and long == "é" * 100


def test_output_path_uses_readable_names(tmp_path):
    seq = sequence(tmp_path / "photos")
    settings = RenderSettings(output_basename="Moon", codec_id="prores_mov", output_fps=30)
    assert output_path(seq, tmp_path, settings, DEFAULT_TEMPLATE) == tmp_path / "Moon – P1290001.mov"
    assert output_path(seq, tmp_path, RenderSettings(), DEFAULT_TEMPLATE).name == "photos – P1290001.mp4"
    assert output_path(seq, tmp_path, settings, "{codec} {fps} {size}").name == "prores 30fps original.mov"
    with pytest.raises(ValueError):
        output_path(seq, tmp_path, settings, "{bad}")


def test_legacy_template_is_the_old_hash_name(tmp_path):
    seq = sequence(tmp_path / "photos")
    settings = RenderSettings(output_basename="my film", retime_enabled=True, retime_speed=2.0)
    expected = tmp_path / f"my_film_src{_source_id(seq)}_seq1290001_h264_mp4_24in-24out_original_rt2.mp4"
    assert output_path(seq, tmp_path, settings, LEGACY_TEMPLATE) == legacy_output_path(seq, tmp_path, settings) == expected
    project = SimpleNamespace(settings=settings, input_folder=str(tmp_path / "photos"))
    old = tmp_path / f"{_safe_slug('my film')}_combined_h264_mp4_24fps{CODECS['h264_mp4'].extension}"
    assert combined_path(project, tmp_path, LEGACY_TEMPLATE) == old


def test_combined_default_name_uses_prefix_or_combined(tmp_path):
    project = SimpleNamespace(settings=RenderSettings(output_basename="Moon"), input_folder=str(tmp_path))
    assert combined_path(project, tmp_path, DEFAULT_TEMPLATE) == tmp_path / "Moon.mp4"
    project = SimpleNamespace(settings=RenderSettings(codec_id="ffv1_mkv"), input_folder=str(tmp_path))
    assert combined_path(project, tmp_path, DEFAULT_TEMPLATE) == tmp_path / "Combined.mkv"


def test_disambiguate_is_deterministic_and_avoids_natural_names(tmp_path):
    a, b = tmp_path / "x.mp4", tmp_path / "x (2).mp4"
    assert disambiguate((a, a, b, a)) == (a, tmp_path / "x (3).mp4", b, tmp_path / "x (4).mp4")
    assert disambiguate((a, tmp_path / "X.mp4")) == (a, tmp_path / "X (2).mp4")


def test_planned_outputs_disambiguates_same_frame_names_in_two_folders(tmp_path):
    first, second = sequence(tmp_path / "day1"), sequence(tmp_path / "day2")
    project = Project(input_folder=str(tmp_path), settings=RenderSettings(output_basename="Trip"),
                      selected_sequences=(SequenceRef.of(first), SequenceRef.of(second)))
    paths = rendering.planned_outputs(project, [first, second], tmp_path / "out", DEFAULT_TEMPLATE)
    names = [path.name for path in paths]
    assert len(set(names)) == 2 and all(re.fullmatch(r"Trip – P1290001 \([0-9a-f]{6}\)\.mp4", name) for name in names)
    # The suffix is stable: exporting only the second sequence later must not reuse the first one's name.
    alone = replace(project, selected_sequences=(SequenceRef.of(second),))
    assert rendering.planned_outputs(alone, [first, second], tmp_path / "out", DEFAULT_TEMPLATE) == (paths[1],)
    legacy = rendering.planned_outputs(project, [first, second], tmp_path / "out", LEGACY_TEMPLATE)
    assert len(set(legacy)) == 2 and all("_src" in path.name for path in legacy)


def test_planned_outputs_reads_the_preference_when_no_template(tmp_path, monkeypatch):
    seq = sequence(tmp_path / "photos")
    project = Project(input_folder=str(tmp_path), selected_sequences=(SequenceRef.of(seq),))
    monkeypatch.setattr("timelapse_maker.preferences.runtime_values", lambda: {"export-name-template": "{folder}"})
    assert rendering.planned_outputs(project, [seq], tmp_path) == (tmp_path / "photos.mp4",)
    monkeypatch.setattr("timelapse_maker.preferences.runtime_values", lambda: {})
    assert rendering.planned_outputs(project, [seq], tmp_path) == (tmp_path / "photos – P1290001.mp4",)


def test_eta_text_thresholds():
    pytest.importorskip("gi")
    from timelapse_maker.export_ui import eta_text, format_duration
    assert eta_text(0, 0.01, 100) is None
    assert eta_text(0, 0.5, 2.9) is None
    assert eta_text(0, 0.5, 4) == "Less than 10 s left"
    assert eta_text(0, 0.5, 40) == "About 40 s left"
    assert eta_text(0, 0.2, 30) == "About 2 min left"
    assert eta_text(0, 0.02, 3) == "About 2 min left"
    assert format_duration(5) == "5 s" and format_duration(7200) == "2 h 00 min" and format_duration(-1) == "0 s"


def test_cli_render_and_validate_accept_a_name_template():
    from timelapse_maker.cli import _parser
    assert _parser().parse_args(["render", "p.ptm", "--name-template", "legacy"]).name_template == "legacy"
    assert _parser().parse_args(["validate", "p.ptm"]).name_template is None
