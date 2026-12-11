"""Volume metadata and reversible low-volume draft segments."""
import json
from pathlib import Path
import tempfile
import unittest
import wave
from unittest.mock import patch

import numpy as np
from PIL import Image

from pipeline.build_jianying import build_content, load_preview_for_draft
from pipeline.player_voice import measure_dialogue_levels
from tests import test_draft_frame_alignment as frame_fixture


class DialogueVolumeTests(unittest.TestCase):
    def test_levels_include_short_silent_and_invalid_intervals(self):
        rows = [dict(start=a, end=b) for a, b in [(0, .1), (.1, .2), (.2, .3), (.3, .4)]]
        audio = np.concatenate([np.full(1600, .1), np.zeros(1600), np.full(1600, np.nan)])
        measure_dialogue_levels(rows, audio)
        self.assertEqual((rows[0]['rms_dbfs'], rows[0]['peak_dbfs']), (-20, -20))
        self.assertEqual(rows[1]['rms_dbfs'], -120)
        self.assertIsNone(rows[2]['rms_dbfs'])
        self.assertIsNone(rows[3]['rms_dbfs'])

    def test_loads_levels_without_clustering_or_changing_corrected_text(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'result').mkdir()
            source = {'video': 'source.mkv', 'speech': [dict(
                speaker='player', start=1, end=3, text='原转写', rms_dbfs=-52, peak_dbfs=-40)]}
            (root / 'result/speech.json').write_text(json.dumps(source), encoding='utf-8')
            path = root / 'preview_tracks.json'
            preview = {'video': 'source.mkv', 'tracks': [{'clips': [dict(
                track='voice', src='sp0', start=1.2, end=2.8, label='纠正后的对白')]}]}
            path.write_text(json.dumps(preview), encoding='utf-8')
            clip = load_preview_for_draft(path)['tracks'][0]['clips'][0]
            self.assertEqual(clip['rms_dbfs'], -52)
            self.assertEqual(clip['label'], '纠正后的对白')
            self.assertNotIn('rms_dbfs', json.loads(path.read_text())['tracks'][0]['clips'][0])

    def test_disabled_segments_retained_with_audio_and_scene_mapping(self):
        fixture = frame_fixture.DraftFrameAlignmentTests()
        fixture.setUp()
        template = fixture.template
        template['duration'] = 6_000_000
        for track in template['tracks']:
            segment = track['segments'][0]
            segment['target_timerange']['duration'] = segment['source_timerange']['duration'] = 6_000_000
        voices = [dict(track='voice', src=f'sp{i}', sub='player', start=i+1, end=i+2,
                       label=f'对白{i}', **levels)
                  for i, levels in enumerate([{'rms_dbfs': -60}, {'rms_dbfs': -25}, {}])]
        preview = {'tracks': [{'id': 'test', 'name': 'test', 'clips': [
            dict(track='scenes', start=1, end=2.5), dict(track='scenes', start=2.5, end=5), *voices]}]}
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / 'audio.wav'
            with wave.open(str(audio), 'wb') as stream:
                stream.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                stream.writeframes(np.full(6*16000, 1000, dtype=np.int16).tobytes())
            image = Path(directory) / 'playing.png'
            Image.new('RGBA', (32, 32), 'red').save(image)
            tracks = [dict(role=role, name=role, path=str(audio), volume=.75)
                      for role in ('game', 'player')]
            for crop in (False, True):
                with self.subTest(crop=crop):
                    out, report = build_content(template, preview, cut_outside=crop,
                        audio_tracks=tracks, low_volume_threshold=-45,
                        audio_pre_ms=0, audio_post_ms=0,
                        emotion_dirs={'unassigned:player': directory})
                    self.assertEqual(report['dialogue_count'], 3)
                    self.assertEqual(report['disabled_dialogue_count'], 1)
                    self.assertEqual(report['missing_volume_count'], 1)
                    quiet_ids = report['dialogues'][0]['subtitle_segment_ids'] + report['dialogues'][0]['expression_segment_ids']
                    self.assertTrue(report['dialogues'][0]['expression_segment_ids'])
                    segments = {s['id']: s for t in out['tracks'] for s in t['segments']}
                    self.assertTrue(all(segments[s]['visible'] is False for s in quiet_ids))
                    game, player = out['tracks'][-2:]
                    self.assertTrue(all(s['visible'] for s in game['segments']))
                    disabled = [s for s in player['segments'] if not s['visible']]
                    self.assertEqual(sum(s['target_timerange']['duration'] for s in disabled), 1_000_000)
                    self.assertEqual(disabled[0]['source_timerange']['start'], 1_000_000)
                    self.assertEqual(disabled[0]['target_timerange']['start'], 0 if crop else 1_000_000)
                    self.assertTrue(all(s['volume'] == .75 for s in player['segments']))
                    self.assertEqual(sum(s['target_timerange']['duration'] for s in player['segments']), 3_000_000)
            out, report = build_content(template, preview, audio_tracks=tracks)
            self.assertEqual(report['disabled_dialogue_count'], 0)
            self.assertTrue(all(s.get('visible', True) for t in out['tracks'] for s in t['segments']))
            with self.assertRaisesRegex(ValueError, '独立'):
                build_content(template, preview, low_volume_threshold=-45)

    def test_volume_refresh_preserves_voice_bindings_and_annotations(self):
        from pipeline import phase3
        row = dict(start=0, end=1, text='对白', speaker='player1', player_id='p1', emotion='happy')
        document = dict(speech=[row], player_voice={'count': 1, 'model': 'model'},
                        voice_bindings={'player1': 'p1'})
        state = {'document': document, 'revision': 'revision'}
        with patch('pipeline.dialogue_storage.read_dialogue_storage', return_value=state), \
                patch('pipeline.dialogue_storage.write_dialogue_storage') as write, \
                patch.object(phase3, 'resolve_tracks', return_value=('voice.wav', 'game.wav')), \
                patch.object(phase3, '_read_player_track', return_value=np.full(16000, .01)), \
                patch.object(phase3, '_classify_players', side_effect=AssertionError('must reuse groups')):
            phase3._refresh_player_voices({'result_dir': 'result'}, {'player_voice_model': 'model', 'asr': {}}, {}, 1, 'cpu')
        self.assertEqual(document['voice_bindings'], {'player1': 'p1'})
        self.assertEqual((row['speaker'], row['player_id'], row['emotion']), ('player1', 'p1', 'happy'))
        self.assertEqual(row['rms_dbfs'], -40)
        write.assert_called_once_with('result', document, 'revision')


if __name__ == '__main__':
    unittest.main()
