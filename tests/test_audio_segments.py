import contextlib
import io
import json
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import Mock, patch

import numpy as np

from pipeline.audio_segments import energy_regions, merge_voiced_regions, plan_asr_chunks
from pipeline.config import make_config
from pipeline import phase3
from pipeline.gpu import release_torch_cache


class VadTests(unittest.TestCase):
    def test_distant_short_regions_never_extend_previous_speech(self):
        result = merge_voiced_regions([(0, 2), (60, 60.4)], merge_gap=0.6, min_dur=0.15)
        self.assertEqual(result, [(0, 2), (60, 60.4)])

    def test_short_noise_is_filtered_without_dragging_silence(self):
        self.assertEqual(merge_voiced_regions([(0, 2), (60, 60.05)], min_dur=0.15), [(0, 2)])

    def test_short_words_are_merged_before_duration_filter(self):
        self.assertEqual(merge_voiced_regions([(0, 0.1), (0.2, 0.3)], 0.3, 0.15), [(0, 0.3)])

    def test_audio_tail_and_short_input_are_not_dropped(self):
        cfg = make_config("test.mkv")["phase3"]["vad"]
        sr = 16000
        self.assertEqual(energy_regions(np.zeros(sr), sr, cfg), [])
        data = np.zeros(sr, dtype=np.float32)
        data[-4000:] = 0.2
        regions = energy_regions(data, sr, cfg)
        self.assertAlmostEqual(regions[-1][1], 1.0)
        self.assertEqual(energy_regions(np.full(160, 0.2), sr, cfg), [(0.0, 0.01)])

    def test_vectorized_energy_matches_scalar_reference_including_block_edges(self):
        cfg = make_config("test.mkv")["phase3"]["vad"]
        rng = np.random.default_rng(7)
        data = rng.normal(0, 0.001, 700000).astype(np.float32)
        data[653000:659000] += 0.2
        sr = 16000
        win, hop = int(sr * cfg["win"]), int(sr * cfg["hop"])
        flags = []
        for start in range(0, len(data), hop):
            chunk = data[start:start + win]
            flags.append(20 * np.log10(np.sqrt(np.mean(chunk * chunk)) + 1e-9) > cfg["sil_db"])
        changes = np.diff(np.r_[0, np.asarray(flags, dtype=np.int8), 0])
        expected = [(float(a * hop / sr), float(min(len(data), (b - 1) * hop + win) / sr))
                    for a, b in zip(np.flatnonzero(changes == 1), np.flatnonzero(changes == -1))]
        self.assertEqual(energy_regions(data, sr, cfg), expected)


class ChunkPlanningTests(unittest.TestCase):
    def test_pack_close_regions_but_preserve_long_silence(self):
        chunks = plan_asr_chunks([(1, 2), (2.5, 3), (60, 61)], 100, pad=0, pack_gap=1)
        self.assertEqual(chunks, [(1, 3), (60, 61)])

    def test_padding_overlap_is_transcribed_once(self):
        chunks = plan_asr_chunks([(1, 2), (2.4, 3)], 5, pad=0.3, pack_gap=0)
        self.assertEqual(chunks, [(0.7, 3.3)])

    def test_long_interval_is_balanced_and_covers_all_audio(self):
        chunks = plan_asr_chunks([(0, 31)], 31, pad=0)
        self.assertEqual(chunks, [(0, 15.5), (15.5, 31)])
        chunks = plan_asr_chunks([(0, 95)], 95, pad=0)
        self.assertEqual(chunks[0][0], 0)
        self.assertEqual(chunks[-1][1], 95)
        self.assertTrue(all(e - s <= 30 for s, e in chunks))
        self.assertTrue(all(left[1] == right[0] for left, right in zip(chunks, chunks[1:])))

    def test_invalid_parameters_fail_instead_of_looping(self):
        for kwargs in ({"max_chunk": 0}, {"pack_gap": -1}, {"pad": -1}, {"max_chunk": float("nan")}):
            with self.assertRaises(ValueError):
                plan_asr_chunks([(0, 1)], 2, **kwargs)

    def test_in_memory_asr_preserves_absolute_timestamps_and_metrics(self):
        with tempfile.TemporaryDirectory() as folder:
            data = np.ones(20 * 44100, dtype=np.float32) * 0.1
            response = [{"start": 0.25, "end": 0.75, "text": "测试"}]
            with patch.object(phase3, "transcribe_wav", return_value=response) as transcribe, \
                    patch.object(phase3, "write_wav") as write_wav, \
                    contextlib.redirect_stdout(io.StringIO()):
                result = phase3.transcribe_segments(None, data, 44100, [(10, 11)],
                                                    0, "zh", 5, folder, "voice")
            write_wav.assert_not_called()
            audio = transcribe.call_args.args[1]
            self.assertIsInstance(audio, np.ndarray)
            self.assertEqual(len(audio), 16000)
            self.assertEqual([(s["start"], s["end"]) for s in result], [(10.25, 10.75)])
            metrics = json.loads((Path(folder) / "voice_metrics.json").read_text())
            self.assertEqual(metrics["n_calls"], 1)
            self.assertEqual(metrics["submitted_seconds"], 1)

    def test_empty_vad_never_calls_whisper(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(phase3, "transcribe_wav") as transcribe, \
                contextlib.redirect_stdout(io.StringIO()):
            result = phase3.transcribe_segments(None, np.zeros(16000), 16000, [],
                                                0.3, "zh", 5, folder, "voice")
            self.assertEqual(result, [])
            transcribe.assert_not_called()


class GpuHandoffTests(unittest.TestCase):
    def test_completed_torch_model_cache_is_released(self):
        torch = Mock()
        torch.cuda.is_available.return_value = True
        with patch.dict(sys.modules, {"torch": torch}), contextlib.redirect_stdout(io.StringIO()):
            release_torch_cache("测试阶段")
        torch.cuda.empty_cache.assert_called_once()

    def test_cpu_path_does_not_touch_cuda_cache(self):
        torch = Mock()
        torch.cuda.is_available.return_value = False
        with patch.dict(sys.modules, {"torch": torch}):
            release_torch_cache()
        torch.cuda.empty_cache.assert_not_called()


if __name__ == "__main__":
    unittest.main()
