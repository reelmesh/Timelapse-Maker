"""Editor-ready output check: pure, no display."""
from timelapse_maker.editor_check import check_outputs, check_summary, describe, editor_check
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
        depth = editor_check(RenderSettings(codec_id=codec_id), 1920, 1080, 24)['bit_depth']
        assert depth in (8, 10, 12, 16)
        assert (depth == 12) == (codec_id == 'av1_12bit_webm')
        assert (depth == 16) == (codec_id in ('ffv1_mkv', 'ffvhuff_mkv', 'raw_rgb_mov'))
    assert dict(describe(editor_check(RenderSettings(output_range='full'), 1920, 1080, 24)))['Colour range'] == 'Full (video)'
    assert editor_check(RenderSettings(codec_id='ffv1_mkv'), 1921, 1081, 24)['colour_range'] == 'full'


def test_full_chroma_profiles_explain_precision_and_compatibility():
    for codec in ('prores_4444_mov', 'prores_4444_xq_mov', 'dnxhr_444_mov',
                  'h264_lossless_mp4', 'h265_lossless_mp4'):
        check = editor_check(RenderSettings(codec_id=codec), 1921, 1081, 24)
        assert (check['chroma'], check['bit_depth'], check['colour_range']) == ('4:4:4', 10, 'limited')
        warnings = ' '.join(check['warnings'])
        assert 'odd' not in warnings
        if codec.startswith('prores'):
            assert 'no alpha' in check['codec'] and dict(describe(check))['Bit depth'] == '10-bit input'
        if 'lossless' in codec:
            assert 'after conversion' in warnings and 'FFV1' in warnings
    assert '256 × 120' in ' '.join(editor_check(RenderSettings(codec_id='dnxhr_lb_mov'), 240, 112, 24)['warnings'])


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


def test_resolve_free_advice_offers_editing_formats_across_delivery_profiles():
    for codec in CODECS:
        warnings = ' '.join(editor_check(RenderSettings(codec_id=codec), 1920, 1080, 24)['warnings'])
        if codec.startswith(('h264', 'h265', 'av1')):
            assert 'Resolve Free on Linux' in warnings
            assert 'ProRes or DNxHR HQX (MOV)' in warnings
        else:
            assert 'Resolve Free on Linux' not in warnings


def test_outputs_compared():
    a, b = RenderSettings(codec_id='prores_mov'), RenderSettings(codec_id='prores_mov', input_fps=25, output_fps=25)
    checks = check_outputs([('a.mov', a, 1920, 1080, 24), ('b.mov', b, 1280, 720, 25)])
    assert [c['name'] for c in checks] == ['a.mov', 'b.mov']
    assert any('25 fps' in w for w in checks[0]['warnings']) and any('different size' in w for w in checks[1]['warnings'])
    assert check_outputs([('a.mov', a, 1920, 1080, 24)])[0]['warnings'] == []


def test_exact_rate_and_mov_timecode_stay_distinct_from_decimal():
    exact = RenderSettings(codec_id='prores_mov', input_fps=23.976, output_fps=24000 / 1001,
                           rate='24000/1001', timecode='01:00:00:00')
    decimal = RenderSettings(codec_id='prores_mov', input_fps=23.976, output_fps=23.976)
    a, b = check_outputs([('a.mov', exact, 1920, 1080, 240), ('b.mov', decimal, 1920, 1080, 240)])
    assert dict(describe(a))['Frame rate'] == '24000/1001 fps'
    assert dict(describe(a))['MOV start'] == '01:00:00:00'
    assert dict(describe(b))['Frame rate'] == '23.976 fps' and 'MOV start' not in dict(describe(b))
    assert any('Input 23.976 fps and output 24000/1001 fps' in w for w in a['warnings'])
    assert any('Other outputs use 23.976 fps' in w for w in a['warnings'])
    assert any('Other outputs use 24000/1001 fps' in w for w in b['warnings'])
    assert any('decimal rate' in w for w in b['warnings'])
    assert not any('decimal rate' in w for w in a['warnings'])


def test_tag_only_is_not_a_transfer_conversion():
    def warning(colour):
        settings = RenderSettings(codec_id='prores_mov', output_colour=colour)
        return ' '.join(editor_check(settings, 1920, 1080, 24)['warnings'])

    assert 'Tag only · Rec. 709' in warning('tag-bt709')
    assert 'Tag only · sRGB' in warning('tag-srgb')
    assert 'requires a tagged sRGB picture' in warning('convert-bt709')
    assert warning('source') == ''


def test_complete_editor_check_needs_a_destination_and_all_results():
    checks = check_outputs([('a.mov', RenderSettings(codec_id='prores_mov'), 1920, 1080, 24)])
    errors = [('b.mov', 'Cannot measure dimensions')]
    assert check_summary([]) == 'No planned files.'
    assert check_summary([], errors) == '0 outputs checked · 1 failed'
    assert check_summary(checks, errors) == '1 output checked · 1 failed'
    assert check_summary(checks, skipped=2) == '1 output checked · 2 more not checked'
    assert check_summary(checks, destination=False) == '1 output checked · choose an output folder'
    assert check_summary(checks) == '1 output checked · ready for an editor'
