"""Check native draft subtitle geometry and material serialization."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from PIL import Image
from pipeline.build_jianying import apply_subtitle_style, configure_subtitle_material, SUBTITLE_LINE_WIDTH




class SubtitleMaterialTests(unittest.TestCase):
    def test_effect_keeps_selected_font_size_and_color(self):
        rich = {'text': '测试', 'styles': [{'range': [0, 2]}]}
        style = {'mode': 'custom', 'font_path': 'chosen.ttf', 'size': 24,
                 'effect_style_id': 'effect', 'effect_style_path': 'effect/path', 'color': [1, 0, 0]}
        slot = apply_subtitle_style(rich, style)['styles'][0]
        self.assertEqual(slot['font']['path'], 'chosen.ttf')
        self.assertEqual(slot['size'], 24)
        self.assertEqual(slot['effectStyle']['id'], 'effect')
        self.assertEqual(slot['fill']['content']['solid']['color'], [1, 0, 0])

    def test_box_dimensions_alignment_and_effect_color_export(self):
        material = {}
        configure_subtitle_material(material, {'mode': 'custom', 'size': 15, 'color': [1, 0, 0]},
            {'scale': {'x': .5, 'y': .5}, 'text_box': {'width': .4, 'height': .1},
             'text_align': 'right'}, {'width': 1920, 'height': 1080})
        self.assertEqual(material['alignment'], 2)
        self.assertEqual(material['line_max_width'], .8)
        self.assertEqual(material['fixed_width'], 1536)
        self.assertEqual(material['fixed_height'], 216)
        self.assertFalse(material['use_effect_default_color'])
        self.assertEqual(material['text_color'], '#ff0000')

    def test_wrap_and_font_metadata_match_selected_style(self):
        material = {'font_size': 40, 'text_size': 240, 'font_path': 'old'}
        configure_subtitle_material(material, {'mode': 'custom', 'size': 15, 'font_path': 'new'})
        self.assertEqual(material['line_max_width'], SUBTITLE_LINE_WIDTH)
        self.assertTrue(material['force_apply_line_max_width'])
        self.assertEqual((material['font_size'], material['text_size'], material['font_path']),
                         (15, 90, 'new'))


if __name__ == '__main__':
    unittest.main()
