import unittest
from unittest.mock import patch
from pipeline.player_voice import map_voice_windows


class IndependentVoiceTests(unittest.TestCase):
    def test_turn_split_preserves_every_word_and_does_not_touch_uncertain_alignment(self):
        from pipeline.player_voice import split_voice_turns
        words = [dict(word=w, start=i*.5, end=(i+1)*.5) for i,w in enumerate('你好再见')]
        row = dict(start=0, end=2, text='你好再见', timing=dict(status='aligned', words=words))
        windows = [dict(start=0, end=1, speaker='player1'), dict(start=1, end=2, speaker='player2')]
        result = split_voice_turns([row], windows)
        self.assertEqual([r['text'] for r in result], ['你好', '再见'])
        self.assertEqual([w for r in result for w in r['timing']['words']], words)
        row['timing']['status'] = 'review'
        self.assertEqual(split_voice_turns([row], windows), [row])

    def test_cache_migration_only_requires_voice_refresh_for_paraformer(self):
        import json
        import tempfile
        from pathlib import Path
        from pipeline.config import make_config
        from pipeline.checkpoints import phase3_key
        from pipeline.echo_cancel import preprocessing_signature
        from pipeline.preflight import phase_status, AUDIO_ANALYSIS_VERSION
        with tempfile.TemporaryDirectory() as directory:
            cfg = make_config('missing.mkv', workdir=directory)
            path = Path(cfg['paths']['speech']);path.parent.mkdir(parents=True)
            Path(cfg['paths']['game_sound']).write_text('{}')
            for backend, enabled, method, expected in [
                ('whisper', True, None, True), ('paraformer', True, None, False),
                ('paraformer', True, 'independent_vad', True), ('paraformer', False, None, True)]:
                cfg['phase3']['asr']['backend'] = backend
                cfg['phase3']['player_voice_enabled'] = enabled
                doc = dict(video=cfg['video'], speech=[], analysis_version=AUDIO_ANALYSIS_VERSION,
                    analysis_signature=phase3_key(cfg), asr_batch_size=4,
                    reference_aec=dict(signature=preprocessing_signature(cfg)),
                    player_voice=dict(count=2 if enabled else 0,
                        model=cfg['phase3']['player_voice_model'], method=method))
                path.write_text(json.dumps(doc), encoding='utf-8')
                status = phase_status(cfg, 3)
                self.assertEqual(status['done'], expected, (backend, enabled, method))
                self.assertEqual(status['voice_only'], not expected)

    def test_mixed_speakers_remain_unknown(self):
        rows = [dict(start=0, end=4), dict(start=0, end=2)]
        windows = [dict(start=0, end=2, speaker='player1'),
                   dict(start=2, end=4, speaker='player2')]
        map_voice_windows(rows, windows)
        self.assertEqual([r['speaker'] for r in rows], ['player_unknown', 'player1'])

    def test_unknown_evidence_is_not_discarded(self):
        rows = [dict(start=0, end=4)]
        map_voice_windows(rows, [dict(start=0, end=1, speaker='player1'),
                                dict(start=1, end=4, speaker='player_unknown')])
        self.assertEqual(rows[0]['speaker'], 'player_unknown')

    def test_backend_routing_preserves_whisper(self):
        from pipeline.phase3 import _classify_players
        p3 = dict(asr=dict(device='cpu'), player_voice_model='model')
        with patch('pipeline.player_voice.measure_dialogue_levels'), \
             patch('pipeline.player_voice.classify_player_voices', return_value={'player1': 1}) as old, \
             patch('pipeline.player_voice.classify_independent_voices', return_value=({'player1': 1}, {'method': 'independent_vad'})) as new:
            result = _classify_players(p3, [], [], 2, 'cpu', {})
            old.assert_called_once();new.assert_not_called()
            self.assertNotIn('method', result)
            p3['asr']['backend'] = 'paraformer'
            result = _classify_players(p3, [], [], 2, 'cpu', {})
            new.assert_called_once()
            self.assertEqual(result['method'], 'independent_vad')
