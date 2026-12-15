from io import BytesIO
from contextlib import ExitStack
import json
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from unittest.mock import patch

from PIL import Image, ImageFont

from pipeline.jianying_cover import (prepare_cover, apply_cover_metadata, parse_cover_time,
                                    extract_cover_frame, prepare_default_cover)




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




if __name__ == '__main__':
    unittest.main()
