from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import tkinter as tk
import unittest
from unittest.mock import patch

from PIL import Image

from pipeline.cover_assets import (new_cover, render_cover, save_track_covers,
                                   load_track_covers, cover_jpeg, save_finished_cover)
from pipeline.cover_editor import CoverEditor
from pipeline.preview import validate_preview_tracks


class CoverAssetsTests(unittest.TestCase):
    def test_finished_jpeg_matches_layout_and_preserves_separate_assets(self):
        original = {name: (self.base / name).read_bytes() for name in ('frame.png', 'player.png')}
        output = save_finished_cover(self.cover, self.base)
        self.assertEqual(output, self.base / 'draft_cover.jpg')
        self.assertEqual(output.read_bytes(), cover_jpeg(self.cover, self.base,
                         canvas_config={'width': 200, 'height': 100}))
        with Image.open(output) as image:
            self.assertEqual(image.format, 'JPEG')
            self.assertEqual(image.size, (200, 100))
        for name, data in original.items():
            self.assertEqual((self.base / name).read_bytes(), data)

    def test_partial_or_self_referencing_cover_cannot_overwrite_finished_image(self):
        output = save_finished_cover(self.cover, self.base)
        previous = output.read_bytes()
        for background in ('', 'draft_cover.jpg'):
            candidate = deepcopy(self.cover)
            candidate['background']['path'] = background
            with self.assertRaises(ValueError):
                save_finished_cover(candidate, self.base)
            self.assertEqual(output.read_bytes(), previous)

    def test_gui_switches_bound_cover_and_ignores_shared_jpeg_for_unbound_track(self):
        from pipeline.jianying_gui import DraftGenerator
        root = tk.Tk()
        root.withdraw()
        app = DraftGenerator(root, workspace=self.base / 'empty')
        try:
            app.preview.set(str(self.path))
            app.preview_track_id = 'pvcompact'
            app.cover_mode.set('auto')
            save_finished_cover(self.cover, self.base)
            empty_cover = new_cover()
            save_track_covers(self.path, 'pvcompact', [empty_cover], empty_cover['id'])
            app._refresh_cover_preview()
            self.assertIn('当前剪辑的首帧', app.cover_caption.get())
            save_track_covers(self.path, 'pvcompact', [self.cover], self.cover['id'])
            app._refresh_cover_preview()
            self.assertEqual(app._selected_cover(), self.cover)
            self.assertIn('83.5 秒', app.cover_caption.get())
            with patch('pipeline.jianying_gui.filedialog.askopenfilename',
                       return_value=str(self.base / 'frame.png')):
                app._pick_cover()
            self.assertEqual(app.cover_mode.get(), 'image')
            self.assertEqual(app.cover_image.get(), str((self.base / 'frame.png').resolve()))
            self.assertIsNone(app._selected_cover())
            app._keep_cover()
            app._refresh_preview_track_choices(self.document['tracks'])
            with patch.object(app, 'parse_preview', side_effect=app._refresh_cover_preview):
                app.preview_track_var.set('2. 完整版')
                app._preview_track_changed()
                self.assertIsNone(app._selected_cover())
                self.assertIn('当前剪辑的首帧', app.cover_caption.get())
                app.preview_track_var.set('1. 精简版')
                app._preview_track_changed()
            self.assertEqual(app.cover_mode.get(), 'auto')
            self.assertEqual(app._selected_cover(), self.cover)
        finally:
            app.close()

    def test_bound_cover_is_used_by_actual_draft_save_in_auto_mode(self):
        from pipeline.jianying_gui import DraftGenerator
        from tests.test_jianying_cover import CoverEditorTests
        save_track_covers(self.path, 'pvcompact', [self.cover], self.cover['id'])
        Image.new('RGB', (200, 100), 'green').save(self.base / 'draft_cover.jpg')

        def select_track(app, _image, canvas):
            app.preview.set(str(self.path))
            app.preview_track_id = 'pvcompact'
            app.cover_mode.set('auto')
            return cover_jpeg(self.cover, self.base, app.cover_default_font, canvas)

        case = CoverEditorTests('test_save_writes_cover_and_metadata_and_backs_up_old_image')
        case.test_save_writes_cover_and_metadata_and_backs_up_old_image(select_track)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        Image.new('RGB', (200, 100), 'blue').save(self.base / 'frame.png')
        cutout = Image.new('RGBA', (100, 100))
        cutout.paste((255, 0, 0, 255), (25, 25, 75, 75))
        cutout.save(self.base / 'player.png')
        self.cover = new_cover('', 83.5, 'frame.png', 'player.png')
        self.cover['canvas_size'] = [200, 100]
        self.cover['background'].update(x=100, y=50)
        self.cover['png_layers'][0].update(x=100, y=50, width=100)
        self.path = self.base / 'preview_tracks.json'
        self.document = {'schema_version': 1, 'video': 'source.mkv', 'revision': 'old', 'tracks': [
            {'id': 'pvcompact', 'name': '精简版', 'clips': [
                {'track': 'scenes', 'src': 'sc1', 'sub': 'fight', 'start': 10, 'end': 20}]},
            {'id': 'pvlong', 'name': '完整版', 'clips': []}]}
        self.path.write_text(json.dumps(self.document), encoding='utf-8')

    def tearDown(self):
        self.temp.cleanup()

    def test_composite_uses_alpha_and_shared_export_without_changing_assets(self):
        original = {p: p.read_bytes() for p in self.base.glob('*.png')}
        image = render_cover(self.cover, self.base)
        self.assertEqual(image.getpixel((100, 50)), (255, 0, 0, 255))
        self.assertEqual(image.getpixel((55, 50)), (0, 0, 255, 255))
        self.cover['png_layers'][0]['x'] = 160
        self.assertEqual(render_cover(self.cover, self.base).getpixel((100, 50)), (0, 0, 255, 255))
        with Image.open(BytesIO(cover_jpeg(self.cover, self.base, canvas_config={'width': 200, 'height': 100}))) as jpeg:
            self.assertEqual(jpeg.size, (200, 100))
        for path, data in original.items():
            self.assertEqual(path.read_bytes(), data)

    def test_save_merges_other_track_and_clips_and_snapshot_survives_missing_manifest(self):
        binding = save_track_covers(self.path, 'pvcompact', [self.cover], self.cover['id'], expected={})
        saved = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(saved['tracks'][0]['clips'], self.document['tracks'][0]['clips'])
        self.assertEqual(saved['tracks'][1], self.document['tracks'][1])
        self.assertNotEqual(saved['revision'], 'old')
        self.assertEqual(validate_preview_tracks(saved), saved)
        manifest = json.loads((self.base / 'cover_assets.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['covers'][0]['preview_track_id'], 'pvcompact')
        (self.base / 'cover_assets.json').unlink()
        self.assertEqual(load_track_covers(self.path, 'pvcompact'), (binding, [self.cover]))

    def test_conflict_does_not_overwrite_newer_cover_or_leave_pending_files(self):
        save_track_covers(self.path, 'pvcompact', [self.cover], self.cover['id'], expected={})
        old = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, '其他窗口'):
            save_track_covers(self.path, 'pvcompact', [self.cover], self.cover['id'], expected={})
        self.assertEqual(self.path.read_bytes(), old)
        self.assertEqual(list(self.base.glob('*.pending')), [])

    def test_invalid_values_are_rejected_before_saving(self):
        self.cover['background']['scale'] = float('nan')
        with self.assertRaises(ValueError):
            save_track_covers(self.path, 'pvcompact', [self.cover], self.cover['id'])
        self.assertEqual(json.loads(self.path.read_text())['revision'], 'old')

    def test_layered_cover_is_written_into_the_actual_draft_save_flow(self):
        from pipeline.jianying_gui import DraftGenerator
        from tests.test_jianying_cover import CoverEditorTests
        cover = deepcopy(self.cover)
        cover['background']['path'] = str(self.base / 'frame.png')
        cover['png_layers'][0]['path'] = str(self.base / 'player.png')
        # Reuse the real save/backup/registration assertions with the new layered branch.
        with patch.object(DraftGenerator, '_selected_cover', return_value=cover):
            case = CoverEditorTests('test_save_writes_cover_and_metadata_and_backs_up_old_image')
            case.test_save_writes_cover_and_metadata_and_backs_up_old_image()

    def test_default_font_persists_when_global_draft_settings_are_saved(self):
        from pipeline.jianying_gui import DraftGenerator
        settings = self.base / 'settings.json'
        settings.write_text(json.dumps({'draft_root': 'old', 'other': 'keep'}), encoding='utf-8')
        root = tk.Tk()
        root.withdraw()
        with patch('pipeline.jianying_gui.SETTINGS', settings):
            app = DraftGenerator(root, workspace=self.base / 'empty')
            try:
                app._save_cover_default_font('C:/Windows/Fonts/msyh.ttc')
                app.draft.set(str(self.base))
                app.save_config()
                saved = json.loads(settings.read_text(encoding='utf-8'))
                self.assertEqual(saved['other'], 'keep')
                self.assertEqual(saved['cover_default_font'], 'C:/Windows/Fonts/msyh.ttc')
                self.assertEqual(saved['draft_root'], str(self.base))
            finally:
                app.close()

    def test_second_file_failure_restores_manifest_and_leaves_preview_unchanged(self):
        binding = save_track_covers(self.path, 'pvcompact', [self.cover], self.cover['id'])
        old_preview = self.path.read_bytes()
        old_manifest = (self.base / 'cover_assets.json').read_bytes()
        import os
        replace = os.replace

        def fail_preview(source, target):
            if Path(target) == self.path:
                raise OSError('disk error')
            replace(source, target)

        with patch('pipeline.cover_assets.os.replace', side_effect=fail_preview):
            with self.assertRaises(OSError):
                save_track_covers(self.path, 'pvcompact', [self.cover], self.cover['id'], expected=binding)
        self.assertEqual(self.path.read_bytes(), old_preview)
        self.assertEqual((self.base / 'cover_assets.json').read_bytes(), old_manifest)

    def test_real_editor_drag_scale_save_reload_and_default_font_callback(self):
        from pipeline.build_jianying import DEFAULT_FONT_PATH
        font = DEFAULT_FONT_PATH if Path(DEFAULT_FONT_PATH).is_file() else 'C:/Windows/Fonts/msyh.ttc'
        root = tk.Tk()
        root.withdraw()
        saved, defaults = [], []
        editor = CoverEditor(root, self.path, 'pvcompact', {'candidates': [self.cover],
                             'selected_id': self.cover['id']}, 'source.mkv', font,
                             saved.append, defaults.append)
        # This binding was supplied for editing, but has not yet been persisted.
        editor.expected = {}
        try:
            root.update()
            editor.title_text.insert('1.0', '初入江湖')
            editor.changed()
            root.update()
            # Use a point occupied by the PNG, away from the title.
            box = editor.bounds['png:0']
            x = (box[0] + box[2]) / 2 + editor.offset[0]
            y = (box[1] + box[3]) / 2 + editor.offset[1]
            editor.press(SimpleNamespace(x=x, y=y))
            # On this tiny design the large title can obscure the PNG, so select it explicitly.
            layer = editor.cover['png_layers'][0]
            editor.drag = (layer, x, y, layer['x'], layer['y'])
            editor.move(SimpleNamespace(x=x + 20, y=y + 10))
            self.assertGreater(layer['x'], 100)
            editor.layer.set('PNG 1')
            editor.png_scale.set('1.4')
            editor.bg_scale.set('1.2')
            editor.font_size.set('18')
            editor.changed()
            editor.set_default_font()
            self.assertEqual(defaults, [str(Path(font).resolve())])
            with patch('pipeline.cover_editor.messagebox.showerror') as error:
                editor.save()
                error.assert_not_called()
            self.assertEqual(len(saved), 1)
            _, covers = load_track_covers(self.path, 'pvcompact')
            self.assertEqual(covers[0]['title'], '初入江湖')
            self.assertEqual(covers[0]['png_layers'][0]['scale'], 1.4)
            self.assertEqual(covers[0]['background']['scale'], 1.2)
            self.assertEqual(covers[0]['title_style']['font_size'], 18)
            # Drag the rendered title and retain its design coordinates.
            box = editor.bounds['title']
            editor.press(SimpleNamespace(x=(box[0] + box[2]) / 2 + editor.offset[0],
                                         y=(box[1] + box[3]) / 2 + editor.offset[1]))
            self.assertEqual(editor.layer.get(), '标题')
            previous = editor.cover['title_style']['x']
            editor.move(SimpleNamespace(x=editor.drag[1] + 30, y=editor.drag[2]))
            self.assertGreater(editor.cover['title_style']['x'], previous)
        finally:
            editor.destroy()
            root.destroy()


if __name__ == '__main__':
    unittest.main()
