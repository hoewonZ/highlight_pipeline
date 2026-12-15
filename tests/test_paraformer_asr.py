import unittest
from pipeline.paraformer_asr import aligned_rows


class AlignmentRowsTests(unittest.TestCase):
    def test_paraformer_does_not_delete_genuine_adjacent_repetitions(self):
        import tempfile
        from types import SimpleNamespace
        import numpy as np
        from pipeline.phase3 import transcribe_segments
        rows = [dict(start=0, end=.5, text='我看看'), dict(start=.5, end=1, text='我看看')]
        model = SimpleNamespace(batch_size=2, cache_version='test',
            transcribe_aligned=lambda *args: rows)
        with tempfile.TemporaryDirectory() as directory:
            result = transcribe_segments(model, np.zeros(16000, dtype=np.float32),
                16000, [(0, 1)], 0, 'zh', 5, directory, 'voice')
        self.assertEqual([r['text'] for r in result], ['我看看', '我看看'])

    def test_sentence_length_and_duration_limits_preserve_text(self):
        words = list('好'*50)
        stamps = [[i*300,(i+1)*300] for i in range(50)]
        rows = aligned_rows(''.join(words), words, stamps, 0, 16)
        self.assertEqual(''.join(r['text'] for r in rows), ''.join(words))
        self.assertTrue(all(len(r['text'])<=28 and r['end']-r['start']<=6.001 for r in rows))

    def test_task_routes_independent_alignment_settings(self):
        from pipeline.config import make_config
        from pipeline.checkpoints import phase3_key
        from pipeline.task_backend import task_audio_overrides, task_defaults
        values = task_defaults()
        values.update(asr_backend='paraformer', fa_device='cuda', fa_batch='8')
        cfg = make_config('test.mkv', patch=task_audio_overrides(values, 2))
        self.assertEqual(cfg['phase3']['asr']['fa_batch_size'], 8)
        self.assertEqual(cfg['phase3']['asr']['fa_device'], 'cuda')
        before = phase3_key(cfg)
        cfg['phase3']['asr']['fa_device'] = 'cpu'
        self.assertNotEqual(before, phase3_key(cfg))

    def test_alignment_gpu_is_included_in_scheduler(self):
        from pipeline.config import make_config
        from pipeline.run import _phase3_uses_gpu
        cfg = make_config('test.mkv')
        cfg['phase3']['asr'].update(backend='paraformer', device='cpu', fa_device='cuda')
        cfg['phase3']['ast']['device'] = 'cpu'
        cfg['phase3']['voice']['separate'] = False
        self.assertTrue(_phase3_uses_gpu(cfg, 'run'))
        cfg['phase3']['asr']['fa_device'] = 'cpu'
        self.assertFalse(_phase3_uses_gpu(cfg, 'run'))

    def test_source_offset_and_pause_split(self):
        rows = aligned_rows('你好呀', ['你', '好', '呀'], [[100, 200], [200, 400], [1500, 1700]], 10, 12)
        self.assertEqual([r['text'] for r in rows], ['你好', '呀'])
        self.assertEqual(rows[0]['start'], 10.1)
        self.assertEqual(rows[1]['end'], 11.7)
        self.assertIsNone(rows[0]['timing']['words'][0]['probability'])

    def test_overrun_clamped_and_flagged(self):
        row = aligned_rows('好', ['好'], [[100, 1015]], 10, 11)[0]
        self.assertEqual(row['timing']['words'][0]['end'], 11)
        self.assertEqual(row['timing']['status'], 'review')

    def test_missing_alignment_preserves_full_text(self):
        row = aligned_rows('完整文本', [], [], 10, 12)[0]
        self.assertEqual(row['text'], '完整文本')
        self.assertIn('missing_words', row['timing']['reasons'])

    def test_unknown_token_does_not_drop_source_text(self):
        row = aligned_rows('你好pro', ['你', '好'], [[0, 100], [100, 200]], 0, 1, True)[0]
        self.assertEqual(row['text'], '你好pro')
        self.assertEqual(row['timing']['status'], 'review')
