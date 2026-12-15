from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

from pipeline.adopt_phase1 import adopt_completed_phase1
from pipeline.common import read_json, write_json
from pipeline.config import make_config
from pipeline.preflight import phase_status


class LegacyPhase1AdoptionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        video = root / 'source.mkv'
        video.write_bytes(b'source-identity')
        started_at = datetime.fromtimestamp(video.stat().st_mtime + 1, timezone.utc)
        self.provenance = dict(task_id='legacy-test', started_at=started_at.isoformat())
        self.cfg = make_config(str(video), workdir=str(root / 'work'))
        self.cfg['phase1']['scene'].update(images_per_scene=1, thumb_width=40)
        directory = Path(self.cfg['tmp']['frames'])
        directory.mkdir(parents=True)
        rows = []
        for idx in (1, 2):
            name = f'scene_{idx:03d}.jpg'
            image_path = directory / name
            Image.new('RGB', (40, 30), 'orange').save(image_path)
            image_mtime = started_at.timestamp() + 1
            os.utime(image_path, (image_mtime, image_mtime))
            rows.append(dict(idx=idx, start=idx-1, end=idx, frames=[name],
                             frame_times=[idx-1], frame_roles=['start']))
        self.path = Path(self.cfg['paths']['scenes'])
        write_json(self.path, dict(video=str(video), scenes=rows, stats=dict(n_scenes=2, fps=10, duration_sec=2),
                                   detection_config=self.cfg['phase1']['scene']))
        result_mtime = started_at.timestamp() + 1
        self.path.touch()
        os.utime(self.path, (result_mtime, result_mtime))
        self.original = self.path.read_bytes()

    def tearDown(self):
        self.temp.cleanup()

    def test_adopted_result_is_reused_with_matching_settings_and_keeps_backup(self):
        report = adopt_completed_phase1(self.cfg, self.provenance)
        self.assertEqual(report['images'], 2)
        self.assertEqual(Path(report['backup']).read_bytes(), self.original)
        self.assertTrue(phase_status(self.cfg, 1)['done'])
        self.cfg['phase1']['scene']['images_per_scene'] = 4
        self.assertFalse(phase_status(self.cfg, 1)['done'])

    def test_missing_image_never_marks_the_result_complete(self):
        (Path(self.cfg['tmp']['frames']) / 'scene_002.jpg').unlink()
        with self.assertRaises(OSError):
            adopt_completed_phase1(self.cfg, self.provenance)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_changed_parameters_are_rejected_without_modifying_results(self):
        self.cfg['phase1']['scene']['scene_threshold'] += 1
        with self.assertRaisesRegex(ValueError, '参数'):
            adopt_completed_phase1(self.cfg, self.provenance)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_new_modules_import_when_running_worker_has_cached_legacy_console(self):
        script = """
import sys, types
console = types.ModuleType('pipeline.console')
console.section = console.summary = lambda *args, **kwargs: None
sys.modules['pipeline.console'] = console
import pipeline.death_detect
import pipeline.phase1
import pipeline.phase2
import pipeline.scene_checkpoint
"""
        result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
