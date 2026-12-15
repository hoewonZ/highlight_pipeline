import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from pipeline.audio_cache import ensure_source_audio, ensure_source_audios, prepare_audio_outputs


class AudioProgressTests(unittest.TestCase):
    def test_two_tracks_use_one_source_scan_and_partial_cache_is_reused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            video = root / 'two.mkv'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2',
                            '-f', 'lavfi', '-i', 'sine=frequency=880:duration=2', '-map', '0:a', '-map', '1:a',
                            '-c:a', 'aac', str(video)], check=True)
            values = []
            with patch('pipeline.audio_cache.prepare_audio_outputs', wraps=prepare_audio_outputs) as extract:
                paths = ensure_source_audios(video, root / 'tmp', [0, 1], progress=values.append)
                extract.assert_called_once()
                self.assertEqual(len(extract.call_args.args[1]), 2)
            self.assertTrue(all(p.is_file() for p in paths))
            self.assertEqual(values[-1], 100.0)
            first_bytes = paths[0].read_bytes()
            paths[1].unlink()
            with patch('pipeline.audio_cache.prepare_audio_outputs', wraps=prepare_audio_outputs) as extract:
                reused = ensure_source_audios(video, root / 'tmp', [0, 1], progress=values.append)
                extract.assert_called_once()
                self.assertEqual(len(extract.call_args.args[1]), 1)
            self.assertEqual(reused, paths)
            self.assertEqual(paths[0].read_bytes(), first_bytes)
            with patch('pipeline.audio_cache.prepare_audio_outputs') as extract:
                ensure_source_audios(video, root / 'tmp', [0, 1], progress=values.append)
                extract.assert_not_called()

    def test_copy_reports_progress_and_reuses_cached_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            video = root / 'source.mkv'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                            'sine=frequency=440:duration=2', '-c:a', 'aac', str(video)], check=True)
            values = []
            output = ensure_source_audio(video, root / 'tmp', 0, progress=values.append)
            self.assertTrue(output.is_file())
            self.assertEqual(values[0], None)
            self.assertEqual(values[-1], 100.0)
            self.assertTrue(all(v is None or 0 <= v <= 100 for v in values))
            before = output.stat().st_mtime_ns
            values.clear()
            ensure_source_audio(video, root / 'tmp', 0, progress=values.append)
            self.assertEqual(values, [None, 100.0])
            self.assertEqual(output.stat().st_mtime_ns, before)




if __name__ == '__main__':
    unittest.main()
