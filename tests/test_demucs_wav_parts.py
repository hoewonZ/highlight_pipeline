import contextlib
import io
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

from pipeline import phase3
from pipeline.audio_cache import cache_record, file_identity
from pipeline.config import make_config


class DemucsWavPartsTests(unittest.TestCase):
    def test_chunk_stitching_and_downstream_mono_read(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            rate = 100
            samples = np.arange(800, dtype=np.int16)
            stereo = np.column_stack((samples, -samples // 2))
            source = root / 'input.wav'
            sf.write(source, stereo, rate, format='WAV', subtype='PCM_16')
            outputs = [root / 'out' / name for name in ('vocals.wav', 'no_vocals.wav')]
            calls = []

            def separate(cmd, *args):
                calls.append(cmd)
                target = Path(cmd[cmd.index('-o') + 1]) / 'htdemucs' / Path(cmd[-1]).stem
                target.mkdir(parents=True)
                for name in ('vocals.wav', 'no_vocals.wav'):
                    shutil.copyfile(cmd[-1], target / name)
                return subprocess.CompletedProcess(cmd, 0, '', '')

            with patch.object(phase3, '_demucs_call', side_effect=separate), \
                    patch.object(phase3, '_demucs_chunk_limit', return_value=300), \
                    contextlib.redirect_stdout(io.StringIO()):
                phase3._demucs_chunks(str(source), [str(p) for p in outputs],
                                      'htdemucs', 'cpu', str(root / 'log'), 'test')
            self.assertEqual(len(calls), 3)
            for output in outputs:
                with output.open('rb') as f:
                    self.assertEqual(f.read(4), b'RIFF')
                actual, actual_rate = sf.read(output, dtype='int16')
                np.testing.assert_array_equal(actual, stereo)
                mono, mono_rate = phase3.read_wav_mono(str(output))
                self.assertEqual((actual_rate, mono_rate), (rate, rate))
                np.testing.assert_array_equal(mono, stereo.astype(np.float32).mean(axis=1) / 32768)

    def test_truncated_resample_cache_is_rebuilt_before_separation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source.wav'
            sf.write(source, .1 * np.sin(np.arange(16000 * 4) / 10), 16000, subtype='PCM_16')
            sep = root / 'sep'
            sep.mkdir()
            inp = sep / 'voice1_44k_stereo.wav'
            sf.write(inp, np.zeros((44100, 2)), 44100, subtype='PCM_16')
            key = {'source': file_identity(source), 'sr': 44100, 'channels': 2, 'version': 1}
            cache_record(str(inp) + '.cache.json', key, [inp])
            p3 = make_config('unused.mkv')['phase3']
            calls = []

            def separate(cmd, *args):
                calls.append(cmd)
                self.assertAlmostEqual(sf.info(cmd[-1]).duration, 4)
                target = Path(cmd[cmd.index('-o') + 1]) / p3['demucs']['model'] / Path(cmd[-1]).stem
                target.mkdir(parents=True)
                for name in ('vocals.wav', 'no_vocals.wav'):
                    shutil.copyfile(cmd[-1], target / name)
                return subprocess.CompletedProcess(cmd, 0, '', '')

            with patch.object(phase3, '_demucs_call', side_effect=separate), \
                    patch.object(phase3, 'sh', wraps=phase3.sh) as shell, \
                    contextlib.redirect_stdout(io.StringIO()):
                outputs = phase3._demucs_separate(str(source), str(sep), p3, 'voice1')
                phase3._demucs_separate(str(source), str(sep), p3, 'voice1')
            self.assertEqual(len(calls), 1)
            shell.assert_called_once()
            command = shell.call_args.args[0]
            self.assertNotIn('-rf64', command)
            for output in outputs:
                self.assertAlmostEqual(sf.info(output).duration, 4)

    def test_bad_resample_fails_before_demucs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source.wav'
            sf.write(source, np.zeros(16000 * 4), 16000, subtype='PCM_16')

            def bad_resample(cmd):
                sf.write(cmd[-1], np.zeros((44100, 2)), 44100, subtype='PCM_16')
                return subprocess.CompletedProcess(cmd, 0, '', '')

            with patch.object(phase3, 'sh', side_effect=bad_resample), \
                    patch.object(phase3, '_demucs_chunks') as separate:
                with self.assertRaisesRegex(RuntimeError, '重采样音频格式或长度不匹配'):
                    phase3._demucs_separate(str(source), str(root / 'sep'),
                                            make_config('unused.mkv')['phase3'], 'voice1')
                separate.assert_not_called()

    def test_capacity_parts_are_ordinary_wav_and_reused_independently(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source.wav'
            sf.write(source, np.full(16000 * 8, .25), 16000, subtype='PCM_16')
            p3 = make_config('unused.mkv')['phase3']
            calls = []

            def separate(cmd, *args):
                calls.append(cmd)
                target = Path(cmd[cmd.index('-o') + 1]) / p3['demucs']['model'] / Path(cmd[-1]).stem
                target.mkdir(parents=True)
                for name in ('vocals.wav', 'no_vocals.wav'):
                    shutil.copyfile(cmd[-1], target / name)
                return subprocess.CompletedProcess(cmd, 0, '', '')

            # Exercise the real capacity calculation with a three-second budget.
            with patch.object(phase3, '_WAV_SAFE_BYTES', 44100 * 4 * 3), \
                    patch.object(phase3, '_demucs_call', side_effect=separate), \
                    contextlib.redirect_stdout(io.StringIO()):
                outputs = phase3._demucs_separate(str(source), str(root / 'sep'), p3, 'voice1')
                self.assertEqual(len(calls), 3)
                for stems in outputs:
                    self.assertEqual([sf.info(p).frames for p in stems],
                                     [44100 * 3, 44100 * 3, 44100 * 2])
                    mono, rate = phase3.read_wav_mono(stems)
                    self.assertEqual((len(mono), rate), (44100 * 8, 44100))
                    # FFmpeg applies -3 dB when mapping mono into stereo.
                    np.testing.assert_allclose(mono, .25 / np.sqrt(2), atol=1 / 32768)
                phase3._demucs_separate(str(source), str(root / 'sep'), p3, 'voice1')
                self.assertEqual(len(calls), 3)
                self.assertFalse(list((root / 'sep').rglob('*.demucs_chunks')))
                # Checkpoints were cleaned; only the damaged capacity part is rerun.
                Path(outputs[0][1]).write_bytes(b'broken')
                phase3._demucs_separate(str(source), str(root / 'sep'), p3, 'voice1')
                self.assertEqual(len(calls), 4)
                self.assertEqual(sf.info(outputs[0][1]).frames, 44100 * 3)
            for wav in (root / 'sep').rglob('*.wav'):
                with wav.open('rb') as stream:
                    self.assertEqual(stream.read(4), b'RIFF')
                self.assertLess(wav.stat().st_size, 44100 * 4 * 3 + 1024)


    def test_checkpoints_survive_failed_final_commit_then_cleaned_after_success(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source.wav'
            sf.write(source, .1 * np.sin(np.arange(16000 * 4) / 10), 16000, subtype='PCM_16')
            sep = root / 'sep'
            p3 = make_config('unused.mkv')['phase3']
            checkpoint = sep / 'voice1_44k_stereo.wav.demucs_chunks'
            calls = []
            original_record = phase3.cache_record

            def separate(cmd, *args):
                calls.append(cmd)
                target = Path(cmd[cmd.index('-o') + 1]) / p3['demucs']['model'] / Path(cmd[-1]).stem
                target.mkdir(parents=True)
                for name in ('vocals.wav', 'no_vocals.wav'):
                    shutil.copyfile(cmd[-1], target / name)
                return subprocess.CompletedProcess(cmd, 0, '', '')

            def fail_final_record(path, key, outputs):
                if str(path).endswith('.demucs.cache.json') and outputs:
                    raise OSError('final cache commit failed')
                return original_record(path, key, outputs)

            with patch.object(phase3, '_demucs_call', side_effect=separate), \
                    contextlib.redirect_stdout(io.StringIO()):
                with patch.object(phase3, 'cache_record', side_effect=fail_final_record):
                    with self.assertRaisesRegex(OSError, 'final cache commit failed'):
                        phase3._demucs_separate(str(source), str(sep), p3, 'voice1')
                self.assertTrue(checkpoint.is_dir())
                self.assertEqual(len(calls), 1)
                outputs = phase3._demucs_separate(str(source), str(sep), p3, 'voice1')
                self.assertEqual(len(calls), 1)
                self.assertFalse(checkpoint.exists())
                self.assertTrue(all(Path(p).is_file() for p in outputs))
                # A leftover checkpoint after a cleanup interruption is removed on cache hit.
                checkpoint.mkdir()
                (checkpoint / 'leftover.wav').write_bytes(b'leftover')
                phase3._demucs_separate(str(source), str(sep), p3, 'voice1')
                self.assertFalse(checkpoint.exists())
                self.assertEqual(len(calls), 1)


class DemucsChunkCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'input.wav'
        samples = np.arange(800, dtype=np.int16)
        self.stereo = np.column_stack((samples, -samples // 2))
        sf.write(self.source, self.stereo, 100, subtype='PCM_16')
        self.outputs = [self.root / 'out' / name for name in ('vocals.wav', 'no_vocals.wav')]
        self.calls = []
        self.fail_on = None
        self.partial_on = None

    def run_chunks(self, limit=300, model='htdemucs'):
        def separate(cmd, *args):
            self.calls.append(sf.info(cmd[-1]).frames)
            if len(self.calls) == self.fail_on:
                return subprocess.CompletedProcess(cmd, 1, '', 'interrupted inference')
            target = Path(cmd[cmd.index('-o') + 1]) / model / Path(cmd[-1]).stem
            target.mkdir(parents=True)
            for name in ('vocals.wav', 'no_vocals.wav'):
                if len(self.calls) == self.partial_on and name == 'no_vocals.wav':
                    sf.write(target / name, np.zeros((10, 2), dtype=np.int16), 100)
                else:
                    shutil.copyfile(cmd[-1], target / name)
            return subprocess.CompletedProcess(cmd, 0, '', '')

        with patch.object(phase3, '_demucs_call', side_effect=separate), \
                patch.object(phase3, '_demucs_chunk_limit', return_value=limit), \
                contextlib.redirect_stdout(io.StringIO()) as log:
            phase3._demucs_chunks(str(self.source), [str(p) for p in self.outputs],
                                  model, 'cpu', str(self.root / 'log'), 'test')
        return log.getvalue()

    def assert_audio_complete(self):
        for output in self.outputs:
            actual, rate = sf.read(output, dtype='int16')
            self.assertEqual(rate, 100)
            np.testing.assert_array_equal(actual, self.stereo)

    def test_resume_after_failure_preserves_completed_span_when_memory_changes(self):
        self.fail_on = 2
        with self.assertRaisesRegex(RuntimeError, 'interrupted inference'):
            self.run_chunks()
        self.assertEqual(self.calls, [500, 500])
        self.fail_on = None
        log = self.run_chunks(limit=200)
        self.assertIn('复用已保存的第 1 段', log)
        # First 300 frames (plus 200 overlap) were saved before the interruption.
        self.assertEqual(self.calls[2:], [400, 300, 100])
        self.assert_audio_complete()

    def test_all_saved_chunks_reused_and_only_damaged_chunk_recomputed(self):
        self.run_chunks()
        self.assertEqual(len(self.calls), 3)
        self.run_chunks(limit=200)
        self.assertEqual(len(self.calls), 3)
        damaged = Path(str(self.source) + '.demucs_chunks') / f'chunk_{300:016d}' / 'vocals.wav'
        damaged.write_bytes(b'broken')
        self.run_chunks()
        self.assertEqual(len(self.calls), 4)
        self.assert_audio_complete()

    def test_partial_pair_is_not_reused(self):
        self.partial_on = 1
        with self.assertRaisesRegex(ValueError, '格式或长度不匹配'):
            self.run_chunks()
        self.partial_on = None
        self.run_chunks()
        self.assertEqual(len(self.calls), 4)
        self.assert_audio_complete()

    def test_changed_source_or_model_invalidates_chunks(self):
        self.run_chunks()
        self.run_chunks(model='other_model')
        self.assertEqual(len(self.calls), 6)
        stat = self.source.stat()
        import os
        os.utime(self.source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1000000000))
        self.run_chunks(model='other_model')
        self.assertEqual(len(self.calls), 9)
        self.assert_audio_complete()

    def test_silent_chunks_skip_inference_and_keep_exact_timeline(self):
        self.stereo[:500] = 0
        sf.write(self.source, self.stereo, 100, subtype='PCM_16')
        log = self.run_chunks()
        self.assertIn('纯静音，跳过模型推理', log)
        self.assertEqual(len(self.calls), 2)
        self.assert_audio_complete()
        self.run_chunks(limit=200)
        self.assertEqual(len(self.calls), 2)

    def test_entire_silent_track_never_loads_model(self):
        self.stereo[:] = 0
        sf.write(self.source, self.stereo, 100, subtype='PCM_16')
        self.run_chunks()
        self.assertEqual(self.calls, [])
        self.assert_audio_complete()


if __name__ == '__main__':
    unittest.main()
