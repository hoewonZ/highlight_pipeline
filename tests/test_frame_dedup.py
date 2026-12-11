import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import threading
from unittest.mock import patch

import numpy as np
from PIL import Image

from pipeline.config import make_config
from pipeline.frame_dedup import deduplicate_frames, plan_scene_dedup
from pipeline.phase2 import classify_scenes


class FrameDedupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def save(self, name, color):
        path = getattr(self, 'image_dir', self.root) / name
        Image.new('RGB', (320, 180), color).save(path)
        return str(path)

    def test_repeated_content_maps_back_to_each_original_time(self):
        a = self.save('a.png', (90,110,120))
        b = self.save('b.png', (180,100,40))
        kept, mapping, _ = deduplicate_frames([a,b,b,a])
        self.assertEqual(kept, [0,1])
        self.assertEqual(mapping, [0,1,1,0])

    def test_threaded_and_serial_plans_are_identical_and_ordered(self):
        a=self.save('a.png',(90,110,120))
        b=self.save('b.png',(180,100,40))
        groups=[[a,a,a],[a,b,b,a],[b],[b,a]]
        self.assertEqual(list(plan_scene_dedup(groups,workers=1)),
                         list(plan_scene_dedup(groups,workers=4)))

    def test_independent_scenes_really_run_concurrently(self):
        barrier=threading.Barrier(2)
        def compare(paths, threshold):
            barrier.wait(timeout=2)
            return [0],[0]*len(paths),[1.0]*len(paths)
        with patch('pipeline.frame_dedup.deduplicate_frames',side_effect=compare):
            plans=list(plan_scene_dedup([['a','a'],['b','b']],workers=2))
        self.assertEqual(len(plans),2)
        self.assertTrue(all(p[0]==[0] and p[3] is None for p in plans))

    def test_one_bad_scene_does_not_interrupt_others(self):
        a=self.save('a.png',(90,110,120))
        plans=list(plan_scene_dedup([[a,str(self.root/'missing.png')],[a,a]],workers=2))
        self.assertEqual(plans[0][0],[0,1])
        self.assertTrue(plans[0][3])
        self.assertEqual(plans[1][0],[0])
        self.assertIsNone(plans[1][3])

    def test_prominent_local_red_change_is_preserved(self):
        a = self.save('base.png', (25,25,25))
        pixels = np.full((180,320,3),25,dtype=np.uint8)
        pixels[55:115,100:220] = (180,30,30)
        changed = self.root / 'red.png'
        Image.fromarray(pixels).save(changed)
        kept, _, _ = deduplicate_frames([a,str(changed)])
        self.assertEqual(kept, [0,1])

    def test_threshold_controls_small_differences_without_chaining(self):
        paths=[self.save(f'{n}.png',(n,n,n)) for n in (100,101,110)]
        kept, mapping, _ = deduplicate_frames(paths,.9999)
        self.assertEqual(kept, [0,2])
        self.assertEqual(mapping, [0,0,1])
        kept, _, _ = deduplicate_frames(paths,1.0)
        self.assertEqual(kept, [0,1,2])

    def test_phase2_dedup_keeps_split_boundaries_and_source_images(self):
        self.run_phase2_case(enabled=True, expected_inputs=2)

    def test_phase2_can_disable_dedup(self):
        self.run_phase2_case(enabled=False, expected_inputs=4)

    def run_phase2_case(self, enabled, expected_inputs):
        self.image_dir=self.root/'frames'
        self.image_dir.mkdir()
        names=['a.png','b.png','b2.png','a2.png']
        for name in names:
            self.save(name,(90,110,120) if name.startswith('a') else (180,100,40))
        scenes=[dict(idx=50,start=0,end=4,frames=names,frame_times=[0,1,2,3],
                     frame_roles=['start','quarter','midpoint','three_quarter'])]
        cfg=make_config('test.mkv')['phase2']['vlm']
        cfg['image_dedup_enabled']=enabled
        def infer(work, *args):
            self.assertEqual(len(work[0][2]), expected_inputs)
            rows=[dict(category='game_ui' if Path(p).name.startswith('a') else 'gameplay',
                       subtype='general',reason='visible content') for p in work[0][2]]
            yield work, [json.dumps(rows)], None
        output=io.StringIO()
        with patch('pipeline.phase2.load_vlm_model',return_value=(None,None,None,None)), \
                patch('pipeline.vlm_batch.infer_scene_batches',side_effect=infer), \
                contextlib.redirect_stdout(output):
            stats=classify_scenes(scenes,str(self.image_dir),cfg,{})
        self.assertEqual(stats['before_dedup'],4)
        self.assertEqual(stats['submitted'],expected_inputs)
        self.assertEqual(stats['reduced_scenes'],1 if enabled else 0)
        self.assertEqual(stats['inferred_images'],expected_inputs)
        self.assertEqual(stats['failed_images'],0)
        self.assertIn('[1/1]',output.getvalue())
        self.assertIn('图片减少的场景',output.getvalue())
        self.assertEqual([(s['start'],s['end'],s['category']) for s in scenes],
                         [(0,1,'game_ui'),(1,3,'gameplay'),(3,4,'game_ui')])
        self.assertEqual(scenes[1]['frames'], ['b.png','b2.png'])
        self.assertEqual(scenes[2]['frame_times'], [3])
        self.assertTrue(all((self.image_dir / n).exists() for n in names))
        response=json.loads((self.root/'vlm_responses/scene_050.json').read_text(encoding='utf-8'))
        self.assertEqual(len(response['frame_results']),4)
        if enabled:
            self.assertEqual([r['representative_index'] for r in response['frame_results']], [1,2,2,1])


if __name__ == '__main__':
    unittest.main()
