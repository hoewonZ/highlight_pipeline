"""Short audio streams must not prevent exporting the full video timeline."""
import tempfile
from pathlib import Path
import unittest
import wave

from pipeline.build_jianying import build_content
from tests import test_draft_frame_alignment as frame_fixture


class DraftShortAudioTests(unittest.TestCase):
    def test_player_audio_keeps_only_selected_dialogue_with_silent_gaps(self):
        fixture = frame_fixture.DraftFrameAlignmentTests()
        fixture.setUp()
        template = fixture.template
        template['duration'] = 6_000_000
        for track in template['tracks']:
            track['segments'][0]['target_timerange']['duration'] = 6_000_000
            track['segments'][0]['source_timerange']['duration'] = 6_000_000
        voices = [dict(track='voice', src=f'sp{i}', label=f'line{i}', start=a, end=b,
                       sub=sub, player_id=person, rms_dbfs=level)
                  for i, (a, b, sub, person, level) in enumerate([
                      (.2, .6, 'player', 1, -20), (1.2, 1.8, 'player', 1, -20),
                      (2.2, 2.6, 'player', 2, -20), (4.2, 4.8, 'player', 1, -60),
                      (5.2, 5.6, 'npc', None, -20)])]
        preview = {'tracks': [{'id': 'test', 'name': 'test', 'clips': [
            dict(track='scenes', start=1, end=3), dict(track='scenes', start=4, end=6), *voices]}]}
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / 'audio.wav'
            with wave.open(str(audio), 'wb') as stream:
                stream.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                stream.writeframes(b'\0\0' * (6 * 16000))
            specs = [dict(role=role, path=str(audio), volume=.75) for role in ('game', 'player')]
            for crop in (False, True):
                for threshold in (None, -45):
                    with self.subTest(crop=crop, threshold=threshold):
                        output, _ = build_content(template, preview, audio_tracks=specs,
                            audio_pre_ms=0, audio_post_ms=0,
                            cut_outside=crop, low_volume_threshold=threshold,
                            selected_people={'player:1', 'unassigned:npc'})
                        game, player = output['tracks'][-2:]
                        self.assertEqual(sum(s['target_timerange']['duration'] for s in game['segments']),
                                         4_000_000 if crop else 6_000_000)
                        expected = [(1_200_000, 200_000 if crop else 1_200_000, 600_000),
                                    (4_200_000, 2_200_000 if crop else 4_200_000, 600_000)]
                        if not crop:
                            expected.insert(0, (200_000, 200_000, 400_000))
                        self.assertEqual([(s['source_timerange']['start'], s['target_timerange']['start'],
                                           s['target_timerange']['duration']) for s in player['segments']], expected)
                        self.assertEqual(player['segments'][-1].get('visible', True), threshold is None)
                        self.assertTrue(all(s['source_timerange']['duration'] == s['target_timerange']['duration']
                                            for s in player['segments']))
            preview['tracks'][0]['clips'] = [dict(track='scenes', start=1, end=3)]
            output, _ = build_content(template, preview, audio_tracks=specs, allow_empty_voice=True)
            self.assertEqual(output['tracks'][-1]['segments'], [])

    def test_audio_end_is_clamped_without_shifting_or_shortening_video(self):
        fixture = frame_fixture.DraftFrameAlignmentTests()
        fixture.setUp()
        template = fixture.template
        template['duration'] = 6_000_000
        for track in template['tracks']:
            segment = track['segments'][0]
            segment['target_timerange']['duration'] = 6_000_000
            segment['source_timerange']['duration'] = 6_000_000
        preview = {'tracks': [{'id': 'pv1', 'name': 'test', 'clips': [
            dict(track='scenes', start=1, end=5.9),
            dict(track='scenes', start=5.9, end=6),
            dict(track='voice', src='sp0', sub='player', label='对白',
                 start=5, end=5.5, rms_dbfs=-60),
        ]}]}
        with tempfile.TemporaryDirectory() as directory:
            audio_path = Path(directory) / 'short.wav'
            with wave.open(str(audio_path), 'wb') as stream:
                stream.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                stream.writeframes(b'\0\0' * 93776)  # 5.861 seconds
            specs = [dict(role=role, name=role, path=str(audio_path), volume=.75)
                     for role in ('game', 'player')]
            for crop in (False, True):
                for threshold in (None, -45):
                    with self.subTest(crop=crop, threshold=threshold):
                        output, report = build_content(template, preview, cut_outside=crop,
                            audio_pre_ms=0, audio_post_ms=0,
                            audio_tracks=specs, low_volume_threshold=threshold)
                        self.assertEqual(output['duration'], 5_000_000 if crop else 6_000_000)
                        self.assertEqual(report['dialogue_count'], 1)
                        offset = 1_000_000 if crop else 0
                        for role, track in zip(('game', 'player'), output['tracks'][-2:]):
                            self.assertTrue(track['segments'])
                            for segment in track['segments']:
                                source, target = segment['source_timerange'], segment['target_timerange']
                                self.assertLessEqual(source['start'] + source['duration'], 5_861_000)
                                self.assertEqual(source['duration'], target['duration'])
                                self.assertEqual(target['start'], source['start'] - offset)
                            last = track['segments'][-1]['target_timerange']
                            expected_end = 5_500_000 if role == 'player' else 5_861_000
                            self.assertEqual(last['start'] + last['duration'], expected_end - offset)


if __name__ == '__main__':
    unittest.main()
