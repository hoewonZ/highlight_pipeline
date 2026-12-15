from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from pipeline.cover_assets import (new_cover, render_cover, save_track_covers,
                                   load_track_covers, cover_jpeg, save_finished_cover)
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



if __name__ == '__main__':
    unittest.main()
