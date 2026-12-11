import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import torch

from pipeline.config import make_config
from pipeline import phase3
from pipeline.content_scoring import score_intervals


class SoundZoneWindowTests(unittest.TestCase):
    def test_long_zone_is_bounded_with_exact_coverage(self):
        rows = phase3.split_sound_zones([(4043., 4307., 'combat', .3)])
        self.assertEqual(len(rows), 88)
        self.assertEqual(rows[0][:2], (4043., 4046.))
        self.assertEqual(rows[-1][:2], (4304., 4307.))
        self.assertEqual(sum(b-a for a,b,_,_ in rows), 264.)
        self.assertTrue(all(left[1] == right[0] for left,right in zip(rows, rows[1:])))

    def test_short_tail_and_gaps_are_preserved(self):
        rows = phase3.split_sound_zones([(1.25, 8.5, 'combat', .1), (10.,11.,'silence',0.)])
        self.assertEqual([(a,b) for a,b,_,_ in rows], [(1.25,4.25),(4.25,7.25),(7.25,8.5),(10.,11.)])
        for value in (0, -1, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                phase3.split_sound_zones([], value)

    def test_transient_cannot_label_next_window_via_fft(self):
        model = Mock()
        model.config.id2label = {0:'Speech', 1:'Explosion', 2:'Music', 3:'Crow'}
        # First short window has an effect; subsequent windows contain bird calls.
        model.side_effect = [Mock(logits=torch.tensor([[-8., 2., -8., -8.]])),
                             Mock(logits=torch.tensor([[-8., -8., -8., 2.]])),
                             Mock(logits=torch.tensor([[-8., -8., -8., 2.]]))]
        fe = Mock(return_value={})
        cfg = make_config('test.mkv')['phase3']['ast']
        cfg['device'] = 'cpu'
        cfg['batch_size'] = 1
        zones = phase3.split_sound_zones([(0.,9.,'combat',.1)])
        with patch.object(phase3,'load_ast',return_value=(model,fe,torch)):
            result = phase3.ast_classify(np.ones(9*16000,dtype=np.float32),16000,zones,cfg)
        self.assertEqual([result[i]['type'] for i in range(3)], ['combat','ambience','ambience'])
        self.assertEqual(model.call_count, 3)
        self.assertEqual(result[1]['raw'],'Crow')
        self.assertLess(result[1]['category_confidences']['combat'], .15)

    def test_one_long_task_retains_chunks_and_scores_only_their_duration(self):
        model = Mock()
        model.config.id2label = {0:'Speech', 1:'Explosion', 2:'Music', 3:'Crow'}
        model.side_effect = [Mock(logits=torch.tensor([[-8.,2.,-8.,-8.]])),
                             Mock(logits=torch.tensor([[-8.,-8.,-8.,2.]])),
                             Mock(logits=torch.tensor([[-8.,-8.,-8.,2.]]))]
        cfg = make_config('test.mkv')['phase3']['ast']
        cfg['device'] = 'cpu'
        cfg['batch_size'] = 1
        inputs = [(0.,9.,'combat',.1)]
        with patch.object(phase3,'load_ast',return_value=(model,Mock(return_value={}),torch)):
            result = phase3.ast_classify(np.ones(9*16000,dtype=np.float32),16000,inputs,cfg)
        self.assertNotIn('type', result[0])
        self.assertEqual(len(result[0]['chunks']),3)
        tasks,zones = phase3.assemble_sound_tasks(inputs,result)
        self.assertEqual(len(tasks),1)
        self.assertNotIn('type', tasks[0])
        self.assertEqual(tasks[0]['zone_indices'],[0,1,2])
        self.assertEqual(tasks[0]['summary']['category_seconds'],dict(combat=3.,ambience=6.))
        self.assertEqual([z['start'] for z in zones],[0.,3.,6.])
        self.assertTrue(all('category_confidences' in z and 'ast_top' in z for z in zones))
        scored = score_intervals([[0,9]],[],zones,[],narrative_annotations=[],dialogue_units=[])
        self.assertAlmostEqual(scored['sound']['score'],(3*10+6*2)/9)
        clipped = score_intervals([[4,8]],[],zones,[],narrative_annotations=[],dialogue_units=[])
        self.assertEqual(clipped['sound']['score'],2)

    def test_silent_task_needs_no_model_and_has_complete_coverage(self):
        cfg = make_config('test.mkv')['phase3']['ast']
        inputs = [(0.,7.,'silence',0.)]
        with patch.object(phase3,'load_ast') as load:
            result = phase3.ast_classify(np.zeros(7*16000,dtype=np.float32),16000,inputs,cfg)
        load.assert_not_called()
        tasks,zones = phase3.assemble_sound_tasks(inputs,result)
        self.assertEqual(tasks[0]['summary']['category_seconds'],dict(silence=7.))
        self.assertEqual(len(zones),3)

    def test_batch_retry_preserves_window_order_and_can_resume_with_new_batch_size(self):
        model = Mock()
        model.config.id2label = {0: 'Speech', 1: 'Explosion', 2: 'Crow'}
        model.side_effect = [RuntimeError('CUDA out of memory'),
                             Mock(logits=torch.tensor([[2., -8., -8.], [-8., 2., -8.]])),
                             Mock(logits=torch.tensor([[-8., -8., 2.]]))]
        fe = Mock(return_value={})
        cfg = make_config('test.mkv')['phase3']['ast']
        inputs = [(0., 6., 'combat', .1), (6., 9., 'silence', 0.), (9., 12., 'combat', .1)]
        data = np.ones(12 * 16000, dtype=np.float32)
        with tempfile.TemporaryDirectory() as temp:
            cfg.update(_checkpoint_directory=temp, batch_size=4)
            with patch.object(phase3, 'load_ast', return_value=(model, fe, torch)) as load, \
                    patch.object(phase3, 'release_torch_cache') as release:
                result = phase3.ast_classify(data, 16000, inputs, cfg)
                self.assertEqual(model.call_count, 3)
                self.assertEqual([len(call.args[0]) for call in fe.call_args_list[:2]], [3, 2])
                release.assert_called_once()
                self.assertEqual(len(list(Path(temp).rglob('*.json'))), 2)
                cfg['batch_size'] = 8
                self.assertEqual(phase3.ast_classify(data, 16000, inputs, cfg), result)
                load.assert_called_once()
        _, rows = phase3.assemble_sound_tasks(inputs, result)
        self.assertEqual([r['type'] for r in rows], ['speech', 'combat', 'silence', 'ambience'])

    def test_interrupted_task_resumes_after_completed_chunk(self):
        model = Mock()
        model.config.id2label = {0:'Speech',1:'Explosion',2:'Music'}
        combat = Mock(logits=torch.tensor([[-8.,2.,-8.]]))
        ambient = Mock(logits=torch.tensor([[-8.,-8.,-8.]]))
        model.side_effect = [combat, RuntimeError('interrupted')]
        cfg = make_config('test.mkv')['phase3']['ast']
        inputs = [(0.,9.,'combat',.1)]
        with tempfile.TemporaryDirectory() as temp:
            cfg['_checkpoint_directory'] = temp
            cfg['batch_size'] = 1
            with patch.object(phase3,'load_ast',return_value=(model,Mock(return_value={}),torch)):
                with self.assertRaisesRegex(RuntimeError,'interrupted'):
                    phase3.ast_classify(np.ones(9*16000,dtype=np.float32),16000,inputs,cfg)
                model.reset_mock(side_effect=True)
                model.side_effect = [ambient,ambient]
                result = phase3.ast_classify(np.ones(9*16000,dtype=np.float32),16000,inputs,cfg)
                self.assertEqual(model.call_count,2)
                self.assertEqual([r['type'] for r in result[0]['chunks']],['combat','ambience','ambience'])
                model.reset_mock()
                cached = phase3.ast_classify(np.ones(9*16000,dtype=np.float32),16000,inputs,cfg)
                model.assert_not_called()
                self.assertEqual(cached,result)
