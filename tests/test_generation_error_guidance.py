"""Draft generation packs overlapping lines and explains actionable failures."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from pipeline.build_jianying import build_content
from pipeline.jianying_gui import DraftGenerator, generation_error_guidance
from tests import test_draft_frame_alignment as frame_fixture


class GenerationErrorGuidanceTests(unittest.TestCase):
    def test_overlapping_dialogue_exports_both_lines_and_reuses_tracks(self):
        fixture = frame_fixture.DraftFrameAlignmentTests()
        fixture.setUp()
        preview = {'tracks': [{'id': 'test', 'name': '11-09-2 测试', 'clips': [
            dict(track='scenes', start=1380, end=1412),
            dict(track='voice', sub='player', player_id=1, start=1381,
                 end=1390, label='她知道'),
            dict(track='voice', sub='player', player_id=2, start=1382,
                 end=1384, label='她怎么还有精力防你呢'),
            dict(track='voice', sub='player', player_id=2, start=1384,
                 end=1388, label='接着说'),
        ]}]}
        before = deepcopy(preview)
        with TemporaryDirectory() as directory:
            Image.new('RGBA', (32, 32), 'red').save(Path(directory) / 'playing.png')
            for crop in (False, True):
                with self.subTest(crop=crop):
                    out, report = build_content(fixture.template, preview, cut_outside=crop,
                        emotion_dirs={person: directory for person in ('player:1', 'player:2')},
                        speaker_positions={person: ['left'] for person in ('player:1', 'player:2')})
                    self.assertEqual(report['dialogue_count'], 3)
                    self.assertEqual(len([track for track in out['tracks'] if track['type'] == 'text']), 2)
                    by_id = {segment['id']: (track_index, segment)
                             for track_index, track in enumerate(out['tracks'])
                             for segment in track['segments']}
                    offset = 1380 if crop else 0
                    for field in ('subtitle_segment_ids', 'expression_segment_ids'):
                        lanes = []
                        for timing, row in zip(((1381, 1390), (1382, 1384), (1384, 1388)),
                                               report['dialogues']):
                            start, end = timing
                            segment_id, = row[field]
                            lane, segment = by_id[segment_id]
                            lanes.append(lane)
                            self.assertEqual(segment['target_timerange'],
                                             {'start': (start - offset) * 1_000_000,
                                              'duration': (end - start) * 1_000_000})
                        self.assertNotEqual(lanes[0], lanes[1])
                        self.assertEqual(lanes[1], lanes[2])
        self.assertEqual(preview, before)

    def test_common_english_failures_become_chinese_steps(self):
        for error, action in (
            ('Select exactly one preview track with --track-id', '草稿使用预览'),
            ('Clip outside draft timeline: {}', '主视频素材'),
            ('Preview must contain scenes and player dialogue', '加入场景'),
            ('Missing dialogue text: {}', '补全'),
        ):
            with self.subTest(error=error):
                result = generation_error_guidance(ValueError(error))
                self.assertIn(action, result)
                self.assertNotIn(error, result)
        self.assertIn('重新选择', generation_error_guidance(FileNotFoundError('missing.wav')))
        self.assertIn('技术信息', generation_error_guidance(RuntimeError('unknown error')))

    def test_failure_popup_and_copyable_log_show_instructions(self):
        app = object.__new__(DraftGenerator)
        app.status = SimpleNamespace(set=Mock())
        app.generate_button = SimpleNamespace(configure=Mock())
        app.save_button = SimpleNamespace(configure=Mock())
        app.log = SimpleNamespace(delete=Mock(), insert=Mock())
        app.pending = app.pending_report = {'old': True}
        app.generating = True
        error = ValueError('Missing dialogue text: {}')
        with patch('pipeline.jianying_gui.messagebox.showerror') as show:
            app._finish_generation(None, error)
        self.assertFalse(app.generating)
        self.assertIsNone(app.pending)
        self.assertIsNone(app.pending_report)
        app.generate_button.configure.assert_called_once_with(state='normal')
        self.assertIn('操作指引', show.call_args.args[0])
        self.assertIn('保存预览轨', show.call_args.args[1])
        log = app.log.insert.call_args.args[1]
        self.assertIn('补全该对白文字', log)
        self.assertIn(str(error), log)


if __name__ == '__main__':
    unittest.main()
