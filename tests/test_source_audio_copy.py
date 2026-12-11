import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from pipeline.audio_cache import ensure_source_audio, source_audio_path, preview_audio_args, legacy_preview_audio_dir


class SourceAudioCopyTests(unittest.TestCase):
    def test_analysis_pcm_preserves_initial_offset_and_packet_gap(self):
        import numpy as np
        import soundfile as sf
        from pipeline.audio_cache import analysis_audio_args, prepare_audio_outputs
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'gapped.mkv'
            output = Path(folder) / 'analysis.wav'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                            'sine=frequency=440:sample_rate=16000:duration=2', '-af',
                            r'asetpts=PTS+0.1/TB+if(gte(T\,1)\,0.25/TB\,0)',
                            '-c:a', 'pcm_s16le', str(source)], check=True)
            prepare_audio_outputs(source, [(output, analysis_audio_args(16000))])
            data, sr = sf.read(output)
            self.assertAlmostEqual(len(data) / sr, 2.35, delta=.003)
            self.assertLess(np.max(np.abs(data[:int(.09*sr)])), .001)
            self.assertLess(np.max(np.abs(data[int(1.14*sr):int(1.32*sr)])), .001)
            self.assertGreater(np.sqrt(np.mean(data[int(1.5*sr):int(1.7*sr)]**2)), .05)

    def test_workspace_tracks_survive_video_move_and_metadata_changes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            old = root / 'tmp' / 'preview_audio' / 'old-path-hash'
            old.mkdir(parents=True)
            cached = old / 'audio_1.m4a'
            cached.write_bytes(b'existing workspace track')
            # No access to the former video, new path, stat, or codec is needed.
            with patch('pipeline.audio_cache.file_identity', side_effect=AssertionError('stat')), \
                 patch('pipeline.audio_cache.probe_audio_codec', side_effect=AssertionError('probe')), \
                 patch('pipeline.audio_cache.prepare_audio_outputs') as extract:
                for video in (root / 'missing-original.mkv', root / 'moved.mkv'):
                    self.assertEqual(ensure_source_audio(video, root / 'tmp', 1), cached)
                extract.assert_not_called()

    def test_partial_old_directories_reuse_tracks_and_ignore_temporary_files(self):
        from pipeline.audio_cache import ensure_source_audios
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cache = root / 'tmp' / 'preview_audio'
            for folder, name, data in [('a', 'audio_1.m4a', b'game'),
                                       ('b', 'audio_2.m4a', b'mic'),
                                       ('a', 'audio_3.m4a', b''),
                                       ('a', 'tmp-incomplete.m4a', b'partial')]:
                target = cache / folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            with patch('pipeline.audio_cache.probe_audio_codec', return_value='aac'), \
                 patch('pipeline.audio_cache.prepare_audio_outputs') as extract:
                paths = ensure_source_audios(root / 'moved.mkv', root / 'tmp', [1, 2, 3])
                self.assertEqual(paths[:2], [cache / 'a/audio_1.m4a', cache / 'b/audio_2.m4a'])
                extract.assert_called_once()
                self.assertEqual(extract.call_args.args[1], [(paths[2], preview_audio_args(3))])

    def test_aac_packets_are_copied_and_cache_reused(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            video = root / 'source.mkv'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                            'sine=frequency=440:duration=2', '-c:a', 'aac', str(video)], check=True)
            output = ensure_source_audio(video, root / 'tmp', 0)
            self.assertEqual(output, source_audio_path(video, root / 'tmp', 0))
            def packets(path):
                return subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path),
                                                '-map', '0:a:0', '-c:a', 'copy', '-f', 'adts', '-'])
            self.assertEqual(packets(video), packets(output))
            stamp = output.stat().st_mtime_ns
            self.assertEqual(ensure_source_audio(video, root / 'tmp', 0), output)
            self.assertEqual(output.stat().st_mtime_ns, stamp)
            self.assertEqual(preview_audio_args(0)[-1], 'copy')
            moved = root / 'renamed.mkv'
            video.rename(moved)
            moved.touch()
            with patch('pipeline.audio_cache.prepare_audio_outputs') as extract:
                self.assertEqual(ensure_source_audio(moved, root / 'tmp', 0), output)
                extract.assert_not_called()
            self.assertEqual(packets(moved), packets(output))

    def test_legacy_transcoded_audio_is_not_reused(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            video = root / 'source.mkv'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                            'sine=frequency=440:duration=2', '-c:a', 'aac', str(video)], check=True)
            legacy = legacy_preview_audio_dir(video, root / 'tmp') / 'jianying_audio' / 'game_0_192k.m4a'
            legacy.parent.mkdir(parents=True)
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(video), '-c:a', 'aac',
                            '-b:a', '192k', str(legacy)], check=True)
            output = ensure_source_audio(video, root / 'tmp', 0)
            self.assertNotEqual(output, legacy)
            self.assertTrue(legacy.is_file())
            self.assertEqual(output, source_audio_path(video, root / 'tmp', 0))


if __name__ == '__main__':
    unittest.main()
