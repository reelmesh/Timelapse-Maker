"""Editor-ready output check: pure, no display."""
from timelapse_maker.editor_check import check_outputs, describe, editor_check
from timelapse_maker.engine import CODECS, RenderSettings


def test_prores_is_clean():
    check = editor_check(RenderSettings(codec_id='prores_mov'), 3840, 2160, 240)
    assert (check['bit_depth'], check['chroma'], check['colour_range']) == (10, '4:2:2', 'limited')
    assert check['seconds'] == 10 and check['warnings'] == []
    assert dict(describe(check)) == {
        'Frame rate': '24 fps', 'Size': '3840 × 2160', 'Codec': 'ProRes 422 HQ MOV', 'Bit depth': '10-bit',
        'Chroma': '4:2:2', 'Colour range': 'Limited (video)', 'Duration': '10.00 s · 240 frames'}


def test_every_codec_is_described():
    for codec_id in CODECS:
        assert editor_check(RenderSettings(codec_id=codec_id), 1920, 1080, 24)['bit_depth'] in (8, 10, 16)
    assert editor_check(RenderSettings(codec_id='ffv1_mkv'), 1921, 1081, 24)['colour_range'] == 'full'


def test_warnings():
    def words(**values):
        size = values.pop('size', (1920, 1080))
        return ' '.join(editor_check(RenderSettings(**values), *size, 48)['warnings'])
    assert '8-bit' in words()                                  # H.264 default
    assert 'standard editing rate' in words(codec_id='prores_mov', input_fps=17, output_fps=17)
    assert 'dropped or repeated' in words(codec_id='prores_mov', input_fps=30, output_fps=24)
    assert 'odd' in words(codec_id='prores_mov', size=(1921, 1080))
    assert 'odd' in words(codec_id='h265_10bit_mp4', size=(1920, 1081))
    assert 'odd' not in words(codec_id='prores_mov', size=(1920, 1081))  # 4:2:2 only halves width
    assert 'WebM' in words(codec_id='vp9_10bit_webm')
    assert 'hardware decoders' in words(codec_id='h265_10bit_mp4', size=(6016, 4000))
    assert words(codec_id='dnxhr_hqx_mov') == ''


def test_outputs_compared():
    a, b = RenderSettings(codec_id='prores_mov'), RenderSettings(codec_id='prores_mov', input_fps=25, output_fps=25)
    checks = check_outputs([('a.mov', a, 1920, 1080, 24), ('b.mov', b, 1280, 720, 25)])
    assert [c['name'] for c in checks] == ['a.mov', 'b.mov']
    assert any('25 fps' in w for w in checks[0]['warnings']) and any('different size' in w for w in checks[1]['warnings'])
    assert check_outputs([('a.mov', a, 1920, 1080, 24)])[0]['warnings'] == []
