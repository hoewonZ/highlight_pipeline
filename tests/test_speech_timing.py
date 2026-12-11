import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
import numpy as np
from pipeline import phase3
from pipeline.speech_timing import aligned_sentence, shift_sentence


class TimingTests(unittest.TestCase):
    def test_word_bounds_replace_inflated_segment_and_shift_once(self):
        segment = NS(text='你好', start=0, end=20,
                     words=[NS(start=2, end=2.4, word='你', probability=.95),
                            NS(start=2.4, end=3, word='好', probability=.95)])
        row = aligned_sentence(segment, 0, 30)
        self.assertEqual((row['start'], row['end']), (2, 3))
        self.assertEqual(row['timing']['status'], 'aligned')
        row = shift_sentence(row, 100, 100, 130)
        self.assertEqual((row['start'], row['end']), (102, 103))
        self.assertEqual(row['timing']['words'][0]['start'], 102)
        self.assertEqual(row['timing']['review_range'], [100, 130])

    def test_missing_invalid_low_probability_words_are_reviewed(self):
        for words, reason in [([], 'missing_words'),
                ([NS(start=-1, end=2, word='你好', probability=.9)], 'invalid_word_bounds'),
                ([NS(start=1, end=2, word='你好', probability=.2)], 'low_word_probability')]:
            row = aligned_sentence(NS(text='你好', start=0, end=10, words=words), 0, 30)
            self.assertEqual(row['timing']['status'], 'review')
            self.assertIn(reason, row['timing']['reasons'])

    def test_dedup_cannot_claim_old_word_alignment(self):
        row = aligned_sentence(NS(text='你好', start=0, end=5,
            words=[NS(start=1, end=2, word='你好', probability=.95)]), 0, 30)
        other = shift_sentence(row, 2, 2, 32)
        result = phase3.dedup_sentences([row, other])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['timing']['status'], 'review')
        self.assertIn('dedup_merged', result[0]['timing']['reasons'])

    def test_zero_duration_text_is_retained_as_uncertain_clip(self):
        row = aligned_sentence(NS(text='进入', start=3, end=3, words=[]), 0, 30)
        self.assertEqual((row['start'], row['end']), (0, 30))
        self.assertEqual(row['timing']['status'], 'review')
        self.assertIn('invalid_segment_bounds', row['timing']['reasons'])

    def test_serial_path_preserves_word_metadata_in_source_seconds(self):
        model = NS(transcribe=lambda *args, **kwargs: (iter([
            NS(text='你好', start=0, end=1,
               words=[NS(start=.2, end=.8, word='你好', probability=.99)])]), None))
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            rows = phase3.transcribe_segments(model, np.zeros(11*16000), 16000,
                [(10,11)], 0, 'zh', 5, folder, 'game', batch_size=1)
        self.assertEqual((rows[0]['start'], rows[0]['end']), (10.2,10.8))
        self.assertEqual(rows[0]['timing']['words'][0]['start'],10.2)
        self.assertEqual(rows[0]['timing']['status'], 'aligned')

    def test_error_log_and_resume_only_unfinished_batches(self):
        with tempfile.TemporaryDirectory() as folder:
            data = np.zeros(80 * 16000, dtype=np.float32)
            def run():
                return phase3.transcribe_segments(None, data, 16000,
                    [(0, 1), (20, 21), (40, 41), (60, 61)], 0, 'zh', 5,
                    folder, 'game', pack_gap=0, batch_size=2, checkpoint_key='test')
            def response(model, data, clips, language, beam):
                if clips[0][0] == 40:
                    raise ValueError('alignment failed')
                return [{'start': s, 'end': e, 'text': str(s)} for s, e in clips]
            with patch.object(phase3, 'transcribe_batch', side_effect=response), contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(ValueError, 'alignment failed'):
                    run()
            checkpoint = json.loads((Path(folder) / 'game_checkpoint.json').read_text())
            self.assertEqual(checkpoint['offset'], 2)
            error = json.loads((Path(folder) / 'game_errors.jsonl').read_text())
            self.assertEqual(error['source_intervals'], [[40, 41], [60, 61]])
            self.assertIn('ValueError', error['traceback'])
            with patch.object(phase3, 'transcribe_batch', return_value=[
                    {'start': 40, 'end': 41, 'text': '40'},
                    {'start': 60, 'end': 61, 'text': '60'}]) as batch, contextlib.redirect_stdout(io.StringIO()):
                result = run()
            batch.assert_called_once()
            self.assertEqual(batch.call_args.args[2], [(40, 41), (60, 61)])
            self.assertEqual([r['start'] for r in result], [0, 20, 40, 60])
            self.assertTrue((Path(folder) / 'game_timing_review.json').exists())


if __name__ == '__main__':
    unittest.main()
