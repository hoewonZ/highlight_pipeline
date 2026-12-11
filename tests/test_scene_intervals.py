"""Scene postprocessing tests independent of model/GPU dependencies."""
import unittest

from pipeline.scene_intervals import finalize_scene_intervals, resolve_death_overlaps, restore_scene_postprocess_inputs


def scene(idx, start, end, category='gameplay', **fields):
    return dict(idx=idx, start=start, end=end, category=category,
                subtype='general', reason='ok', frames=[f'scene_{idx:03d}.jpg'],
                frame_times=[start], frame_roles=['start'], **fields)


class SceneIntervalsTests(unittest.TestCase):
    def test_candidate_replaces_only_its_interval(self):
        data = {'scenes': [scene(10, 0, 10), scene(20, 4, 6, 'death', death_candidate=True)]}
        finalize_scene_intervals(data)
        self.assertEqual([(s['idx'], s['start'], s['end'], s['category']) for s in data['scenes']],
                         [(1, 0, 4, 'gameplay'), (2, 4, 6, 'death'), (3, 6, 10, 'gameplay')])
        self.assertEqual(data['scenes'][1]['frames'], ['scene_020.jpg'])
        self.assertEqual(data['stats']['n_scenes'], 3)

    def test_unknown_candidate_is_archived_without_overriding(self):
        data = {'scenes': [scene(10, 0, 10), scene(20, 4, 6, 'unknown', death_candidate=True)]}
        finalize_scene_intervals(data)
        self.assertEqual([(s['start'], s['end']) for s in data['scenes']], [(0, 10)])
        self.assertEqual(data['candidate_classifications'][0]['idx'], 20)

    def test_equal_labels_merge_after_overlay_and_use_earliest_thumbnail(self):
        data = {'scenes': [scene(10, 0, 10), scene(20, 4, 6, death_candidate=True), scene(30, 10, 15)]}
        finalize_scene_intervals(data)
        self.assertEqual([(s['idx'],s['start'],s['end']) for s in data['scenes']], [(1,0,15)])
        self.assertEqual(data['scenes'][0]['frames'], ['scene_010.jpg'])
        self.assertEqual([s['idx'] for s in data['scenes'][0]['merged_from']], [10,20,31,30])
        self.assertEqual(data['scene_id_map'], {'10':[1], '20':[1], '30':[1]})
        self.assertEqual(data['next_scene_idx'], 2)

    def test_different_subtypes_merge_but_gap_remains(self):
        last = scene(30, 4, 5)
        last['subtype'] = 'other'
        data = {'scenes': [scene(10, 0, 2), scene(20, 3, 4), last]}
        finalize_scene_intervals(data)
        self.assertEqual([(s['start'],s['end']) for s in data['scenes']], [(0,2),(3,5)])
        self.assertEqual(data['scenes'][1]['subtype'], 'general')
        self.assertEqual([s['subtype'] for s in data['scenes'][1]['merged_from']], ['general','other'])

    def test_confirmed_cpu_death_has_priority(self):
        data = {'scenes': [scene(10, 0, 10), scene(20, 4, 6, 'game_ui', death_candidate=True),
                           scene(30, 5, 7, 'death', death=True, death_review={'status': 'cpu_confirmed'})]}
        finalize_scene_intervals(data)
        deaths = [s for s in data['scenes'] if s['category'] == 'death']
        self.assertEqual([(s['start'], s['end']) for s in deaths], [(5, 7)])
        self.assertTrue(all(a['end'] <= b['start'] for a, b in zip(data['scenes'], data['scenes'][1:])))

    def test_images_keep_real_names_and_candidate_links_use_new_ids(self):
        candidate = scene(90, 2, 3, 'death', death_candidate=True)
        candidate.pop('frames')
        data = {'scenes': [scene(60, 0, 5), candidate],
                'death_candidates': [{'scene_idx': 90, 'status': 'classified'}]}
        finalize_scene_intervals(data)
        self.assertEqual(data['scenes'][1]['frames'], ['scene_090.jpg'])
        self.assertEqual(data['death_candidates'][0]['scene_indices'], [2])
        self.assertEqual(data['death_candidates'][0]['source_scene_idx'], 90)

    def test_postprocessing_is_idempotent(self):
        data = {'scenes': [scene(10, 0, 10), scene(20, 4, 6, 'death', death_candidate=True)]}
        self.assertTrue(finalize_scene_intervals(data))
        self.assertFalse(finalize_scene_intervals(data))
        self.assertFalse(resolve_death_overlaps(data))

    def test_legacy_results_restore_inputs_then_apply_current_merge(self):
        inputs=[scene(10,0,5),scene(20,5,10)]
        data={'scene_postprocess_version':1,'scenes':[scene(1,0,10)],'scene_postprocess_inputs':inputs}
        finalize_scene_intervals(data)
        self.assertEqual([(s['idx'],s['start'],s['end']) for s in data['scenes']],[(1,0,10)])
        self.assertFalse(finalize_scene_intervals(data))

    def test_redo_restores_four_images_and_unmerged_ids(self):
        first = scene(40,0,5)
        first.update(frames=['first.jpg','mid.jpg'], frame_times=[0,2.5],
                     frame_roles=['start','midpoint'])
        data={'scenes':[scene(90,5,10),first]}
        finalize_scene_intervals(data)
        self.assertEqual(data['scenes'][0]['frames'], ['first.jpg'])
        self.assertEqual(data['scenes'][0]['frame_times'], [0])
        self.assertTrue(restore_scene_postprocess_inputs(data))
        restored = next(s for s in data['scenes'] if s['idx'] == 40)
        self.assertEqual(restored['frames'], ['first.jpg','mid.jpg'])

    def test_version_two_output_can_upgrade_without_vlm(self):
        inputs=[scene(40,0,5),scene(90,5,10)]
        data={'scenes':inputs,'scene_postprocess_version':2,'scene_postprocess_inputs':inputs}
        self.assertTrue(finalize_scene_intervals(data))
        self.assertEqual(data['scene_postprocess_version'], 4)
        self.assertEqual([(s['idx'],s['start'],s['end']) for s in data['scenes']], [(1,0,10)])
        self.assertFalse(finalize_scene_intervals(data))

    def test_version_three_upgrade_applies_category_only_merge(self):
        inputs=[scene(40,0,5,'game_ui'),scene(90,5,10,'game_ui')]
        inputs[0]['subtype']='menu'
        inputs[1]['subtype']='inventory'
        data={'scenes':inputs,'scene_postprocess_version':3,'scene_postprocess_inputs':inputs}
        finalize_scene_intervals(data)
        self.assertEqual(len(data['scenes']), 1)
        self.assertEqual(data['scenes'][0]['subtype'], 'general')
        self.assertFalse(finalize_scene_intervals(data))

    def test_black_trigger_links_follow_merged_numbering(self):
        data={'scenes':[scene(80,0,5),
            scene(90,5,7,'death',death=True,death_review={'status':'cpu_confirmed'},before_black=100),
            scene(100,7,9,'black'),scene(200,9,10,'black')]}
        finalize_scene_intervals(data)
        death=data['scenes'][1]
        self.assertEqual(death['before_black'], 3)
        self.assertEqual(death['source_before_black'], 100)
        self.assertEqual(death['death_boundary']['trigger_scene'], 3)
        self.assertEqual(data['scenes'][2]['frames'], ['scene_100.jpg'])

    def test_adjacent_unknowns_merge_but_not_across_gameplay(self):
        data={'scenes':[scene(10,0,2,'unknown'),scene(20,2,3,'unknown'),
                        scene(30,3,4),scene(40,4,5,'unknown')]}
        finalize_scene_intervals(data)
        self.assertEqual([(s['start'],s['end'],s['category']) for s in data['scenes']],
                         [(0,3,'unknown'),(3,4,'gameplay'),(4,5,'unknown')])

    def test_redo_can_retry_unknown_candidate(self):
        data={'scenes':[scene(10,0,10),scene(20,4,6,'unknown',death_candidate=True)]}
        finalize_scene_intervals(data)
        self.assertTrue(restore_scene_postprocess_inputs(data))
        self.assertEqual([s['idx'] for s in data['scenes']],[10,20])
        data['scenes'][1]['category']='death'
        finalize_scene_intervals(data)
        self.assertEqual(len(data['scenes']),3)


if __name__ == '__main__':
    unittest.main()
