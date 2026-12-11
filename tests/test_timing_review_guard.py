"""Unaligned localization windows cannot become exportable dialogue."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from pipeline.build_jianying import build_content, load_preview_for_draft
from pipeline.preview import validate_preview_tracks
from pipeline.speech_timing import needs_timing_review, validate_dialogue_timing
from tests.test_draft_frame_alignment import DraftFrameAlignmentTests


class TimingReviewGuardTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(start=1381.66, end=1410.805, text='她知道', speaker='player2',
                        timing=dict(status='review', reasons=['invalid_segment_bounds', 'missing_words'],
                                    words=[], source_segment=[1384.86, 1384.86],
                                    review_range=[1381.66, 1410.805]))
        self.clip = dict(src='sp0', track='voice', sub='player2', start=1381.66,
                         end=1410.805, label='她知道')

    def test_legacy_source_guard_does_not_depend_on_preview_text(self):
        self.clip['label'] = '她晓得'
        with self.assertRaisesRegex(ValueError, '定位试听范围 00:23:01.660–00:23:30.805'):
            validate_dialogue_timing(self.clip, self.row)
        self.assertTrue(needs_timing_review(self.row))

    def test_trim_alone_is_not_audition_confirmation(self):
        self.clip.update(start=1384.7, end=1385.3)
        with self.assertRaises(ValueError):
            validate_dialogue_timing(self.clip, self.row)
        self.clip['timing_confirmation'] = dict(start=1384.7, end=1385.3)
        validate_dialogue_timing(self.clip, self.row)
        self.clip['end'] += .1
        with self.assertRaises(ValueError):
            validate_dialogue_timing(self.clip, self.row)

    def test_uncertain_probability_does_not_invalidate_real_word_bounds(self):
        row = dict(timing=dict(status='review', reasons=['low_word_probability'],
                               words=[dict(start=1, end=2)]))
        self.assertFalse(needs_timing_review(row))

    def test_saved_legacy_preview_recovers_source_metadata_before_export(self):
        preview = dict(schema_version=1, video='source.mkv', tracks=[dict(
            id='pvtest', name='测试', clips=[dict(src='sc1', track='scenes', sub='gameplay',
                                                start=1380, end=1412), deepcopy(self.clip)])])
        before = deepcopy(preview)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / 'result').mkdir()
            (folder / 'result/speech.json').write_text(json.dumps(dict(video='source.mkv', speech=[self.row])), encoding='utf-8')
            path = folder / 'preview_tracks.json'
            path.write_text(json.dumps(preview), encoding='utf-8')
            loaded = load_preview_for_draft(path)
            fixture = DraftFrameAlignmentTests()
            fixture.setUp()
            for crop in (False, True):
                with self.assertRaisesRegex(ValueError, '对白时间待复核'):
                    build_content(fixture.template, loaded, cut_outside=crop,
                                  skip_unreliable_dialogue=False)
            self.assertEqual(json.loads(path.read_text()), before)
        # Reading remains possible so the user can repair old previews.
        validate_preview_tracks(preview)
        validate_preview_tracks(preview, [self.row])

    def test_unselected_npc_or_player_does_not_block_selected_player_export(self):
        fixture = DraftFrameAlignmentTests()
        fixture.setUp()
        for sub in ('npc', 'player2'):
            uncertain = dict(self.clip, sub=sub, timing=deepcopy(self.row['timing']))
            if sub != 'npc':
                uncertain['player_id'] = 2
            preview = dict(tracks=[dict(id='pvtest', name='测试', clips=[
                dict(src='sc1', track='scenes', sub='gameplay', start=1380, end=1412),
                uncertain,
                dict(src='sp1', track='voice', sub='player1', player_id=1,
                     start=1382, end=1383, label='实际导出的玩家对白')])])
            before = deepcopy(preview)
            for crop in (False, True):
                with self.subTest(sub=sub, crop=crop):
                    _, report = build_content(fixture.template, preview,
                                              cut_outside=crop, selected_people={'player:1'})
                    self.assertEqual(report['dialogue_count'], 1)
                    self.assertEqual(report['dialogues'][0]['text'], '实际导出的玩家对白')
            self.assertEqual(preview, before)

    def test_explicit_npc_subtitle_still_requires_valid_time(self):
        fixture = DraftFrameAlignmentTests()
        fixture.setUp()
        preview = dict(tracks=[dict(id='pvtest', name='测试', clips=[
            dict(track='scenes', start=1380, end=1412),
            dict(self.clip, sub='npc', timing=deepcopy(self.row['timing']))])])
        with self.assertRaisesRegex(ValueError, '对白时间待复核'):
            build_content(fixture.template, preview, selected_people={'unassigned:npc'},
                          skip_unreliable_dialogue=False)

    def test_npc_reference_can_be_saved_without_faking_timing_confirmation(self):
        preview = dict(schema_version=1, tracks=[dict(id='pvtest', name='测试',
                       clips=[dict(self.clip, sub='npc')])])
        validate_preview_tracks(preview, [dict(self.row, speaker='npc')])

    def test_default_skips_invalid_voice_but_keeps_video_and_other_dialogue(self):
        fixture = DraftFrameAlignmentTests()
        fixture.setUp()
        bad = dict(self.clip, player_id=1, timing=deepcopy(self.row['timing']))
        good = dict(src='sp1', track='voice', sub='player2', player_id=1,
                    start=1382, end=1383, label='正常对白')
        preview = dict(tracks=[dict(id='pvtest', name='测试', clips=[
            dict(track='scenes', start=1380, end=1412), bad, good])])
        before = deepcopy(preview)
        for crop in (False, True):
            with self.subTest(crop=crop):
                out, report = build_content(fixture.template, preview, cut_outside=crop)
                self.assertEqual(report['dialogue_count'], 1)
                self.assertEqual(report['dialogues'][0]['text'], '正常对白')
                self.assertEqual(report['skipped_timing_dialogues'][0]['src'], 'sp0')
                self.assertEqual(out['duration'], 32_000_000 if crop else fixture.template['duration'])
        self.assertEqual(preview, before)
        # Once repaired and confirmed, the skip condition is no longer true.
        bad.update(start=1384.7, end=1385.3,
                   timing_confirmation=dict(start=1384.7, end=1385.3))
        _, report = build_content(fixture.template, preview)
        self.assertEqual(report['dialogue_count'], 2)
        self.assertEqual(report['skipped_timing_dialogues'], [])

    def test_all_invalid_dialogue_still_produces_video_without_fake_subtitles(self):
        fixture = DraftFrameAlignmentTests()
        fixture.setUp()
        preview = dict(tracks=[dict(id='pvtest', name='测试', clips=[
            dict(track='scenes', start=1380, end=1412),
            dict(self.clip, timing=deepcopy(self.row['timing']))])])
        out, report = build_content(fixture.template, preview, cut_outside=True)
        self.assertEqual(out['duration'], 32_000_000)
        self.assertEqual(report['dialogue_count'], 0)
        self.assertEqual(len(report['skipped_timing_dialogues']), 1)


if __name__ == '__main__':
    unittest.main()
