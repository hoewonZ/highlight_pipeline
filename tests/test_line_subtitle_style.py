"""Preview-only subtitle formatting survives serialization and draft generation."""
from copy import deepcopy
import json
import unittest

from pipeline.build_jianying import build_content
from pipeline.preview import validate_preview_tracks


def template():
    duration = 6_000_000
    full = {'start': 0, 'duration': duration}
    position = {'transform': {'x': 0, 'y': -.8}, 'scale': {'x': .55, 'y': .55}}
    rich = {'text': '模板', 'styles': [{'font': {'path': 'template.ttf'}, 'size': 10,
                                     'effectStyle': {'id': 'template-effect'}}]}
    common = {'speed': 1, 'target_timerange': full, 'source_timerange': full, 'clip': position}
    return {'fps': 30, 'duration': duration, 'canvas_config': {'width': 1920, 'height': 1080},
            'tracks': [{'type': kind, 'id': mid, 'segments': [{**deepcopy(common), 'id': mid, 'material_id': mid}]}
                       for kind, mid in [('video', 'main'), ('video', 'left'), ('video', 'right'), ('text', 'text')]],
            'materials': {'videos': [{'id': mid, 'path': path} for mid, path in
                                    [('main', 'movie.mp4'), ('left', 'left.gif'), ('right', 'right.gif')]],
                          'texts': [{'id': 'text', 'content': json.dumps(rich), 'font_size': 10,
                                     'text_size': 60, 'font_path': 'template.ttf'}]}}


STYLE = {'font_path': r'C:\Windows\Fonts\msyh.ttf', 'color': '#FF8000', 'size': 18, 'x': 25, 'y': 20}
BASE_A = {'src': 'sp0', 'track': 'voice', 'sub': 'player', 'start': 1, 'end': 3, 'label': '第一句'}
BASE_B = {**BASE_A, 'src': 'sp1', 'start': 3, 'end': 4, 'label': '下一句'}
SCENES = [{'src': f'sc{i}', 'track': 'scenes', 'sub': 'gameplay', 'start': a, 'end': b}
          for i, (a, b) in enumerate([(0, 2), (2, 6)])]


def preview(style):
    a = deepcopy(BASE_A)
    if style is not None:
        a['subtitle_override'] = style
    return {'schema_version': 1, 'tracks': [
        {'id': 'pvA', 'name': '预览 A', 'clips': [*deepcopy(SCENES), a, deepcopy(BASE_B)]},
        {'id': 'pvB', 'name': '预览 B', 'clips': [*deepcopy(SCENES), deepcopy(BASE_A)]}]}


def exported(doc, track_id, **options):
    draft, report = build_content(template(), doc, track_id, **options)
    materials = {item['id']: item for item in draft['materials']['texts']}
    segments = {item['id']: item for track in draft['tracks'] if track['type'] == 'text' for item in track['segments']}
    result = {}
    for group in report['dialogues']:
        clips = [segments[sid] for sid in group['subtitle_segment_ids']]
        material = materials[clips[0]['material_id']]
        rich = json.loads(material['content'])
        result[group['src']] = (clips, material, rich['styles'][0])
    return result


class LineSubtitleStyleTests(unittest.TestCase):
    def test_reload_and_export_isolate_the_dialogue_and_every_mapped_chunk(self):
        doc = validate_preview_tracks(json.loads(json.dumps(preview(STYLE))))
        before = deepcopy(doc)
        out = exported(doc, 'pvA')
        clips, material, rich = out['sp0']
        self.assertEqual(len(clips), 2)
        self.assertEqual([s['target_timerange'] for s in clips], [
            {'start': 1_000_000, 'duration': 1_000_000}, {'start': 2_000_000, 'duration': 1_000_000}])
        self.assertTrue(all(s['material_id'] == material['id'] for s in clips))
        self.assertTrue(all(s['clip']['transform'] == {'x': -.5, 'y': .6} for s in clips))
        self.assertEqual(rich['fill']['content']['solid']['color'], [1, 128 / 255, 0])
        self.assertEqual(rich['font']['path'], STYLE['font_path'])
        self.assertEqual(rich['size'], 18)
        self.assertEqual(material['text_size'], 108)
        self.assertEqual(material['text_color'], '#ff8000')
        self.assertNotIn('effectStyle', rich)
        for neighbor in [out['sp1'], exported(doc, 'pvB')['sp0']]:
            b_clips, b_material, b_rich = neighbor
            self.assertTrue(all(s['clip']['transform'] == {'x': 0, 'y': -.8} for s in b_clips))
            self.assertEqual(b_rich['font']['path'], 'template.ttf')
            self.assertEqual(b_material['text_size'], 60)
            self.assertIn('effectStyle', b_rich)
        self.assertEqual(doc, before)

    def test_sparse_override_then_reset_preserves_inherited_style_and_other_axis(self):
        settings = {'subtitle_style': {'mode': 'custom', 'size': 20, 'color': '#204080', 'font_path': 'global.ttf'},
                    'layout_positions': {'text_center': {'transform': {'x': .31, 'y': -.42},
                                                         'scale': {'x': .8, 'y': .7}}}}
        clips, _, rich = exported(preview({'x': 80, 'size': 14}), 'pvA', **settings)['sp0']
        self.assertAlmostEqual(clips[0]['clip']['transform']['x'], .6)
        self.assertEqual(clips[0]['clip']['transform']['y'], -.42)
        self.assertEqual(clips[0]['clip']['scale'], {'x': .8, 'y': .7})
        self.assertEqual(rich['size'], 14)
        self.assertEqual(rich['font']['path'], 'global.ttf')
        self.assertEqual(rich['fill']['content']['solid']['color'], [32/255, 64/255, 128/255])
        self.assertEqual(exported(preview(None), 'pvA', **settings)['sp0'][2]['size'], 20)

    def test_invalid_settings_rejected_on_preview_save(self):
        for style in [{'size': True}, {'size': float('inf')}, {'x': 101}, {'y': -1}, {'color': 'red'},
                      {'stroke_width': -1}, {'stroke_width': 101}, {'stroke_width': True}, {'stroke_color': 'white'},
                      {'font_path': r'\\server\f.ttf'}, {'font_path': 'relative.ttf'}, {'unknown': 1}, []]:
            with self.subTest(style=style), self.assertRaises(ValueError):
                validate_preview_tracks(preview(style))
        doc = preview(None)
        doc['tracks'][0]['clips'][0]['subtitle_override'] = STYLE
        with self.assertRaises(ValueError):
            validate_preview_tracks(doc)

    def test_stroke_persists_and_exports_only_for_the_selected_dialogue(self):
        style = {'stroke_color': '#26345D', 'stroke_width': 65}
        doc = validate_preview_tracks(json.loads(json.dumps(preview(style))))
        first = next(c for c in doc['tracks'][0]['clips'] if c['src'] == 'sp0')
        self.assertEqual(first['subtitle_override'], style)
        out = exported(doc, 'pvA')
        _, material, text = out['sp0']
        self.assertEqual(material['border_color'], '#26345d')
        self.assertAlmostEqual(material['border_width'], .13)
        self.assertTrue(material['check_flag'] & 8)
        self.assertEqual(text['strokes'][0]['content']['solid']['color'], [38/255, 52/255, 93/255])
        self.assertNotIn('strokes', out['sp1'][2])
        _, disabled_material, disabled_text = exported(preview({'stroke_width': 0}), 'pvA')['sp0']
        self.assertEqual(disabled_text['strokes'], [])
        self.assertEqual(disabled_material['check_flag'] & 8, 0)
