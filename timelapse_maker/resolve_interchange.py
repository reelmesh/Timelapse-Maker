"""One ordered video track, with the same frame clock in every interchange file."""
from __future__ import annotations

from collections import defaultdict
import csv
from dataclasses import dataclass
from fractions import Fraction
import json
from pathlib import Path
from xml.etree import ElementTree as ET

from .relink import _check


FORMATS = ('edl', 'fcpxml', 'otio')


@dataclass(frozen=True)
class Clock:
    rate: Fraction
    timecode: str

    @property
    def drop(self):
        return round(self.rate) // 15 if ';' in self.timecode else 0

    @property
    def start(self):
        hours, minutes, seconds, frames = map(int, self.timecode.replace(';', ':').split(':'))
        minutes += 60 * hours
        return (minutes * 60 + seconds) * round(self.rate) + frames - self.drop * (minutes - minutes // 10)

    def label(self, tick):
        """SMPTE label at a zero-based offset. The caller validates the MOV start clock."""
        fps, drop = round(self.rate), self.drop
        number = self.start + tick
        if drop:
            tens, rest = divmod(number, 600 * fps - 9 * drop)
            number += drop * (tens * 9 + max(0, rest - drop) // (60 * fps - drop))
        seconds, frames = divmod(number, fps)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        return f'{hours:02}:{minutes:02}:{seconds:02}{self.timecode[8]}{frames:02}'

    def seconds(self, frames):
        return f'{frames / self.rate}s'


def _edl(data, clock, stream, cancelled):
    stream.write('TITLE: Timelapse\nFCM: ' + ('DROP FRAME' if clock.drop else 'NON-DROP FRAME') + '\n\n')
    for index, clip in enumerate(data['clips'], 1):
        _check(cancelled)
        asset = data['assets'][clip['asset']]
        start, record, duration = clip['asset_tick'], clip['assembly_tick'], clip['frames']
        times = ' '.join(clock.label(t) for t in (start, start + duration, record, record + duration))
        stream.write(f"{index:03}  {asset['reel']} V     C        {times}\n")
        stream.write(f"* FROM CLIP NAME: {Path(asset['master']).name}\n\n")


def _fcpxml(data, clock, markers, stream, cancelled):
    root = ET.Element('fcpxml', version='1.10')
    resources = ET.SubElement(root, 'resources')
    seconds = clock.seconds
    clock_format = 'DF' if clock.drop else 'NDF'
    for index, asset in enumerate(data['assets']):
        _check(cancelled)
        width, height = asset['size']
        ET.SubElement(resources, 'format', id=f'f{index}', frameDuration=seconds(1),
                      width=str(width), height=str(height))
        item = ET.SubElement(resources, 'asset', id=f'a{index}', name=asset['reel'], format=f'f{index}',
                             hasVideo='1', start=seconds(clock.start), duration=seconds(asset['frames']))
        ET.SubElement(item, 'media-rep', kind='original-media', src='./' + asset['master'])
    event = ET.SubElement(ET.SubElement(root, 'library'), 'event', name='Timelapse')
    project = ET.SubElement(event, 'project', name='Timelapse')
    sequence = ET.SubElement(project, 'sequence', format='f0', duration=seconds(data['frames']),
                             tcStart=seconds(clock.start), tcFormat=clock_format)
    spine = ET.SubElement(sequence, 'spine')
    for index, clip in enumerate(data['clips'], 1):
        _check(cancelled)
        item = ET.SubElement(spine, 'asset-clip', name=f'Timelapse {index}', ref=f"a{clip['asset']}",
                             offset=seconds(clock.start + clip['assembly_tick']),
                             start=seconds(clock.start + clip['asset_tick']), duration=seconds(clip['frames']),
                             format=f"f{clip['asset']}", tcFormat=clock_format)
        for marker in markers[clip['clip_id']]:
            ET.SubElement(item, 'marker', start=seconds(clock.start + marker['asset_tick']),
                          duration=seconds(marker['duration']), value=marker['id'])
    stream.write('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n')
    ET.indent(root)
    ET.ElementTree(root).write(stream, encoding='unicode')


def _otio(data, clock, markers, stream, cancelled):
    def time(tick):
        return dict(OTIO_SCHEMA='RationalTime.1', value=float(tick), rate=float(clock.rate))

    def span(tick, duration):
        return dict(OTIO_SCHEMA='TimeRange.1', start_time=time(clock.start + tick), duration=time(duration))

    children = []
    for index, clip in enumerate(data['clips'], 1):
        _check(cancelled)
        asset = data['assets'][clip['asset']]
        reference = dict(OTIO_SCHEMA='ExternalReference.1', target_url=asset['master'], metadata={},
                         name=asset['reel'], available_range=span(0, asset['frames']), available_image_bounds=None)
        notes = [dict(OTIO_SCHEMA='Marker.2', name=marker['id'], comment='', color='BLUE', metadata={},
                      marked_range=span(marker['asset_tick'], marker['duration']))
                 for marker in markers[clip['clip_id']]]
        children.append(dict(OTIO_SCHEMA='Clip.2', name=f'Timelapse {index}', markers=notes, effects=[], enabled=True,
                             metadata={'timelapse': {'clip_id': clip['clip_id']}},
                             source_range=span(clip['asset_tick'], clip['frames']),
                             active_media_reference_key='DEFAULT_MEDIA', media_references={'DEFAULT_MEDIA': reference}))
    common = dict(markers=[], effects=[], enabled=True, metadata={}, source_range=None)
    track = dict(OTIO_SCHEMA='Track.1', name='V1', kind='Video', children=children, **common)
    stack = dict(OTIO_SCHEMA='Stack.1', name='Tracks', children=[track], **common)
    timeline = dict(OTIO_SCHEMA='Timeline.1', name='Timelapse', tracks=stack, global_start_time=time(clock.start),
                    metadata={'timelapse': {'rate': data['rate'], 'timecode': data['timecode']}})
    json.dump(timeline, stream, indent=2, allow_nan=False)


def write_interchange(folder, data, cancelled=None):
    """Emit only visible, unambiguous markers into timelines. The CSV accounts for every source marker."""
    clock = Clock(Fraction(data['rate']), data['timecode'])
    markers = defaultdict(list)
    with (folder / 'markers.csv').open('x', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=('id', 'clip_id', 'source_index', 'status', 'reason',
                                                   'asset_tick', 'assembly_tick', 'duration', 'timecode'))
        writer.writeheader()
        for marker in data['markers']:
            _check(cancelled)
            writer.writerow(marker)
            if marker['status'] == 'mapped':
                markers[marker['clip_id']].append(marker)
    for name in data['formats']:
        _check(cancelled)
        with (folder / ('assembly.' + name)).open('x', encoding='utf-8') as stream:
            if name == 'edl':
                _edl(data, clock, stream, cancelled)
            elif name == 'fcpxml':
                _fcpxml(data, clock, markers, stream, cancelled)
            elif name == 'otio':
                _otio(data, clock, markers, stream, cancelled)
