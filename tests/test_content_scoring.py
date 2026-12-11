import copy
import unittest
from pipeline.content_scoring import score_intervals, validate_scoring, union_ranges


class ContentScoringTests(unittest.TestCase):
    def quality_fixture(self,speech,units,ranges=None):
        return score_intervals(ranges or [[0,100]],[dict(idx=1,start=0,end=100,category='gameplay')],
            [dict(start=0,end=100,type='combat')],speech,narrative_annotations=[],dialogue_units=units)

    def test_quality_penalizes_long_repetition_and_weights_by_cost(self):
        speech=[dict(start=0,end=8,text='解释',speaker='player'),dict(start=10,end=55,text='另一段解释',speaker='player')]
        units=[dict(id='a',speech_sources=['sp0'],kept_intervals=[[0,8]],useful_intervals=[[0,8]],contribution=8,completeness=1,ref='speech/0',reason='new explanation'),
               dict(id='b',speech_sources=['sp1'],kept_intervals=[[10,55]],useful_intervals=[[10,20]],contribution=8,completeness=1,ref='speech/1',reason='same value, more redundant time')]
        result=self.quality_fixture(speech,units)
        self.assertEqual(result['dialogue']['units'][0]['score'],8)
        self.assertAlmostEqual(result['dialogue']['units'][1]['score'],8*10/45)
        self.assertAlmostEqual(result['dialogue']['score'],144/53)
        self.assertEqual(result['model_id'],'game-content-v3')
        validate_scoring(result)
        units[1]['contribution']=0
        self.assertAlmostEqual(self.quality_fixture(speech,units)['dialogue']['score'],64/53)

    def test_quality_unknown_is_not_silently_invalid(self):
        speech=[dict(start=0,end=8,text='含混',speaker='player')]
        result=self.quality_fixture(speech,[])
        self.assertEqual(result['dialogue']['score'],0)
        self.assertEqual(result['dialogue']['upper_score'],10)
        self.assertEqual(result['dialogue']['retained_seconds'],8)
        self.assertEqual(result['dialogue']['pending_count'],1)
        self.assertAlmostEqual(result['total_upper']-result['total'],2.1)

    def test_quality_rejects_double_count_and_useful_time_outside_cost(self):
        speech=[dict(start=0,end=8,text='完整',speaker='player')]
        u=dict(id='a',speech_sources=['sp0'],kept_intervals=[[0,8]],useful_intervals=[[0,8]],contribution=8,completeness=1,ref='speech/0',reason='complete')
        with self.assertRaises(ValueError):self.quality_fixture(speech,[u,dict(u,id='b')])
        with self.assertRaises(ValueError):self.quality_fixture(speech,[dict(u,useful_intervals=[[0,9]])])
        result=self.quality_fixture(speech,[u],ranges=[[1,8]])
        self.assertEqual(result['dialogue']['units'][0]['completeness'],0)
        self.assertEqual(result['dialogue']['score'],0)

    def test_key_npc_dialogue_outranks_ordinary_combat_without_player_lines(self):
        def score(cat,sound,role):
            return score_intervals([[0,10]],[dict(idx=1,start=0,end=10,category=cat)],
                [dict(start=0,end=10,type=sound)],[],dialogue_units=[],narrative_annotations=[dict(start=0,end=10,role=role,complete=True,ref='checked-media',reason='verified content')])
        ordinary=score('gameplay','combat','ordinary_exchange')
        dialogue=score('cutscene','speech','key_boss_dialogue')
        self.assertEqual(dialogue['dialogue']['score'],0)
        self.assertAlmostEqual(ordinary['total'],3.75)
        self.assertAlmostEqual(dialogue['total'],6.15)
        self.assertGreater(dialogue['total'],ordinary['total'])
        validate_scoring(dialogue)

    def test_narrative_does_not_stack_or_reward_duplicate_intervals(self):
        rows=[dict(start=0,end=10,role='boss_intro',complete=True,ref='frame',reason='intro'),
              dict(start=0,end=10,role='key_plot',complete=True,ref='dialogue',reason='plot')]
        result=score_intervals([[0,10],[2,8]],[dict(idx=1,start=0,end=10,category='cutscene')],[],[],dialogue_units=[],narrative_annotations=rows)
        self.assertEqual(result['narrative']['score'],10)
        self.assertEqual(result['duration'],10)

    def test_incomplete_required_dialogue_is_downgraded(self):
        rows=[dict(start=0,end=10,role='key_boss_dialogue',complete=True,requires_full_unit=True,required_intervals=[[1,9]],ref='dialogue',reason='full exchange required')]
        result=score_intervals([[2,8]],[dict(idx=1,start=0,end=10,category='cutscene')],[],[],dialogue_units=[],narrative_annotations=rows)
        self.assertEqual(result['narrative']['score'],4)
        self.assertNotIn('value',rows[0])
        rows[0]['complete']=False;rows[0].pop('requires_full_unit')
        with self.assertRaises(ValueError):score_intervals([[0,10]],[],[],[],dialogue_units=[],narrative_annotations=rows)

    def test_boss_bonuses_require_retained_evidence_and_apply_once_per_category(self):
        def annotation(start, end, role, bonus):
            return dict(start=start, end=end, role=role, bonus=bonus, complete=True,
                        requires_full_unit=True, required_intervals=[[start,end]],
                        ref=f'checked-video:{start}-{end}', reason='verified action or result')

        exchange = annotation(2, 6, 'boss_exchange', 'meaningful_boss_exchange')
        first_win = annotation(6, 7, 'meaningful_outcome', 'confirmed_boss_victory')
        second_win = annotation(8, 9, 'meaningful_outcome', 'confirmed_boss_victory')
        rows = [exchange, first_win, first_win, second_win]
        score = score_intervals([[0,10]],[],[],[],dialogue_units=[],narrative_annotations=rows)
        narrative = score['narrative']
        self.assertAlmostEqual(narrative['bonus_score'], 2.25)
        self.assertEqual(len(narrative['bonuses']['confirmed_boss_victory']['evidence']), 2)
        self.assertAlmostEqual(narrative['score'], narrative['base_score'] + 2.25)
        validate_scoring(score)
        clipped = score_intervals([[2,6.5]],[],[],[],dialogue_units=[],narrative_annotations=rows)
        self.assertAlmostEqual(clipped['narrative']['bonus_score'], .75)
        self.assertNotIn('confirmed_boss_victory', clipped['narrative']['bonuses'])
        with self.assertRaises(ValueError):
            score_intervals([[0,10]],[],[],[],dialogue_units=[],
                            narrative_annotations=[dict(first_win, required_intervals=[])])
        high_base = dict(start=0,end=10,role='key_plot',complete=True,ref='video',reason='plot')
        capped = score_intervals([[0,10]],[],[],[],dialogue_units=[],
                                 narrative_annotations=[*rows, high_base])
        self.assertAlmostEqual(capped['narrative']['score'], 10)
        self.assertAlmostEqual(capped['narrative']['bonus_score'], 0)

    def test_unreviewed_prior_and_missing_narrative_remain_provisional(self):
        result=score_intervals([[0,10]],[dict(idx=1,start=0,end=10,category='gameplay')],[dict(start=0,end=10,type='combat')],[],dialogue_units=[],narrative_annotations=[dict(start=0,end=5,role='ordinary_exchange',complete=True,ref='scene',reason='coarse category prior',basis='category_prior')])
        self.assertEqual(result['narrative']['coverage'],.5)
        self.assertEqual(result['narrative']['reviewed_share'],0)
        self.assertEqual(result['status'],'provisional')

    def test_discontinuous_union_and_full_denominator(self):
        scenes=[dict(idx=1,start=0,end=5,category='gameplay'),dict(idx=2,start=10,end=20,category='cutscene')]
        score=score_intervals([[0,10],[5,10],[15,20]],scenes,[dict(start=0,end=20,type='combat')],[],narrative_annotations=[],dialogue_units=[])
        self.assertEqual(score['duration'],15)
        self.assertAlmostEqual(score['scene']['score'],(2.5+3.5)/15*10)
        self.assertAlmostEqual(score['scene']['coverage'],2/3)
        self.assertEqual(score['status'],'provisional')
        validate_scoring(score)

    def test_more_dialogue_does_not_create_count_bonus_and_npc_is_excluded(self):
        speech=[dict(start=i,end=i+.5,text='ordinary exchange',speaker='player') for i in range(18)]
        speech.append(dict(start=18,end=19,text='NPC',speaker='npc'))
        units=[dict(id=str(i),speech_sources=[f'sp{i}'],kept_intervals=[[i,i+.5]],useful_intervals=[[i,i+.5]],contribution=3,completeness=1,ref=f'speech/{i}',reason='ordinary exchange') for i in range(18)]
        score=self.quality_fixture(speech,units)
        self.assertEqual(score['dialogue']['score'],3)
        self.assertEqual(score['dialogue']['unit_count'],18)
        validate_scoring(score)

    def test_required_v3_inputs_cannot_silently_fall_back(self):
        for kwargs in ({}, {'narrative_annotations': []}, {'dialogue_units': []}):
            with self.assertRaises(TypeError):
                score_intervals([[0,10]],[],[],[],**kwargs)
        for kwargs in ({'narrative_annotations': None, 'dialogue_units': []}, {'narrative_annotations': [], 'dialogue_units': None}):
            with self.assertRaises(ValueError):
                score_intervals([[0,10]],[],[],[],**kwargs)
        score=score_intervals([[0,10]],[],[],[],narrative_annotations=[],dialogue_units=[])
        self.assertEqual(score['model_id'],'game-content-v3')
        self.assertEqual(score['status'],'provisional')
        for old in ('game-content-v1','game-content-v2'):
            with self.assertRaises(ValueError):validate_scoring(dict(score,model_id=old))

    def test_override_does_not_mutate_source(self):
        scenes=[dict(idx=1,start=0,end=10,category='death')];before=copy.deepcopy(scenes)
        score=score_intervals([[0,10]],scenes,[],[],narrative_annotations=[],dialogue_units=[],scene_overrides=[dict(start=0,end=10,category='unknown',ref='verified-frame')])
        self.assertEqual(scenes,before)
        self.assertAlmostEqual(score['scene']['score'],1)

    def test_current_scoring_is_bounded_to_ten(self):
        speech=[dict(start=0,end=10,text='unique expression',speaker='player')]
        units=[dict(id='a',speech_sources=['sp0'],kept_intervals=[[0,10]],useful_intervals=[[0,10]],contribution=10,completeness=1,ref='speech/0',reason='indispensable expression')]
        score=score_intervals([[0,10]],[dict(idx=1,start=0,end=10,category='death')],[dict(start=0,end=10,type='combat')],speech,narrative_annotations=[dict(start=0,end=10,role='key_plot',complete=True,ref='checked-media',reason='key plot')],dialogue_units=units)
        self.assertAlmostEqual(score['total'],10.)
        validate_scoring(score)
        score['total']-=1
        with self.assertRaises(ValueError):validate_scoring(score)

    def test_invalid_and_empty_intervals(self):
        for ranges in [[[1,0]],[[-1,2]],[[0,float('inf')]]]:
            with self.assertRaises(ValueError):union_ranges(ranges)
        with self.assertRaises(ValueError):score_intervals([],[],[],[],narrative_annotations=[],dialogue_units=[])


if __name__=='__main__':unittest.main()
