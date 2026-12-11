"""Sub-frame preview fragments must not abort draft generation."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

from pipeline.build_jianying import build_content, clip_range


class DraftFrameAlignmentTests(unittest.TestCase):
    def setUp(self):
        duration = 15010_000_000
        self.template = {
            'fps': 30, 'duration': duration,
            'materials': {
                'videos': [{'id': 'main', 'path': 'source.mp4'},
                           {'id': 'left', 'path': 'left.gif'},
                           {'id': 'right', 'path': 'right.gif'}],
                'texts': [{'id': 'text', 'content': json.dumps(
                    {'text': 'template', 'styles': [{'range': [0, 8]}]})}]},
            'tracks': [
                {'type': kind, 'segments': [{
                    'id': material, 'material_id': material,
                    'target_timerange': {'start': 0, 'duration': duration},
                    'source_timerange': {'start': 0, 'duration': duration},
                    'clip': {}}]}
                for kind, material in [('video', 'main'), ('video', 'left'),
                                       ('video', 'right'), ('text', 'text')]]}
        self.tiny_scene = {'src': 'sc612', 'track': 'scenes',
                           'start': 15008.192, 'end': 15008.2}
        self.tiny_voice = dict(self.tiny_scene, src='sp1', track='voice', label='短句')
        self.preview = {'tracks': [{'id': 'test', 'name': 'test', 'clips': [
            {'track': 'scenes', 'start': 15007, 'end': 15008.192},
            self.tiny_scene,
            {'track': 'scenes', 'start': 15008.2, 'end': 15009},
            {'src': 'sp0', 'track': 'voice', 'start': 15007.5,
             'end': 15008.5, 'label': '跨越边界的对白'},
            self.tiny_voice]}]}

    def test_collapsed_fragments_do_not_break_crop_or_full_timeline(self):
        before = deepcopy(self.preview)
        for crop in (False, True):
            with self.subTest(crop=crop):
                out, report = build_content(self.template, self.preview, cut_outside=crop)
                self.assertEqual(out['duration'], 2_000_000 if crop else self.template['duration'])
                self.assertEqual(report['skipped_frame_clips'], [self.tiny_scene, self.tiny_voice])
                self.assertEqual(report['dialogue_count'], 1)
                self.assertEqual(len(report['dialogues'][0]['subtitle_segment_ids']), 2)
                cursor = 0
                for segment in out['tracks'][0]['segments']:
                    time = segment['target_timerange']
                    self.assertEqual(time['start'], cursor)
                    self.assertGreater(time['duration'], 0)
                    cursor += time['duration']
                self.assertEqual(cursor, out['duration'])
                for track in out['tracks']:
                    for segment in track['segments']:
                        self.assertGreater(segment['target_timerange']['duration'], 0)
                self.assertEqual(sum(s['target_timerange']['duration']
                                     for s in out['tracks'][3]['segments']), 1_000_000)
        self.assertEqual(self.preview, before)

    def test_no_retained_frames_cannot_create_empty_cropped_draft(self):
        self.preview['tracks'][0]['clips'] = [self.tiny_scene]
        with self.assertRaisesRegex(ValueError, '没有可保留的画面'):
            build_content(self.template, self.preview, cut_outside=True, allow_empty_voice=True)

    def test_custom_play_order_also_orders_dialogue_overlays(self):
        self.preview['tracks'][0].update(play_order=['sc2','sc1'],clips=[
            {'track':'scenes','src':'sc1','start':10,'end':12},
            {'track':'scenes','src':'sc2','start':20,'end':22},
            {'track':'voice','src':'sp0','start':10.5,'end':11,'label':'first in source'},
            {'track':'voice','src':'sp1','start':20.5,'end':21,'label':'first in preview'}])
        out, report = build_content(self.template,self.preview,cut_outside=True)
        self.assertEqual([s['source_timerange']['start'] for s in out['tracks'][0]['segments']],
                         [20_000_000,10_000_000])
        self.assertEqual([s['target_timerange']['start'] for s in out['tracks'][3]['segments']],
                         [500_000,2_500_000])
        self.assertEqual(report['dialogue_count'],2)

    def test_invalid_intervals_still_fail(self):
        for start, end in [(-.01, .001), (2, 1), (1, 1),
                           (15010, 15010.001), (float('nan'), 1)]:
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                clip_range({'start': start, 'end': end}, 30,
                           self.template['duration'], allow_empty=True)

    def test_audio_sync_maps_reordered_scenes_and_player_cuts(self):
        self.preview['tracks'][0].update(play_order=['sc2', 'sc1'], clips=[
            {'track': 'scenes', 'src': 'sc1', 'start': 0, 'end': 2},
            {'track': 'scenes', 'src': 'sc2', 'start': 4, 'end': 6},
            {'track': 'voice', 'src': 'sp0', 'start': .2, 'end': .6, 'label': '台词'},
        ])
        self.preview['audio_sync_ranges'] = [
            {'start': 0, 'end': 1.5, 'offset_ms': 500},
            {'start': 4, 'end': 5.5, 'offset_ms': -500},
        ]
        with TemporaryDirectory() as folder:
            audio = Path(folder) / 'test.wav'
            with wave.open(str(audio), 'wb') as stream:
                stream.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
                stream.writeframes(bytes(5 * 8000 * 2))
            out, report = build_content(self.template, self.preview, cut_outside=True,
                audio_tracks=[{'role': role, 'path': audio} for role in ('game', 'player')],
                audio_pre_ms=0, audio_post_ms=0)

        def timing(track):
            return [(s['source_timerange']['start'], s['target_timerange']['start'],
                     s['target_timerange']['duration']) for s in track['segments']]

        self.assertEqual(timing(out['tracks'][0]), [(4_000_000, 0, 2_000_000), (0, 2_000_000, 2_000_000)])
        self.assertEqual(timing(out['tracks'][-2]), [(4_500_000, 0, 500_000),
                         (0, 2_500_000, 1_000_000), (1_500_000, 3_500_000, 500_000)])
        self.assertEqual(timing(out['tracks'][-1]), [(200_000, 2_700_000, 400_000)])
        self.assertEqual(report['audio_sync_ranges'], self.preview['audio_sync_ranges'])

    def test_short_interval_crossing_a_frame_boundary_is_retained(self):
        self.assertEqual(clip_range({'start': .016, 'end': .018}, 30,
                                    self.template['duration'], allow_empty=True),
                         (0, 33333))

    def test_offset_points_keep_audio_subtitles_and_avatars_together_after_reordering(self):
        self.preview['tracks'][0].update(play_order=['sc2', 'sc1'], clips=[
            {'track': 'scenes', 'src': 'sc1', 'start': 0, 'end': 2},
            {'track': 'scenes', 'src': 'sc2', 'start': 4, 'end': 6},
            {'track': 'voice', 'src': 'sp0', 'start': .2, 'end': .6, 'label': '第一句'},
            {'track': 'voice', 'src': 'sp1', 'start': 4.4, 'end': 4.8, 'label': '第二句'},
        ])
        self.preview['audio_sync_points'] = [
            {'time_ms': 0, 'delta_ms': 301},
            {'time_ms': 4000, 'delta_ms': -501},
        ]
        avatar = SimpleNamespace(material_id='avatar', export_json=lambda: {'id': 'avatar'})
        with TemporaryDirectory() as folder:
            audio = Path(folder) / 'test.wav'
            with wave.open(str(audio), 'wb') as stream:
                stream.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
                stream.writeframes(bytes(6 * 8000 * 2))
            with patch('pipeline.build_jianying.match_emotion_asset', return_value='avatar.png'), \
                    patch('pyJianYingDraft.VideoMaterial', return_value=avatar):
                out, report = build_content(self.template, self.preview, cut_outside=True,
                    audio_tracks=[{'role': role, 'path': audio} for role in ('game', 'player')],
                    audio_pre_ms=0, audio_post_ms=0)

        expected = [(200_000, 400_000), (2_501_000, 400_000)]
        for track in (out['tracks'][1], out['tracks'][2], out['tracks'][3], out['tracks'][-1]):
            self.assertEqual([(s['target_timerange']['start'], s['target_timerange']['duration'])
                              for s in track['segments']], expected)
        self.assertEqual(report['audio_sync_points'], self.preview['audio_sync_points'])


if __name__ == '__main__':
    unittest.main()
