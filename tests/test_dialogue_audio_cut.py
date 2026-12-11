"""Microphone retention follows either padded dialogue or the video scenes."""
import tempfile
import unittest
import wave
from copy import deepcopy
from pathlib import Path

from pipeline.build_jianying import build_content, frame_us
from tests import test_draft_frame_alignment as frame_fixture


class DialogueAudioCutTests(unittest.TestCase):
    def setUp(self):
        fixture = frame_fixture.DraftFrameAlignmentTests()
        fixture.setUp()
        self.template = fixture.template
        self.template['duration'] = 6_000_000
        for track in self.template['tracks']:
            for field in ('source_timerange', 'target_timerange'):
                track['segments'][0][field]['duration'] = 6_000_000
        self.preview = {'tracks': [{'id': 'pv1', 'name': 'test', 'clips': [
            dict(track='scenes', start=1, end=3), dict(track='scenes', start=4, end=6),
            *[dict(track='voice', src=f'sp{i}', sub='player', label='对白',
                   start=a, end=b, rms_dbfs=-60)
              for i, (a, b) in enumerate([(1.4, 1.8), (2, 2.4), (4.1, 5.9)])]]}]}
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / 'mic.wav'
        with wave.open(str(path), 'wb') as audio:
            audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
            audio.writeframes(b'\0\0' * 96000)
        self.specs = [dict(role=role, path=str(path), volume=1) for role in ('game', 'player')]

    def build(self, **options):
        return build_content(self.template, deepcopy(self.preview), audio_tracks=self.specs,
                             cut_outside=True, **options)

    def test_default_padding_merges_overlap_clamps_scenes_and_keeps_subtitles(self):
        out, report = self.build()
        no_pad, _ = self.build(audio_pre_ms=0, audio_post_ms=0)
        pieces = [s['source_timerange'] for s in out['tracks'][-1]['segments']]
        self.assertEqual(pieces, [dict(start=frame_us(1.25, 30),
            duration=frame_us(2.65, 30)-frame_us(1.25, 30)), dict(start=4_000_000, duration=2_000_000)])
        self.assertEqual(report['audio_pre_ms'], 150)
        self.assertEqual(report['audio_post_ms'], 250)
        # Padding never changes subtitle times or game audio.
        for index in (3, 4):
            self.assertEqual([s['target_timerange'] for s in out['tracks'][index]['segments']],
                             [s['target_timerange'] for s in no_pad['tracks'][index]['segments']])

    def test_unchecked_preserves_scene_audio_including_quiet_and_empty_dialogue(self):
        for empty in (False, True):
            if empty:
                self.preview['tracks'][0]['clips'] = self.preview['tracks'][0]['clips'][:2]
            out, report = self.build(cut_dialogue_audio=False, low_volume_threshold=-45,
                                     allow_empty_voice=empty)
            game, mic = out['tracks'][-2:]
            self.assertEqual([s['source_timerange'] for s in mic['segments']],
                             [s['source_timerange'] for s in game['segments']])
            self.assertTrue(all(s.get('visible', True) for s in mic['segments']))
            self.assertEqual(sum(s['target_timerange']['duration'] for s in mic['segments']), 4_000_000)
            self.assertFalse(report['cut_dialogue_audio'])

    def test_invalid_padding_rejected(self):
        for value in (-1, float('nan'), float('inf'), 10001):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.build(audio_pre_ms=value)


if __name__ == '__main__':
    unittest.main()
