import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import cv2
import numpy as np

from pipeline import death_detect as death
from pipeline.common import read_json, write_json
from pipeline.config import make_config


class DeathDetectionTests(unittest.TestCase):
    def test_cpu_confirmed_skips_gpu_and_uncertain_region_queues_one_frame(self):
        data = {'scenes': [{'idx': 1, 'start': 0, 'end': 10},
                           {'idx': 2, 'start': 10, 'end': 11, 'category': 'black'},
                           {'idx': 3, 'start': 11, 'end': 13, 'category': 'black'}]}
        self.cfg['death_detect']['gpu_review'] = True
        def samples(cfg, s, e, tag):
            scratch = Path(cfg['tmp_dir']) / 'death_sniff'
            scratch.mkdir(exist_ok=True)
            for i in range(3):
                cv2.imwrite(str(scratch / f'{tag}_{i+1:05d}.jpg'), np.zeros((90,160,3), dtype=np.uint8))
            return []
        write_json(self.cfg['paths']['scenes'], data)
        with patch.object(death, 'detect_death_runs', side_effect=samples), \
                patch.object(death, '_grab_thumb', return_value=False), \
                patch('pipeline.phase2.load_vlm_model') as load, contextlib.redirect_stdout(io.StringIO()):
            death.run_death_detect(self.cfg)
        load.assert_not_called()
        result = read_json(self.cfg['paths']['scenes'])
        self.assertEqual(len(result['scenes']), 4)
        self.assertEqual(len(result['death_candidates']), 1)
        self.assertEqual(result['death_candidates'][0]['status'], 'staged')
        added = next(sc for sc in result['scenes'] if sc.get('death_candidate'))
        self.assertTrue(added['death_candidate'])
        self.assertNotIn('category', added)
        self.assertTrue(Path(self.cfg['tmp']['frames'], f"scene_{added['idx']:03d}.jpg").is_file())
        from pipeline.preflight import phase_status
        for scene in result['scenes']:
            scene.setdefault('category', 'gameplay')
        write_json(self.cfg['paths']['scenes'], result)
        self.assertFalse(phase_status(self.cfg, 2)['done'])
        write_json(self.cfg['paths']['scenes'], data)
        self.cfg['pipeline']['reuse'] = 'redo'
        with patch.object(death, 'detect_death_runs', return_value=[(6,7)]), \
                patch.object(death, '_grab_thumb'), contextlib.redirect_stdout(io.StringIO()):
            death.run_death_detect(self.cfg)
        result = read_json(self.cfg['paths']['scenes'])
        self.assertEqual(result['death_candidates'], [])
        self.assertTrue(any(sc.get('death') for sc in result['scenes']))

    def test_phase2_reuses_one_model_and_reviews_once_per_pending_region(self):
        from pipeline import phase2
        image = Path(self.cfg['tmp']['frames']) / 'review.jpg'
        cv2.imwrite(str(image), np.full((90,160,3),120,dtype=np.uint8))
        data = {'scenes': [{'idx':1, 'start':0, 'end':5, 'category':'death', 'death':True}],
                'death_candidates': [dict(start=5,end=10,frame_time=t,frame_path=str(image),
                                         sample_duration=.5,status='pending') for t in (6,8)]}
        write_json(self.cfg['paths']['scenes'], data)
        model, processor, torch = Mock(), Mock(), Mock()
        processor.return_value.to.return_value = {'input_ids': np.zeros((1,2))}
        processor.batch_decode.side_effect = [['{"category":"death","death_text":"死","death_text_large":true}'], ['{"category":"gameplay","reason":"正常游玩"}']]
        model.generate.return_value = np.zeros((1,3))
        torch.no_grad.side_effect = contextlib.nullcontext
        with patch.object(phase2, 'load_vlm_model', return_value=(model,processor,Mock(return_value=(None,None)),torch)) as load, contextlib.redirect_stdout(io.StringIO()):
            result = phase2.run_phase2(self.cfg)
        load.assert_called_once()
        self.assertEqual(model.generate.call_count, 2)
        first = processor.apply_chat_template.call_args_list[0].args[0][0]['content'][-1]['text']
        second = processor.apply_chat_template.call_args_list[1].args[0][0]['content'][-1]['text']
        self.assertEqual(first, second)
        self.assertEqual(result['death_candidates'][1]['category'], 'gameplay')
        self.assertEqual([c['status'] for c in result['death_candidates']], ['classified','classified'])
        self.assertEqual(len(result['scenes']), 3)
        self.assertEqual((result['scenes'][1]['start'],result['scenes'][1]['end']), (6,6.5))

    def test_death_accepts_prominent_red_region_without_text(self):
        from pipeline.death_glyph import has_death_visual_evidence as valid
        for value in ({'reason':'人物倒地且有血迹'},
                      {'text':'', 'death_text_red':True},
                      {'text':'死'},
                      {'text':'受伤', 'death_text_large':True},
                      {'text':'死','death_text_large':'true'}):
            self.assertFalse(valid(value), value)
        self.assertTrue(valid({'text':'', 'death_red_region_prominent':True,
                               'red_region_description':'画面中央醒目的红色印记'}))
        self.assertFalse(valid({'category':'death', 'death_text':'无', 'death_text_red':True,
                                'death_red_region_prominent':True,
                                'red_region_description':'红色斑点分布在人物周围',
                                'reason':'屏幕中有一个倒地的人物，周围有红色的斑点，可能表示受伤或死亡。'}))
        self.assertTrue(valid({'death_text':'死', 'death_text_large':True,
                               'death_red_region_prominent':True, 'red_region_description':'人物周围有血迹'}))
        self.assertFalse(valid({'death_red_region_prominent':True}))
        self.assertFalse(valid({'death_red_region_prominent':False,'red_region_description':'零散小块血迹'}))
        self.assertTrue(valid({'text':'死','death_text_large':True}))
        self.assertTrue(valid({'death_text':'身死','death_text_red':True}))
        self.assertTrue(valid({'text':'YOU DIED','death_text_large':True}))

    def test_normal_phase2_does_not_accept_body_or_blood_as_death(self):
        from pipeline import phase2
        cv2.imwrite(str(Path(self.cfg['tmp']['frames'])/'scene_001.jpg'), np.full((90,160,3),120,dtype=np.uint8))
        scenes = [{'idx':1,'start':0,'end':5}]
        model,processor,torch = Mock(),Mock(),Mock()
        processor.return_value.to.return_value = {'input_ids':np.zeros((1,2))}
        processor.batch_decode.return_value = ['{"category":"death","subtype":"general","reason":"倒地有血迹","alternative_category":"gameplay","alternative_subtype":"general","alternative_reason":"游戏中的角色和场景"}']
        model.generate.return_value=np.zeros((1,3))
        torch.no_grad.side_effect=contextlib.nullcontext
        with patch.object(phase2,'load_vlm_model',return_value=(model,processor,Mock(return_value=(None,None)),torch)), contextlib.redirect_stdout(io.StringIO()):
            phase2.classify_scenes(scenes,self.cfg['tmp']['frames'],self.cfg['phase2']['vlm'],{})
        self.assertEqual(scenes[0]['category'],'gameplay')
        self.assertIn('备选分类',scenes[0]['reason'])
        model.generate.assert_called_once()

    def test_nested_model_output_keeps_outer_scene_category(self):
        from pipeline.common import parse_vlm_output
        raw='```json\n{"category":"gameplay","subtype":"general","reason":"角色探索","death":{"death_text":""}}\n```'
        c=self.cfg['phase2']['vlm']
        self.assertEqual(parse_vlm_output(raw,c['categories'],c['subtypes'],c['alias_cat']),
                         ('gameplay','general','角色探索'))

    def test_glyph_template_detects_desaturated_character_but_not_flat_screen(self):
        from pipeline.death_glyph import _templates, glyph_score
        template = _templates()[0]
        canvas = np.full((90,160), 180, dtype=np.uint8)
        canvas[19:78,48:116] = template
        self.assertGreater(glyph_score(cv2.cvtColor(canvas, cv2.COLOR_GRAY2BGR)), .60)
        self.assertEqual(glyph_score(np.zeros((90,160,3), dtype=np.uint8)), 0)

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.cfg = make_config(str(self.root / 'source.avi'), workdir=str(self.root / 'work'),
                               patch={'death_detect.enabled': True})
        Path(self.cfg['tmp']['frames']).mkdir(parents=True)

    def test_small_bright_ui_is_a_dark_candidate_without_meeting_old_black_rule(self):
        image = np.zeros((100, 100, 3), dtype=np.uint8)
        image[40:50, 30:70] = 200
        dd = self.cfg['death_detect']
        self.assertFalse(death._is_black(image, dd['black_mean'], dd['black_std']))
        self.assertTrue(death._is_dark_candidate(image, dd))
        self.assertFalse(death._is_dark_candidate(np.full_like(image, 100), dd))
        image[:50] = 0
        image[50:] = 80
        self.assertFalse(death._is_dark_candidate(image, dd))

    def test_short_adjacent_dark_scenes_share_a_window_across_previous_cuts(self):
        scenes = [{'idx': 51, 'start': 1329.5, 'end': 1390.5},
                  {'idx': 52, 'start': 1390.5, 'end': 1392.0},
                  {'idx': 53, 'start': 1392.0, 'end': 1394.0}]
        windows = death._death_scan_windows(self.cfg, scenes, [1, 2])
        self.assertEqual(len(windows), 1)
        self.assertEqual((windows[0]['start'], windows[0]['end']), (1382.5, 1394.0))
        self.assertEqual(windows[0]['candidates'], [1, 2])

    def test_black_screen_alone_never_adds_a_death_scene(self):
        data = {'scenes': [{'idx': 1, 'start': 0, 'end': 10},
                           {'idx': 2, 'start': 10, 'end': 12, 'category': 'black'}]}
        write_json(self.cfg['paths']['scenes'], data)
        with patch.object(death, '_sample_blob_series', return_value=np.zeros(20)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(death.run_death_detect(self.cfg))
        saved = read_json(self.cfg['paths']['scenes'])
        self.assertEqual(saved['scenes'], data['scenes'])
        self.assertIn('death_checkpoint', saved)
        self.assertFalse(Path(self.cfg['paths']['scenes'] + '.pre_death').exists())

    def test_red_run_end_is_exclusive_and_stays_within_scan_window(self):
        self.cfg['death_detect']['median_k'] = 1
        with patch.object(death, '_sample_blob_series', return_value=np.array([0]*6 + [.1]*3 + [0]*3)):
            self.assertEqual(death.detect_death_runs(self.cfg, 10, 16, 'end'), [(13.0, 14.5)])
        with patch.object(death, '_sample_blob_series', return_value=np.array([0]*6 + [.1]*6)):
            self.assertEqual(death.detect_death_runs(self.cfg, 10, 16, 'end'), [(13.0, 16.0)])

    def test_real_video_finds_one_red_stamp_across_short_scene_boundaries(self):
        # 灰色游玩 -> 持续红印 -> 短黑屏 -> 暗色UI；原来的上一场景仅0.5秒。
        writer = cv2.VideoWriter(self.cfg['video'], cv2.VideoWriter_fourcc(*'MJPG'), 10, (160, 90))
        self.assertTrue(writer.isOpened())
        thumbs = {}
        try:
            for n in range(100):
                image = np.full((90, 160, 3), 55 if n < 55 else 0, dtype=np.uint8)
                if 55 <= n < 70:
                    image[34:54, 65:95] = (0, 0, 220)
                if n >= 80:
                    image[43:47, 60:100] = 180
                writer.write(image)
                if n in (30, 67, 75, 90):
                    thumbs[len(thumbs)+1] = image.copy()
        finally:
            writer.release()
        scenes = [{'idx': 1, 'start': 0, 'end': 6.5},
                  {'idx': 2, 'start': 6.5, 'end': 7},
                  {'idx': 3, 'start': 7, 'end': 8},
                  {'idx': 4, 'start': 8, 'end': 10}]
        for idx, image in thumbs.items():
            cv2.imwrite(str(Path(self.cfg['tmp']['frames']) / f'scene_{idx:03d}.jpg'), image)
        write_json(self.cfg['paths']['scenes'], {'scenes': scenes, 'stats': {}})
        with contextlib.redirect_stdout(io.StringIO()):
            found = death.run_death_detect(self.cfg)
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]['start'], found[0]['end']), (5.5, 7.0))
        self.assertEqual(found[0]['src_scene'], 1)
        self.assertEqual(found[0]['before_black'], 2)
        self.assertTrue(Path(self.cfg['tmp']['frames'], f"scene_{found[0]['idx']:03d}.jpg").is_file())
        self.assertEqual(len(read_json(self.cfg['paths']['scenes'])['scenes']), 5)


if __name__ == '__main__':
    unittest.main()
