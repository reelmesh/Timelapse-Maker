"""Explicit lens selections and bounded Panasonic header fallback."""
from dataclasses import asdict,replace
import math
import os
from pathlib import Path
import struct
import pytest
from timelapse_maker.engine import RenderSettings
from timelapse_maker.lens import (camera_choices,compile_lens,lens_choices,matched_lens_name,
                                 select_lens_profile,validate_lens)
from timelapse_maker.metadata import inspect_file
from test_metadata import png,chunk,tiff

CAMERA='Panasonic DMC-G7'
LENS='Lumix G Vario 45-200mm f/4.0-5.6 Mega OIS'
RAW='LUMIX G VARIO 45-200/F4.0-5.6'


def maker_photo(*,standard=None,bad=False):
    note=b'Panasonic\0\0\0'+struct.pack('<H',1)+struct.pack('<HHI',0x51,2,len(RAW)+1)+b'PTR!'+b'\0'*4+RAW.encode()+b'\0'
    tags=[(271,2,'Panasonic'),(272,2,'DMC-G7'),(37386,5,(45,1)),(37500,7,list(note))]
    if standard:tags.append((42036,2,standard))
    data=bytearray(tiff(tags));start=data.index(b'Panasonic\0\0\0')
    struct.pack_into('<I',data,data.index(b'PTR!'),0xffffffff if bad else start+30)
    return png(chunk(b'eXIf',bytes(data)))


def test_panasonic_makernote_lens_preserves_standard_precedence_and_bounds(tmp_path):
    photo=tmp_path/'photo.png';photo.write_bytes(maker_photo())
    metadata=inspect_file(photo)
    assert metadata['lens']==RAW
    assert metadata['lens_metadata_source']=='Panasonic MakerNote LensType'
    camera=next(c for c in camera_choices() if c['model']=='DMC-G7')
    assert matched_lens_name(camera,RAW)==LENS
    assert lens_choices(metadata,(640,480))[0].lens==LENS
    photo.write_bytes(maker_photo(standard='standard lens'))
    assert inspect_file(photo)['lens']=='standard lens'
    photo.write_bytes(maker_photo(bad=True))
    with pytest.raises(ValueError,match='Panasonic lens model offset'):
        inspect_file(photo)


def test_manual_profile_overrides_identity_but_not_raster_and_roundtrips():
    profile=select_lens_profile(CAMERA,LENS,61,(4592,2584))
    assert (profile.selection,profile.geometry)==('manual','center_crop')
    settings=RenderSettings(lens_profile=asdict(profile))
    assert settings.lens_profile==profile
    for metadata in ({},{'camera_make':'Different','lens':'Different'}):
        validate_lens(settings,profile.size,metadata)
    with pytest.raises(ValueError,match='raster'):validate_lens(settings,(640,480),{})
    # Metadata-mode selection follows Lensfun's raster-diagonal normalization at any aspect.
    assert select_lens_profile(CAMERA,LENS,61,(4592,2584),manual=False).geometry=='full_sensor'
    # Between calibrated focal lengths Lensfun interpolates rather than refusing.
    assert len(select_lens_profile(CAMERA,LENS,60,(640,480)).calibrated_focals)>1
    with pytest.raises(ValueError):RenderSettings(lens_profile=asdict(profile)|{'selection':'guessed'})
    legacy=asdict(select_lens_profile(CAMERA,LENS,61,(640,480),manual=False))
    legacy.pop('selection');legacy.pop('geometry')
    restored=RenderSettings(lens_profile=legacy).lens_profile
    assert (restored.selection,restored.geometry)==('metadata','full_sensor')


@pytest.mark.parametrize('size',[(4592,2584),(2584,4592),(1000,1000)])
def test_center_crop_uses_virtual_sensor_not_cropped_diagonal(size):
    profile=select_lens_profile(CAMERA,LENS,61,size)
    field=compile_lens(RenderSettings(lens_profile=profile),size)
    long,short=max(size)-1,min(size)-1
    sensor_long=max(long,short*profile.aspect_ratio)
    sensor_short=max(short,long/profile.aspect_ratio)
    expected=2*math.sqrt(profile.aspect_ratio**2+1)/math.hypot(sensor_long,sensor_short)
    assert field.stages[0][2]==pytest.approx(expected)
    assert field.map_point(size[0]/2,size[1]/2)==pytest.approx((size[0]/2,size[1]/2))
    assert field.stages[0][2] < 2*math.sqrt(profile.aspect_ratio**2+1)/math.hypot(size[0]-1,size[1]-1)


def test_zero_distortion_calibration_is_valid_and_does_not_guess_from_focal():
    profile=select_lens_profile(CAMERA,LENS,45,(4592,2584))
    assert profile.coefficients==(0.,0.,0.)
    assert not compile_lens(RenderSettings(lens_profile=profile),profile.size).active
    assert not lens_choices({'camera_make':'Panasonic','camera_model':'DMC-G7','focal_length_mm':45},profile.size)


@pytest.mark.skipif(not os.environ.get('PTM_REAL_PHOTOS'),reason='optional read-only user photo header')
def test_real_panasonic_header_and_explicit_profile():
    path=Path(os.environ['PTM_REAL_PHOTOS'])/'P1250061.JPG'
    if not path.is_file():pytest.skip('sample unavailable')
    metadata=inspect_file(path)
    assert metadata['lens']==RAW
    camera=next(c for c in camera_choices() if c['model']=='DMC-G7')
    profile=select_lens_profile(CAMERA,matched_lens_name(camera,metadata['lens']),metadata['focal_length_mm'],
        (metadata['width'],metadata['height']))
    validate_lens(RenderSettings(lens_profile=profile),profile.size,metadata)


def test_ambiguous_spelling_alias_is_not_selected(monkeypatch):
    import timelapse_maker.lens as lens_module
    monkeypatch.setattr(lens_module,'camera_lenses',lambda camera:(LENS,LENS.replace('Mega OIS','Power OIS')))
    assert matched_lens_name({},RAW) is None
