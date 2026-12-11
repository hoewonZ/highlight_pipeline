import unittest

from pipeline.phase2 import _split_scene_samples, _normalize_frame_objects


class FrameResultRecoveryTests(unittest.TestCase):
    def test_complete_array_without_model_indices(self):
        rows = [dict(category='gameplay'),
                dict(category='gameplay'),
                dict(category='unknown'), dict(category='game_ui')]
        result, detail = _normalize_frame_objects({'frame_results': rows}, 4)
        self.assertEqual([r['frame_index'] for r in result], [1, 2, 3, 4])
        self.assertEqual([r['category'] for r in result],
                         ['gameplay', 'gameplay', 'unknown', 'game_ui'])
        self.assertFalse(detail)

    def test_partial_array_does_not_guess_which_image_was_omitted(self):
        result, _ = _normalize_frame_objects({'frame_results': [
            dict(frame_index=3, category='game_ui'),
            dict(frame_index=1, category='gameplay')]}, 4)
        self.assertEqual([r['category'] for r in result],
                         ['unknown'] * 4)

    def test_unsolicited_model_indices_do_not_control_mapping(self):
        result, _ = _normalize_frame_objects({'frame_results': [
            dict(frame_index=1, category='gameplay'),
            dict(frame_index=1, category='game_ui'),
            dict(category='gameplay'), dict(category='gameplay')]}, 4)
        self.assertEqual([r['category'] for r in result],
                         ['gameplay', 'game_ui', 'gameplay', 'gameplay'])
        self.assertEqual([r['frame_index'] for r in result], [1, 2, 3, 4])

    def test_array_order_is_authoritative(self):
        result, detail = _normalize_frame_objects({'frame_results': [
            dict(frame_index=2, category='game_ui'),
            dict(frame_index=1, category='gameplay')]}, 2)
        self.assertEqual([r['category'] for r in result], ['game_ui', 'gameplay'])
        self.assertEqual([r['frame_index'] for r in result], [1, 2])
        self.assertFalse(detail)

    def test_invalid_item_does_not_discard_other_images(self):
        result, detail = _normalize_frame_objects({'frame_results': [
            dict(category='gameplay'), None, dict(category='game_ui')]}, 3)
        self.assertEqual([r['category'] for r in result], ['gameplay', 'unknown', 'game_ui'])
        self.assertTrue(detail)


class SamplePartitionTests(unittest.TestCase):
    def split(self, categories):
        scene = dict(idx=50, start=735.0, end=832.0,
                     frames=['start.jpg', 'q1.jpg', 'mid.jpg', 'q3.jpg'],
                     frame_times=[735.0, 760.75, 786.5, 812.25],
                     frame_roles=['start', 'quarter', 'midpoint', 'three_quarter'])
        results = [dict(category=c, subtype='general', reason=c) for c in categories]
        return _split_scene_samples(scene, results, 200)

    def test_unknown_does_not_block_scene50_partition(self):
        children, next_idx = self.split(['game_ui', 'gameplay', 'unknown', 'gameplay'])
        self.assertEqual([s['category'] for s in children],
                         ['game_ui', 'gameplay', 'unknown', 'gameplay'])
        self.assertEqual([(s['start'], s['end']) for s in children],
                         [(735.0, 760.75), (760.75, 786.5),
                          (786.5, 812.25), (812.25, 832.0)])
        self.assertEqual([s['idx'] for s in children], [50, 200, 201, 202])
        self.assertEqual(next_idx, 203)

    def test_only_adjacent_equal_results_stay_together(self):
        children, _ = self.split(['unknown', 'unknown', 'gameplay', 'unknown'])
        self.assertEqual([s['category'] for s in children], ['unknown', 'gameplay', 'unknown'])
        self.assertEqual(children[0]['frames'], ['start.jpg', 'q1.jpg'])
        self.assertEqual(children[0]['end'], 786.5)

    def test_all_unknown_remains_one_scene(self):
        children, next_idx = self.split(['unknown'] * 4)
        self.assertEqual(children, [])
        self.assertEqual(next_idx, 200)


if __name__ == '__main__':
    unittest.main()
