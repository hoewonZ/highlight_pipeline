"""Exercise real Tk canvas interactions and saved per-player geometry."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import tkinter as tk
import unittest
from unittest.mock import patch

from PIL import Image
from pipeline.jianying_gui import DraftGenerator
from pipeline.build_jianying import apply_subtitle_style, configure_subtitle_material, SUBTITLE_LINE_WIDTH


class LayoutCanvasTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name)
        (self.workspace / 'jianying_config.json').write_text(
            json.dumps({'classic_layout': False}), encoding='utf-8')
        Image.new('RGBA', (160, 80), 'red').save(self.workspace / 'Playing.png')
        preview = {'tracks': [{'id': 'test', 'clips': [
            {'track': 'voice', 'player_id': i, 'player_name': f'玩家{i}',
             'label': '你好，测试字幕', 'start': i, 'end': i+.5}
            for i in (1, 2)]}]}
        (self.workspace / 'preview_tracks.json').write_text(json.dumps(preview), encoding='utf-8')
        self.root = tk.Tk()
        self.errors = []
        self.error_patch = patch('pipeline.jianying_gui.messagebox.showerror',
                                 side_effect=lambda *args: self.errors.append(args))
        self.error_patch.start()
        self.app = DraftGenerator(self.root, workspace=self.workspace)
        self.root.update()
        self.app.person_dirs['player:1'].set(str(self.workspace))
        self.root.update()

    def tearDown(self):
        self.app.close()
        self.error_patch.stop()
        self.temp.cleanup()
        self.assertEqual(self.errors, [])

    def press(self, x, y):
        self.app.layout_canvas.event_generate('<Motion>', x=round(x), y=round(y))
        self.root.update()
        self.app.layout_canvas.event_generate('<Button-1>', x=round(x), y=round(y))
        self.root.update()

    def test_preview_checked_players_and_default_subtitle(self):
        app = self.app
        for flag in app.person_selected.values():
            flag.set(True)
        app.preview_person.set('所有勾选玩家')
        app._choose_person()
        self.assertEqual(len(app._layout_bounds), 4)
        for person, cfg in app.person_layout_vars.items():
            self.assertEqual(app._layout_person(cfg['gif_layout'].get()), person)
        key = app.person_layout_vars['player:2']['gif_layout'].get()
        app.active_layout.set(key)
        app._load_layout_fields()
        app._set_selected_scale(25)
        self.assertEqual(app.layout_positions[key]['scale']['x'], .25)
        app.person_selected['player:1'].set(False)
        app._players_changed()
        self.assertEqual(len(app._layout_bounds), 2)
        app.person_selected['player:2'].set(False)
        app._players_changed()
        self.assertEqual(set(app._layout_bounds), {'text_center'})
        self.assertEqual(app.active_layout.get(), 'text_center')

    def test_png_aspect_ratio_and_corner_resize(self):
        app = self.app
        key = app.active_layout.get()
        x1, y1, x2, y2 = app._layout_bounds[key]
        self.assertAlmostEqual((x2-x1)/(y2-y1), 2, delta=.03)
        before = app.layout_positions[key]['scale']['x']
        self.press(x2, y2)
        self.assertTrue(app._drag_start[6])
        app._canvas_drag(SimpleNamespace(x=x2+20, y=y2+10))
        app._canvas_release(None)
        after = app.layout_positions[key]['scale']
        self.assertGreater(after['x'], before)
        self.assertEqual(after['x'], after['y'])
        saved = json.loads(app.workspace_config.read_text(encoding='utf-8'))
        self.assertEqual(saved['layout_positions'][key], app.layout_positions[key])

    def test_text_edges_resize_box_without_scaling_font_and_save_alignment(self):
        app = self.app
        key = app._visible_layouts()[1]
        app.active_layout.set(key)
        app._load_layout_fields()
        scale = dict(app.layout_positions[key]['scale'])
        style = dict(app.person_styles.get('player:1', app.subtitle_style))
        x1, y1, x2, y2 = app._layout_bounds[key]
        self.press(x2, (y1+y2)/2)
        self.assertEqual(app._drag_start[-1], 'e')
        app._canvas_drag(SimpleNamespace(x=x2+20, y=(y1+y2)/2))
        app._canvas_release(None)
        self.assertEqual(app.layout_positions[key]['scale'], scale)
        self.assertEqual(app.person_styles.get('player:1', app.subtitle_style), style)
        self.assertAlmostEqual(app._layout_bounds[key][0], x1, delta=1)
        self.assertGreater(app._layout_bounds[key][2], x2)
        app.text_align.set('右对齐')
        app._set_text_alignment()
        self.assertEqual(app.layout_positions[key]['text_align'], 'right')
        self.assertNotIn('text_align', app.layout_positions['text_center'])
        saved = json.loads(app.workspace_config.read_text(encoding='utf-8'))
        self.assertEqual(saved['layout_positions'][key], app.layout_positions[key])
        app.close()
        self.root = tk.Tk()
        self.app = DraftGenerator(self.root, workspace=self.workspace)
        self.root.update()
        self.app.active_layout.set(key)
        self.app._load_layout_fields()
        self.assertEqual(self.app.text_align.get(), '右对齐')
        self.assertEqual(self.app.layout_positions[key], saved['layout_positions'][key])

    def test_text_selection_drag_scale_and_player_isolation_reload(self):
        app = self.app
        text_key = app._visible_layouts()[1]
        x1, y1, x2, y2 = app._layout_bounds[text_key]
        self.press((x1+x2)/2, (y1+y2)/2)
        self.assertEqual(app.active_layout.get(), text_key)
        before = app.layout_positions[text_key]['transform'].copy()
        sx, sy = (x1+x2)/2, (y1+y2)/2
        app._canvas_drag(SimpleNamespace(x=sx+25, y=sy-15))
        app._canvas_release(None)
        self.assertGreater(app.layout_positions[text_key]['transform']['x'], before['x'])
        app._set_selected_scale(90)
        app._save_layout()
        self.assertEqual(app.layout_positions[text_key]['scale']['x'], .9)
        saved = json.loads(json.dumps(app.layout_positions[text_key]))
        app._edit_person('玩家2（2）')
        self.assertNotIn(text_key, app._layout_bounds)
        self.assertEqual(len(app._layout_bounds), 2)
        app._set_selected_scale(30)
        app._save_layout()
        self.assertEqual(app.layout_positions[text_key], saved)
        app.close()
        self.root = tk.Tk()
        self.app = DraftGenerator(self.root, workspace=self.workspace)
        self.root.update()
        self.assertEqual(self.app.layout_positions[text_key], saved)
        self.assertEqual(self.app.person_layout_vars['player:1']['text_slot'].get(),
                         text_key.removeprefix('text_'))

    def test_long_subtitle_wraps_and_stays_inside_canvas_when_dragged_or_scaled(self):
        app = self.app
        key = app._visible_layouts()[1]
        app.preview_data['tracks'][0]['clips'][0]['label'] = '这是一段很长的字幕' * 8
        app.active_layout.set(key)
        app._load_layout_fields()
        x1, y1, x2, y2 = app._layout_bounds[key]
        self.assertGreater(y2-y1, 20)
        app._drag_start = ((x1+x2)/2, (y1+y2)/2, (x1+x2)/2, (y1+y2)/2,
                           app.layout_positions[key]['scale']['x'], (x1,y1,x2,y2), False, '')
        app.drag_item = key
        app._canvas_drag(SimpleNamespace(x=-1000, y=1000))
        app._set_selected_scale(500)
        x1, y1, x2, y2 = app._layout_bounds[key]
        left, top, width, height = app._canvas_rect()
        self.assertGreaterEqual(x1, left-0.01)
        self.assertGreaterEqual(y1, top-0.01)
        self.assertLessEqual(x2, left+width+0.01)
        self.assertLessEqual(y2, top+height+0.01)

    def test_companion_requires_a_folder_choice_and_clears_legacy_default(self):
        app = self.app
        legacy_default = self.workspace / 'Downloads' / 'Companion' / 'Boy'
        legacy_default.mkdir(parents=True)
        app.close()
        (self.workspace / 'jianying_config.json').write_text(json.dumps({
            'people': {'player:1': {'companion_expression_directory': str(legacy_default)}},
        }), encoding='utf-8')
        self.root = tk.Tk()
        with patch.object(Path, 'home', return_value=self.workspace):
            self.app = app = DraftGenerator(self.root, workspace=self.workspace)
            self.root.update()
            checkbox, = app.people_frame.grid_slaves(row=1, column=1)
            entry, = app.people_frame.grid_slaves(row=1, column=3)
            checkbox.invoke()
            self.assertEqual(entry.get(), '')
            self.assertEqual(app.companion_dirs['player:2'].get(), '')
            self.assertIn('选择 PNG 文件夹', app.status.get())

            picker, = app.people_frame.grid_slaves(row=1, column=4)
            with patch('pipeline.jianying_gui.filedialog.askdirectory', return_value=str(legacy_default)):
                picker.invoke()
            self.root.update()
            app.close()
            self.root = tk.Tk()
            self.app = app = DraftGenerator(self.root, workspace=self.workspace)
            self.root.update()
            self.assertTrue(app._is_companion('player:1'))
            self.assertEqual(app.companion_dirs['player:1'].get(), str(legacy_default))

    def test_companion_toggle_switches_preview_directory_and_survives_reload(self):
        app = self.app
        player = 'player:1'
        companion_folder = self.workspace / 'companion'
        companion_folder.mkdir()
        Image.new('RGBA', (10, 10), 'blue').save(companion_folder / 'Chat.png')
        app.companion_dirs[player].set(str(companion_folder))
        row = app.people.index(player) + 1
        app.classic_layout_check.invoke()
        app.avatar_position_checks[player].invoke()
        key = app.person_layout_vars[player]['gif_layout'].get()
        self.assertTrue(app.scale_slider.instate(['!disabled']))
        x, y = app._canvas_xy(key)
        self.press(x, y)
        self.assertEqual(app.drag_item, key)
        app._canvas_drag(SimpleNamespace(x=x+18, y=y-20))
        app._canvas_release(None)
        custom_position = app.layout_positions[key]['transform'].copy()
        self.assertEqual(app._effective_layout_positions()[key]['transform'], custom_position)
        checkbox, = app.people_frame.grid_slaves(row=row, column=1)
        entry, = app.people_frame.grid_slaves(row=row, column=3)
        checkbox.invoke()
        self.assertEqual(Path(entry.get()), companion_folder)
        self.assertEqual(app._expression_frames(player)[0][0].getpixel((0, 0)), (0, 0, 255, 255))
        self.assertFalse(app._is_companion('player:2'))
        self.assertEqual(app._effective_layout_positions()[key]['transform'], custom_position)
        other = app.person_layout_vars['player:2']['gif_layout'].get()
        self.assertIn('edge_anchor', app._effective_layout_positions()[other])

        app.close()
        self.root = tk.Tk()
        self.app = app = DraftGenerator(self.root, workspace=self.workspace)
        self.root.update()
        self.assertTrue(app._is_companion(player))
        self.assertEqual(app._effective_layout_positions()[key]['transform'], custom_position)
        checkbox, = app.people_frame.grid_slaves(row=row, column=1)
        entry, = app.people_frame.grid_slaves(row=row, column=3)
        checkbox.invoke()
        self.assertEqual(Path(entry.get()), self.workspace)
        self.assertEqual(app._expression_frames(player)[0][0].getpixel((0, 0)), (255, 0, 0, 255))
        self.assertEqual(app._effective_layout_positions()[key]['transform'], custom_position)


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
