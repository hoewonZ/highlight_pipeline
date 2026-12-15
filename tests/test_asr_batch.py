import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from pipeline import phase3
from pipeline.asr_batch import transcribe_batch
from pipeline.task_backend import task_audio_overrides, task_defaults


class NativeBatchTests(unittest.TestCase):
    def test_explicit_clips_keep_absolute_time_and_disable_internal_vad(self):
        model = SimpleNamespace(frames_per_second=50)
        rows = [SimpleNamespace(start=20.5, end=40, seek=1000, text=" 后一句 ",
                                no_speech_prob=0.1, avg_logprob=-0.2),
                SimpleNamespace(start=40, end=41, seek=2000, text="静音幻听",
                                no_speech_prob=0.95, avg_logprob=-2)]
        pipe = Mock()
        pipe.transcribe.return_value = (iter(rows), None)
        with patch("faster_whisper.BatchedInferencePipeline", return_value=pipe):
            result = transcribe_batch(model, np.zeros(50 * 16000), [(20, 22), (40, 42)], "auto", 5)
        self.assertEqual([(r['start'], r['end'], r['text']) for r in result], [(20.5, 22, "后一句")])
        self.assertEqual(result[0]['timing']['status'], 'review')
        options = pipe.transcribe.call_args.kwargs
        self.assertEqual(options["clip_timestamps"], [{"start": 20, "end": 22}, {"start": 40, "end": 42}])
        self.assertFalse(options["vad_filter"])
        self.assertFalse(options["without_timestamps"])
        self.assertTrue(options['word_timestamps'])
        self.assertIsNone(options["language"])
        self.assertEqual(options["batch_size"], 2)

    def test_oversized_clip_is_not_silently_truncated(self):
        with self.assertRaises(ValueError):
            transcribe_batch(None, np.zeros(16000), [(0, 31)], "zh", 5)


class BatchDispatchTests(unittest.TestCase):
    def run_asr(self, folder, batch_size=4, tag="voice", max_chunk=30):
        # Four separate regions: never pack across the long gaps.
        data = np.ones(80 * 16000, dtype=np.float32) * 0.1
        return phase3.transcribe_segments(None, data, 16000, [(0, 1), (20, 21), (40, 41), (60, 61)],
                                         0, "zh", 5, folder, tag, pack_gap=0,
                                         batch_size=batch_size, max_chunk=max_chunk)

    def test_both_player_and_npc_use_native_batches(self):
        for tag in ("voice", "game"):
            with self.subTest(tag=tag), tempfile.TemporaryDirectory() as folder:
                def response(model, data, clips, language, beam):
                    return [{"start": s, "end": e, "text": f"第{s}句"} for s, e in clips]
                with patch.object(phase3, "transcribe_batch", side_effect=response) as batch, \
                        patch.object(phase3, "transcribe_wav") as serial, \
                        contextlib.redirect_stdout(io.StringIO()):
                    result = self.run_asr(folder, tag=tag)
                batch.assert_called_once()
                self.assertEqual(len(batch.call_args.args[2]), 4)
                serial.assert_not_called()
                self.assertEqual([s["start"] for s in result], [0, 20, 40, 60])
                metrics = json.loads((Path(folder) / f"{tag}_metrics.json").read_text())
                self.assertEqual((metrics["n_chunks"], metrics["n_calls"]), (4, 1))

    def test_partial_batch_failure_retries_without_losing_or_duplicating_rows(self):
        sizes = []
        def response(model, data, clips, language, beam):
            sizes.append(len(clips))
            yield {"start": clips[0][0], "end": clips[0][1], "text": str(clips[0][0])}
            if len(clips) > 2:
                raise RuntimeError("CUDA failed with error out of memory")
            for s, e in clips[1:]:
                yield {"start": s, "end": e, "text": str(s)}
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(phase3, "transcribe_batch", side_effect=response), \
                patch.object(phase3, "release_torch_cache"), \
                contextlib.redirect_stdout(io.StringIO()):
            result = self.run_asr(folder)
            metrics = json.loads((Path(folder) / "voice_metrics.json").read_text())
        self.assertEqual(sizes, [4, 2, 2])
        self.assertEqual([s["start"] for s in result], [0, 20, 40, 60])
        self.assertEqual(metrics["n_attempts"], 3)
        self.assertEqual(metrics["effective_batch_size"], 2)
        self.assertEqual(metrics["n_calls"], 2)

    def test_oom_can_reduce_to_serial_without_switching_device(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(phase3, "transcribe_batch", side_effect=RuntimeError("CUDA out of memory")), \
                patch.object(phase3, "transcribe_wav", return_value=[{"start": 0, "end": 1, "text": "好"}]) as serial, \
                patch.object(phase3, "release_torch_cache"), \
                contextlib.redirect_stdout(io.StringIO()):
            result = self.run_asr(folder, batch_size=2)
        self.assertEqual(serial.call_count, 4)
        self.assertEqual([s["start"] for s in result], [0, 20, 40, 60])

    def test_non_memory_errors_are_not_hidden(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(phase3, "transcribe_batch", side_effect=RuntimeError("bad model input")), \
                patch.object(phase3, "transcribe_wav") as serial, \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "bad model input"):
                self.run_asr(folder)
            serial.assert_not_called()

    def test_batch_planner_caps_user_chunk_limit_to_thirty_seconds(self):
        groups = []
        def response(model, data, clips, language, beam):
            groups.extend(clips)
            return []
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(phase3, "transcribe_batch", side_effect=response), \
                contextlib.redirect_stdout(io.StringIO()):
            phase3.transcribe_segments(None, np.zeros(60 * 16000), 16000, [(0, 60)],
                                      0, "zh", 5, folder, "voice", batch_size=4, max_chunk=60)
        self.assertEqual(groups, [(0, 30), (30, 60)])

    def test_task_batch_size_is_passed_to_shared_asr_config(self):
        values = task_defaults()
        self.assertEqual(task_audio_overrides(values, 2)["phase3.asr.batch_size"], 4)
        values["asr_batch"] = "1"
        self.assertEqual(task_audio_overrides(values, 2)["phase3.asr.batch_size"], 1)
        values["asr_batch"] = "0"
        with self.assertRaises(ValueError):
            task_audio_overrides(values, 2)


if __name__ == "__main__":
    unittest.main()
