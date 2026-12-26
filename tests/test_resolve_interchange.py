"""Check portable assembly coordinates without invoking an encoder or Resolve."""
import csv
from dataclasses import replace
from fractions import Fraction
import json
from xml.etree import ElementTree as ET

import pytest

from timelapse_maker.resolve_interchange import write_interchange
from test_resolve_handoff import reviewed, saved_shoot


@pytest.mark.parametrize('combined', [False, True])
@pytest.mark.parametrize('rate,tc,start,drop', [
    ('30000/1001', '00:00:59;28', 1798, 2),
    ('60000/1001', '00:00:59;58', 3598, 4),
])
def test_moved_assemblies_keep_drop_frame_and_clip_relative_markers(
        reviewed, saved_shoot, tmp_path, combined, rate, tc, start, drop):
    session, _, _ = saved_shoot
    ref, = session.current.selected_sequences
    project = session.current.with_markers(ref, range(5)).duplicate_edit(ref)
    fps = Fraction(rate)
    settings = replace(project.settings, codec_id='prores_mov', timecode=tc, rate=rate,
                       input_fps=float(fps), output_fps=float(fps), hold_seconds=3 / float(fps),
                       trim_cuts=((3, 4),), gap_repairs=((1, 'blend', 0, 2),))
    plan = reviewed(replace(project, settings=settings, combine_sequences=combined))
    data = json.loads(plan.document)
    assert data['frames'] == 14  # Two edits of four retained photos with three held ticks each.
    (plan.destination / 'Masters').mkdir(parents=True)
    for asset in data['assets']:
        (plan.destination / asset['master']).write_bytes(b'stand-in')
    write_interchange(plan.destination, data)
    root = plan.destination.rename(tmp_path / 'Moved handoff #2')

    with (root / 'markers.csv').open(newline='', encoding='utf-8') as stream:
        rows = list(csv.DictReader(stream))
    assert [row['status'] for row in rows] == ['mapped', 'ambiguous', 'mapped', 'excluded', 'mapped'] * 2
    xml = ET.parse(root / 'assembly.fcpxml')
    otio = json.loads((root / 'assembly.otio').read_text())
    assert otio['metadata']['timelapse'] == {'rate': rate, 'timecode': tc}
    assert otio['global_start_time']['value'] == start
    assert otio['global_start_time']['rate'] == float(fps)
    assert xml.find('.//sequence').get('tcFormat') == 'DF'
    assert xml.find('.//sequence').get('tcStart') == f'{start / fps}s'
    assert xml.find('.//format').get('frameDuration') == f'{1 / fps}s'
    edl = (root / 'assembly.edl').read_text().splitlines()
    assert 'FCM: DROP FRAME' in edl
    events = [line.split()[-4:] for line in edl if ' V ' in line]
    middle, end = f'00:01:00;{drop + 5:02}', f'00:01:00;{drop + 12:02}'
    assert events == [[tc, middle, tc, middle], [middle if combined else tc, end if combined else middle, middle, end]]

    for i, clip in enumerate(project.clips):
        assembly, source = i * 7, i * 7 if combined else 0
        path = root / data['assets'][0 if combined else i]['master']
        node = xml.findall('.//asset-clip')[i]
        resource = xml.find(f"./resources/asset[@id='{node.get('ref')}']/media-rep")
        timeline = otio['tracks']['children'][0]['children'][i]
        assert path.is_file() and root / resource.get('src') == path
        assert root / timeline['media_references']['DEFAULT_MEDIA']['target_url'] == path
        assert node.get('offset') == f'{(start + assembly) / fps}s'
        assert node.get('start') == f'{(start + source) / fps}s'
        assert timeline['source_range']['start_time']['value'] == start + source
        mapped = [r for r in rows if r['clip_id'] == clip.id and r['status'] == 'mapped']
        assert [int(r['assembly_tick']) for r in mapped] == [assembly, assembly + 2, assembly + 3]
        assert [int(r['asset_tick']) for r in mapped] == [source, source + 2, source + 3]
        assert mapped[1]['timecode'] == f'00:01:00;{drop + assembly:02}'
        assert [m.get('value') for m in node.findall('marker')] == [r['id'] for r in mapped]
        assert [m['name'] for m in timeline['markers']] == [r['id'] for r in mapped]
        for marker, note, tick, duration in zip(node.findall('marker'), timeline['markers'], (0, 2, 3), (1, 1, 4)):
            assert marker.get('start') == f'{(start + source + tick) / fps}s'
            assert marker.get('duration') == f'{duration / fps}s'
            assert note['marked_range']['start_time']['value'] == start + source + tick
            assert note['marked_range']['duration']['value'] == duration
