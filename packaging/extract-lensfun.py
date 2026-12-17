#!/usr/bin/env python3
"""Reproduce the pinned Lensfun calibration subset without native dependencies.

Per rectilinear lens group: distortion ``calibrations``; ``tca`` entries
``{"focal","model","coefficients"}`` with poly3 coefficients in Lensfun Terms
order ``[vr, vb, cr, cb, br, bb]`` and linear ``[kr, kb]`` (missing attributes take
Lensfun's defaults v=1, c=b=0); ``vignetting`` rows ``[focal, aperture, distance,
k1, k2, k3]`` (pa model); and ``focal_range`` ``[min, max]`` as Lensfun's
GuessParameters derives it, needed by its vignetting interpolation distance.
Top-level ``mounts`` maps a mount name to its Lensfun compatible mounts.
"""
import argparse
import hashlib
import json
import re
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'timelapse_maker/data/lensfun'
COEFFICIENTS = {'poly3': ('k1',), 'poly5': ('k1', 'k2'), 'ptlens': ('a', 'b', 'c')}


def text(element, tag, default=''):
    # Preserve the original identity strings, including whitespace; omit translated aliases.
    return next((child.text for child in element.findall(tag)
                 if 'lang' not in child.attrib and child.text), default)


def aspect(value):
    parts = value.split(':')
    return float(parts[0]) / float(parts[1]) if len(parts) == 2 else float(value)


# lens.cpp lens_name_regex, in order; groups give (min focal, max focal, min aperture).
NAME_PATTERNS = (
    (r'(\s+|^)([0-9]+[0-9.]*)(-[0-9]+[0-9.]*)?(mm)?\s+(f/|f|1/|1:)?([0-9.]+)(-[0-9.]+)?', (2, 3, 6)),
    (r'\s+1:([0-9.]+)(-[0-9.]+)?\s+([0-9.]+)(-[0-9.]+)?(mm)?', (3, 4, 1)),
    (r'([0-9.]+)(-[0-9.]+)?\s*/\s*([0-9.]+)(-[0-9.]+)?', (3, 4, 1)),
)


def atof(value):
    match = re.match(r'\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?', value or '')
    return float(match.group(0)) if match else 0.


def focal_range(lens, focals):
    """lfLens::GuessParameters: name/explicit range widened by every calibration focal."""
    element = lens.find('focal')
    low = high = 0.
    if element is not None:
        low = atof(element.get('min', element.get('value')))
        high = atof(element.get('max', element.get('value')))
    aperture = lens.find('aperture')
    known_aperture = aperture is not None and atof(aperture.get('min', aperture.get('value')))
    minf, maxf = float('inf'), float('-inf')
    model = text(lens, 'model')
    if (not known_aperture or not low) and not any(word in model for word in ('adapter', 'reducer', 'booster', 'extender', 'converter')):
        for pattern, groups in NAME_PATTERNS:
            match = re.search(pattern, model, re.IGNORECASE)
            if match:
                if match.group(groups[0]): minf = atof(match.group(groups[0]).lstrip('-'))
                if match.group(groups[1]): maxf = atof(match.group(groups[1]).lstrip('-'))
                break
    if not known_aperture or not low:
        minf, maxf = min([minf, *focals]), max([maxf, *focals])
    low = low or (minf if minf != float('inf') else 0.)
    high = high or (maxf if maxf != float('-inf') else 0.)
    return [low, high or low]


def extract(source, provenance):
    result = {'cameras': [], 'lenses': [], 'mounts': {}}
    for name, digest in sorted(provenance['xml_sha256'].items()):
        if Path(name).name != name or not name.endswith('.xml'):
            raise ValueError(f'Invalid source filename: {name}')
        path = Path(source) / name
        if path.is_symlink():
            raise ValueError(f'Source must not be a symlink: {name}')
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f'Lensfun source hash mismatch: {name}')
        tree = ET.fromstring(data)
        for camera in tree.findall('camera'):
            result['cameras'].append({'maker': text(camera, 'maker'), 'model': text(camera, 'model'),
                                      'crop': float(text(camera, 'cropfactor', '1')),
                                      'mount': text(camera, 'mount')})
        for mount in tree.findall('mount'):
            compat = [element.text for element in mount.findall('compat') if element.text]
            if compat:
                result['mounts'][text(mount, 'name')] = compat
        for lens in tree.findall('lens'):
            if text(lens, 'type', 'rectilinear') != 'rectilinear' or lens.find('center') is not None:
                continue
            calibrations = []
            for distortion in lens.findall('calibration/distortion'):
                model = distortion.get('model')
                keys = COEFFICIENTS.get(model)
                if keys and all(key in distortion.attrib for key in keys):
                    calibrations.append({'focal': float(distortion.get('focal')), 'model': model,
                                         'coefficients': [float(distortion.get(key)) for key in keys]})
            tca = []
            for element in lens.findall('calibration/tca'):
                model = element.get('model')
                if model in ('poly3', 'linear') and 'focal' in element.attrib:
                    keys = ('vr', 'vb', 'cr', 'cb', 'br', 'bb') if model == 'poly3' else ('kr', 'kb')
                    tca.append({'focal': float(element.get('focal')), 'model': model,
                                'coefficients': [float(element.get(key, 1 if i < 2 else 0)) for i, key in enumerate(keys)]})
            vignetting = [[float(element.get(key, 0)) for key in ('focal', 'aperture', 'distance', 'k1', 'k2', 'k3')]
                          for element in lens.findall('calibration/vignetting')
                          if element.get('model') == 'pa' and all(element.get(key) for key in ('focal', 'aperture', 'distance'))]
            if calibrations or tca or vignetting:
                entry = {'maker': text(lens, 'maker'), 'model': text(lens, 'model'),
                         'mounts': [mount.text for mount in lens.findall('mount')],
                         'crop': float(text(lens, 'cropfactor', '1')),
                         'aspect': aspect(text(lens, 'aspect-ratio', '3:2')),
                         'calibrations': calibrations,
                         'source': f'lensfun:{name}:{digest}'}
                if tca:
                    entry['tca'] = tca
                if vignetting:
                    focals = [float(e.get('focal')) for kind in ('distortion', 'tca', 'vignetting', 'crop', 'field_of_view', 'real-focal-length')
                              for e in lens.findall(f'calibration/{kind}') if e.get('focal')]
                    entry['focal_range'] = focal_range(lens, focals)
                    entry['vignetting'] = vignetting
                result['lenses'].append(entry)
    return (json.dumps(result, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT / 'packaging/lensfun-source/xml')
    parser.add_argument('--provenance', type=Path, default=DATA / 'provenance.json')
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--check', type=Path, help='Compare generated bytes with an existing file')
    target.add_argument('--output', type=Path, help='Create a new file; existing files are refused')
    args = parser.parse_args()
    result = extract(args.source, json.loads(args.provenance.read_text(encoding='utf-8')))
    if args.check:
        if args.check.read_bytes() != result:
            raise ValueError(f'Generated calibration data differs from {args.check}')
    else:
        with args.output.open('xb') as handle:
            handle.write(result)
    data = json.loads(result)
    print(json.dumps({'cameras': len(data['cameras']), 'lens_groups': len(data['lenses']),
                      'sha256': hashlib.sha256(result).hexdigest(), 'checked': bool(args.check)}))


if __name__ == '__main__':
    main()
