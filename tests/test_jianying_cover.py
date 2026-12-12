from io import BytesIO
from contextlib import ExitStack
import json
import shutil
import subprocess
from pathlib import Path
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from PIL import Image, ImageFont

from pipeline.jianying_cover import (prepare_cover, apply_cover_metadata, parse_cover_time,
                                    extract_cover_frame, prepare_default_cover)
from pipeline.jianying_gui import DraftGenerator


def wait_for_draft_save(app):
    stop = time.monotonic() + 10
    while app.saving and time.monotonic() < stop:
        app.root.update()
        time.sleep(.015)
    if app.saving:
        raise AssertionError('draft save did not complete')


def fixture_cover_font():
    from pipeline.build_jianying import DEFAULT_FONT_PATH

    for candidate in (Path(DEFAULT_FONT_PATH), Path('C:/Windows/Fonts/msyh.ttc')):
        if candidate.is_file():
            return str(candidate.resolve())
    # Bind tests to a font available to Pillow on this test host, rather than
    # requiring one person's local Jianying install or Windows font path.
    return ImageFont.truetype('DejaVuSans.ttf', 16).path


class CoverImageTests(unittest.TestCase):
    def test_cover_time_formats_and_invalid_values(self):
        for value, expected in [('83.5', 83.5), ('01:23.5', 83.5), ('1:02:03.25', 3723.25), ('0', 0)]:
            self.assertEqual(parse_cover_time(value), expected)
        for value in ('', '-1', 'nan', 'inf', '1:60', '1:2:60', '1.5:00', '::', '1:2:3:4'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_cover_time(value)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg unavailable')
    def test_real_seek_selects_correct_frame_and_rejects_past_end(self):
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / '测试 video.mkv'
            subprocess.run([
                shutil.which('ffmpeg'), '-v', 'error', '-y',
                '-f', 'lavfi', '-i', 'color=red:s=160x90:r=10:d=1',
                '-f', 'lavfi', '-i', 'color=blue:s=160x90:r=10:d=1',
                '-filter_complex', '[0:v][1:v]concat=n=2:v=1:a=0[out]',
                '-map', '[out]', '-c:v', 'ffv1', str(video)],
                check=True, capture_output=True, timeout=30,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            for timestamp, channel in [('0.5', 0), ('00:01.5', 2)]:
                with Image.open(BytesIO(extract_cover_frame(video, timestamp))) as frame:
                    self.assertGreater(frame.convert('RGB').getpixel((40, 40))[channel], 240)
                with Image.open(BytesIO(extract_cover_frame(video, timestamp, preview=True))) as frame:
                    self.assertEqual(frame.format, 'JPEG')
                    self.assertEqual(frame.size, (160, 90))
                    self.assertGreater(frame.convert('RGB').getpixel((40, 40))[channel], 240)
            with self.assertRaisesRegex(ValueError, '没有可用画面'):
                extract_cover_frame(video, 5)
            content = {'canvas_config': {'width': 160, 'height': 90},
                       'materials': {'videos': [{'id': 'main', 'path': str(video)}]},
                       'tracks': [{'type': 'video', 'name': 'main_video', 'segments': [
                           {'material_id': 'main', 'target_timerange': {'start': 0, 'duration': 500000},
                            'source_timerange': {'start': 1500000, 'duration': 500000}}]}]}
            with Image.open(BytesIO(prepare_default_cover(content, directory))) as cover:
                self.assertGreater(cover.getpixel((40, 40))[2], 240)
                self.assertLess(cover.getpixel((40, 40))[0], 10)

    def test_default_keeps_existing_native_cover_instead_of_recapturing_video(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'selected.png'
            Image.new('RGB', (320, 180), 'red').save(path)
            original = {'duration': 1000000, 'canvas_config': {'width': 320, 'height': 180}}
            apply_cover_metadata(original, {}, directory, prepare_cover(path, original['canvas_config']))
            pending = {'canvas_config': original['canvas_config'], 'cover': None, 'tracks': []}
            with patch('pipeline.jianying_cover.extract_cover_frame', side_effect=AssertionError('must reuse cover')):
                data = prepare_default_cover(pending, directory, original)
            with Image.open(BytesIO(data)) as cover:
                self.assertGreater(cover.getpixel((40, 40))[0], 240)
            self.assertIsNone(pending['cover'])

    def test_empty_timeline_does_not_create_a_fake_cover(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(prepare_default_cover({'tracks': []}, directory))

    def test_transparent_portrait_is_letterboxed_without_cropping(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'portrait.png'
            image = Image.new('RGBA', (100, 200), (255, 0, 0, 255))
            image.putpixel((50, 100), (255, 255, 255, 0))
            image.save(path)
            data = prepare_cover(path, {'width': 400, 'height': 200})
            with Image.open(BytesIO(data)) as cover:
                self.assertEqual(cover.size, (400, 200))
                self.assertLess(max(cover.getpixel((10, 100))), 10)
                self.assertGreater(cover.getpixel((200, 50))[0], 240)
            self.assertEqual(path.read_bytes()[:8], b'\x89PNG\r\n\x1a\n')

    def test_invalid_image_does_not_change_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'broken.jpg'
            path.write_text('broken', encoding='utf-8')
            with self.assertRaises(OSError):
                prepare_cover(path, {})

    def test_metadata_references_the_draft_copy(self):
        content = {'cover': {'old': True}, 'retouch_cover': {'old': True}, 'tracks': [1], 'duration': 1000000}
        meta = {'draft_name': 'test'}
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'input.png'
            Image.new('RGB', (320, 180), 'blue').save(image)
            data = prepare_cover(image, {'width': 320, 'height': 180})
            asset = apply_cover_metadata(content, meta, directory, data)
            self.assertEqual(asset.read_bytes(), data)
            self.assertEqual(asset.parent, Path(directory) / 'Resources' / 'cover')
            self.assertEqual(content['static_cover_image_path'], '')
            composition = content['materials']['drafts'][0]
            self.assertEqual(content['cover']['cover_draft_id'], composition['id'])
            self.assertEqual(content['cover']['type'], 'image')
            self.assertEqual(Path(composition['draft']['materials']['videos'][0]['path']), asset)
            self.assertEqual(composition['draft']['tracks'][0]['segments'][0]['target_timerange']['start'], 2000000)
        self.assertIsNone(content['retouch_cover'])
        self.assertEqual(content['tracks'], [1])
        self.assertEqual(meta, {'draft_name': 'test', 'draft_cover': 'draft_cover.jpg'})

    def test_native_cover_ids_are_unique_and_other_compositions_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'input.png'
            Image.new('RGB', (320, 180), 'red').save(path)
            data = prepare_cover(path, {'width': 320, 'height': 180})
            content = {'duration': 2000000, 'materials': {'drafts': [{'id': 'unrelated'}]}}
            first = apply_cover_metadata(content, {}, directory, data)
            first_id = content['cover']['cover_draft_id']
            second = apply_cover_metadata(content, {}, directory, data)
            self.assertNotEqual(first, second)
            self.assertNotEqual(first_id, content['cover']['cover_draft_id'])
            self.assertEqual(len(content['materials']['drafts']), 2)
            self.assertEqual(content['materials']['drafts'][0]['id'], 'unrelated')
            self.assertEqual(second.read_bytes(), data)


class CoverEditorTests(unittest.TestCase):
    def test_save_without_selected_cover_initializes_native_cover_and_thumbnail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = tk.Tk()
            root.withdraw()
            app = DraftGenerator(root, workspace=directory)
            try:
                app.draft.set(directory)
                app.install.set(directory)
                app.name.set('default-cover')
                folder = app.project_path()
                folder.mkdir()
                image = Path(directory) / 'first-frame.png'
                Image.new('RGB', (320, 180), 'blue').save(image)
                old = {'id': 'original', 'duration': 1000000, 'cover': None,
                       'canvas_config': {'width': 320, 'height': 180},
                       'materials': {'videos': [{'id': 'main', 'path': str(image)}]},
                       'tracks': [{'type': 'video', 'name': 'main_video', 'segments': [
                           {'material_id': 'main', 'target_timerange': {'start': 0, 'duration': 1000000},
                            'source_timerange': {'start': 0, 'duration': 1000000}}]}]}
                (folder / 'draft_content.json').write_text(json.dumps(old), encoding='utf-8')
                (folder / 'draft_meta_info.json').write_text('{}', encoding='utf-8')
                app.pending, app.pending_report = old.copy(), {}
                self.assertFalse(app.cover_image.get())
                with ExitStack() as stack:
                    stack.enter_context(patch('pipeline.jianying_gui.ensure_jianying_closed'))
                    stack.enter_context(patch('pipeline.draft_export.ensure_jianying_closed'))
                    stack.enter_context(patch('pipeline.jianying_gui.messagebox.askyesno', return_value=True))
                    codec = stack.enter_context(patch('pyJianYingDraft.JianyingDraftCryptoCodec'))
                    codec.return_value.encode.side_effect = lambda text: text.encode('utf-8')
                    registration = stack.enter_context(patch('pyJianYingDraft.draft_registration.DraftFolderRegistration'))
                    registration.return_value.current_timestamp_us.return_value = 1
                    registration.return_value.build_root_meta_entry.return_value = {}
                    registration.return_value.read_root_meta_payload.return_value = {'all_draft_store': []}
                    stack.enter_context(patch('pipeline.draft_export.builder.sync_media_metadata'))
                    stack.enter_context(patch('pipeline.jianying_gui.messagebox.showinfo'))
                    error = stack.enter_context(patch('pipeline.jianying_gui.messagebox.showerror'))
                    app.save()
                    wait_for_draft_save(app)
                    error.assert_not_called()
                saved = json.loads((folder / 'draft_content.json').read_text(encoding='utf-8'))
                self.assertEqual(saved['tracks'], old['tracks'])
                self.assertEqual(saved['cover']['type'], 'image')
                composition = next(d for d in saved['materials']['drafts']
                                   if d['id'] == saved['cover']['cover_draft_id'])
                asset = Path(composition['draft']['materials']['videos'][0]['path'])
                self.assertEqual(asset.read_bytes(), (folder / 'draft_cover.jpg').read_bytes())
                self.assertEqual(json.loads((folder / 'draft_meta_info.json').read_text())['draft_cover'], 'draft_cover.jpg')
            finally:
                with patch('pipeline.cover_editor.messagebox.askyesnocancel', return_value=False):
                    app.close()

    def test_failed_save_removes_uncommitted_native_cover_asset(self):
        with tempfile.TemporaryDirectory() as directory:
            root = tk.Tk()
            root.withdraw()
            app = DraftGenerator(root, workspace=directory)
            try:
                app.draft.set(directory)
                app.install.set(directory)
                app.name.set('test')
                folder = app.project_path()
                folder.mkdir()
                old = {'id': 'original', 'duration': 1000000, 'tracks': [],
                       'canvas_config': {'width': 320, 'height': 180}}
                (folder / 'draft_content.json').write_text(json.dumps(old), encoding='utf-8')
                (folder / 'draft_meta_info.json').write_text('{}', encoding='utf-8')
                image = Path(directory) / 'input.png'
                Image.new('RGB', (320, 180), 'blue').save(image)
                app.cover_image.set(str(image))
                app.cover_mode.set('image')
                app.pending, app.pending_report = old.copy(), {}
                with ExitStack() as stack:
                    stack.enter_context(patch('pipeline.jianying_gui.ensure_jianying_closed'))
                    stack.enter_context(patch('pipeline.draft_export.ensure_jianying_closed'))
                    stack.enter_context(patch('pipeline.jianying_gui.messagebox.askyesno', return_value=True))
                    codec = stack.enter_context(patch('pyJianYingDraft.JianyingDraftCryptoCodec'))
                    codec.return_value.encode.side_effect = RuntimeError('encoding failed')
                    error = stack.enter_context(patch('pipeline.jianying_gui.messagebox.showerror'))
                    app.save()
                    wait_for_draft_save(app)
                    error.assert_called_once()
                self.assertEqual(list((folder / 'Resources' / 'cover').glob('*.jpg')), [])
                self.assertEqual(json.loads((folder / 'draft_content.json').read_text())['id'], 'original')
            finally:
                with patch('pipeline.cover_editor.messagebox.askyesnocancel', return_value=False):
                    app.close()

    def test_save_writes_cover_and_metadata_and_backs_up_old_image(self, configure_cover=None):
        with tempfile.TemporaryDirectory() as directory:
            root = tk.Tk()
            root.withdraw()
            app = DraftGenerator(root, workspace=directory)
            try:
                app.draft.set(directory)
                app.install.set(directory)
                app.name.set('test')
                folder = app.project_path()
                folder.mkdir()
                old = {'id': 'original', 'duration': 1000000, 'tracks': [],
                       'canvas_config': {'width': 320, 'height': 180},
                       'cover': {'native': True}}
                (folder / 'draft_content.json').write_text(json.dumps(old), encoding='utf-8')
                (folder / 'draft_meta_info.json').write_text('{}', encoding='utf-8')
                (folder / 'draft_cover.jpg').write_bytes(b'old cover')
                image = Path(directory) / 'input.png'
                Image.new('RGB', (200, 100), 'blue').save(image)
                app.cover_image.set(str(image))
                app.cover_mode.set('image')
                expected_cover = configure_cover(app, image, old['canvas_config']) if configure_cover else None
                app.pending, app.pending_report = old.copy(), {}
                with ExitStack() as stack:
                    stack.enter_context(patch('pipeline.jianying_gui.ensure_jianying_closed'))
                    stack.enter_context(patch('pipeline.draft_export.ensure_jianying_closed'))
                    stack.enter_context(patch('pipeline.jianying_gui.messagebox.askyesno', return_value=True))
                    codec = stack.enter_context(patch('pyJianYingDraft.JianyingDraftCryptoCodec'))
                    codec.return_value.encode.side_effect = lambda text: text.encode('utf-8')
                    registration = stack.enter_context(patch('pyJianYingDraft.draft_registration.DraftFolderRegistration'))
                    registration.return_value.current_timestamp_us.return_value = 1
                    registration.return_value.build_root_meta_entry.return_value = {}
                    registration.return_value.read_root_meta_payload.return_value = {'all_draft_store': []}
                    stack.enter_context(patch('pipeline.draft_export.builder.sync_media_metadata'))
                    stack.enter_context(patch('pipeline.jianying_gui.messagebox.showinfo'))
                    error = stack.enter_context(patch('pipeline.jianying_gui.messagebox.showerror'))
                    app.save()
                    wait_for_draft_save(app)
                    error.assert_not_called()
                saved = json.loads((folder / 'draft_content.json').read_text(encoding='utf-8'))
                self.assertEqual(saved['id'], 'original')
                self.assertEqual(saved['tracks'], [])
                self.assertEqual(saved['static_cover_image_path'], '')
                cover = saved['cover']
                composition = next(d for d in saved['materials']['drafts'] if d['id'] == cover['cover_draft_id'])
                cover_asset = Path(composition['draft']['materials']['videos'][0]['path'])
                self.assertTrue(cover_asset.is_file())
                self.assertEqual(cover_asset.read_bytes(), (folder / 'draft_cover.jpg').read_bytes())
                if expected_cover is not None:
                    self.assertEqual(cover_asset.read_bytes(), expected_cover)
                self.assertEqual(json.loads((folder / 'draft_meta_info.json').read_text())['draft_cover'], 'draft_cover.jpg')
                with Image.open(folder / 'draft_cover.jpg') as cover:
                    self.assertEqual(cover.size, (320, 180))
                self.assertEqual(next(Path(directory).glob('.draft-backup-*/test/draft_cover.jpg')).read_bytes(), b'old cover')
            finally:
                with patch('pipeline.cover_editor.messagebox.askyesnocancel', return_value=False):
                    app.close()

    def test_custom_frame_uses_editable_png_and_text_in_saved_draft(self):
        from pipeline.cover_assets import cover_jpeg

        def configure(app, image, canvas):
            app.video.set(str(image))
            app.cover_default_font = fixture_cover_font()
            app._finish_cover_capture(image.resolve(), 83.5, image.read_bytes(), None, app._cover_request_id)
            captured = Path(app.cover_image.get())
            app._edit_custom_cover()
            editor = app._cover_editors[('custom',)]
            editor.withdraw()
            editor.title_text.insert('1.0', '自定义帧\n第二行')
            overlay = app.workspace / 'overlay.png'
            Image.new('RGBA', (50, 50), (255, 0, 0, 160)).save(overlay)
            with patch('pipeline.cover_editor.filedialog.askopenfilename', return_value=str(overlay)):
                editor.add_png()
            editor.png_scale.set('0.5')
            editor.frame_time.set('10')
            with patch('pipeline.cover_editor.messagebox.showerror') as error:
                editor.save()
                error.assert_not_called()

            saved = json.loads(app.workspace_config.read_text(encoding='utf-8'))
            self.assertEqual(saved['cover_mode'], 'custom')
            self.assertEqual(saved['custom_cover']['title'], '自定义帧\n第二行')
            self.assertEqual(saved['custom_cover']['frame_time'], 83.5)
            self.assertEqual(saved['custom_cover']['png_layers'][0]['scale'], 0.5)
            self.assertEqual(app._cover_asset_base(), app.workspace)
            self.assertFalse((app.workspace / 'preview_tracks.json').exists())
            self.assertFalse((app.workspace / 'cover_assets.json').exists())
            self.assertEqual(captured.read_bytes(), image.read_bytes())
            editor.destroy()
            reopened = DraftGenerator(app.root, workspace=app.workspace)
            self.assertEqual(reopened._selected_cover(), saved['custom_cover'])
            self.assertIn('1 个 PNG 图层', reopened.cover_caption.get())
            return cover_jpeg(saved['custom_cover'], app.workspace, app.cover_default_font, canvas_config=canvas)

        self.test_save_writes_cover_and_metadata_and_backs_up_old_image(configure)

    def test_import_preview_persistence_and_keep_original(self):
        with tempfile.TemporaryDirectory() as directory:
            root = tk.Tk()
            root.withdraw()
            app = DraftGenerator(root, workspace=directory)
            try:
                image = Path(directory) / 'cover.png'
                Image.new('RGB', (200, 100), 'red').save(image)
                with patch('pipeline.jianying_gui.filedialog.askopenfilename', return_value=str(image)):
                    app._pick_cover()
                self.assertIsNotNone(app._cover_photo)
                self.assertEqual(app.local_settings['cover_image'], str(image.resolve()))
                app.video.set(str(image))
                app._finish_cover_capture(image.resolve(), 83.5, image.read_bytes(), None, app._cover_request_id)
                cached = Path(app.cover_image.get())
                self.assertEqual(cached.parent, Path(directory) / 'tmp' / 'covers')
                self.assertEqual(cached.read_bytes(), image.read_bytes())
                self.assertEqual(app.local_settings['cover_time'], '83.5')
                with patch('pipeline.jianying_gui.messagebox.showerror') as error:
                    app._finish_cover_capture(image.resolve(), 100, None, ValueError('past end'), app._cover_request_id)
                    error.assert_called_once()
                self.assertEqual(app.cover_image.get(), str(cached))
                app._keep_cover()
                app._finish_cover_capture(image.resolve(), 100, image.read_bytes(), None, app._cover_request_id - 1)
                self.assertEqual(app.local_settings['cover_image'], '')
                self.assertFalse((Path(directory) / 'draft_cover.jpg').exists())
            finally:
                with patch('pipeline.cover_editor.messagebox.askyesnocancel', return_value=False):
                    app.close()


if __name__ == '__main__':
    unittest.main()
