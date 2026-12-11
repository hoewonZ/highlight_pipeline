import contextlib
import io
import threading
import unittest
from types import SimpleNamespace

import numpy as np

from pipeline.vlm_batch import infer_scene_batches


class Batch:
    def __init__(self, ids):
        self.ids = ids

    def to(self, device):
        return {'input_ids': np.zeros((len(self.ids), 1), dtype=int), 'scene_ids': self.ids}


class Processor:
    tokenizer = SimpleNamespace(padding_side='right')

    def apply_chat_template(self, messages, **kwargs):
        image = next(x['image'] for x in messages[0]['content'] if x['type'] == 'image')
        return image.split(':')[0]

    def __call__(self, text, **kwargs):
        return Batch([int(x) for x in text])

    def batch_decode(self, output, **kwargs):
        return [str(int(row[0])) for row in output]


class OOM(RuntimeError):
    pass


class VlmBatchTests(unittest.TestCase):
    def run_batches(self, work, generate, vision=lambda _: (None, None)):
        cuda = SimpleNamespace(OutOfMemoryError=OOM, empty_cache=lambda: None)
        torch = SimpleNamespace(cuda=cuda, no_grad=contextlib.nullcontext)
        model = SimpleNamespace(device='cuda', generate=generate)
        with contextlib.redirect_stdout(io.StringIO()):
            return list(infer_scene_batches(work, '分类', model, Processor(), vision, torch, 2, 120))

    def work(self):
        return [(i, {'idx': i}, [f'{i}:{j}' for j in range(n)])
                for i, n in [(1, 4), (2, 1), (3, 4), (4, 2), (5, 1), (6, 4)]]

    def assert_correspondence(self, outputs):
        ids = []
        for items, answers, error in outputs:
            self.assertIsNone(error)
            self.assertEqual([str(x[0]) for x in items], answers)
            self.assertEqual(len({len(x[2]) for x in items}), 1)
            ids.extend(x[0] for x in items)
        self.assertEqual(sorted(ids), [1, 2, 3, 4, 5, 6])

    def test_grouping_preserves_all_scene_answer_pairs(self):
        def generate(scene_ids, **kwargs):
            return np.array([[0, i] for i in scene_ids])
        self.assert_correspondence(self.run_batches(self.work(), generate))

    def test_oom_retry_does_not_skip_prefetched_scenes(self):
        failed = False
        def generate(scene_ids, **kwargs):
            nonlocal failed
            if len(scene_ids) > 1 and not failed:
                failed = True
                raise OOM('out of memory')
            return np.array([[0, i] for i in scene_ids])
        self.assert_correspondence(self.run_batches(self.work(), generate))
        self.assertTrue(failed)

    def test_cpu_preparation_overlaps_gpu_inference(self):
        gpu_started, next_preparing = threading.Event(), threading.Event()
        calls = 0
        def vision(messages):
            nonlocal calls
            calls += 1
            if calls == 2:
                if not gpu_started.wait(2):
                    raise RuntimeError('GPU never started during CPU prefetch')
                next_preparing.set()
            return None, None
        def generate(scene_ids, **kwargs):
            gpu_started.set()
            self.assertTrue(next_preparing.wait(2))
            return np.array([[0, i] for i in scene_ids])
        self.assert_correspondence(self.run_batches(self.work(), generate, vision))

    def test_preparation_failure_does_not_skip_later_scenes(self):
        def vision(messages):
            ids = [next(x['image'] for x in m[0]['content'] if x['type'] == 'image') for m in messages]
            if any(x.startswith('4:') for x in ids):
                raise ValueError('damaged image')
            return None, None
        outputs = self.run_batches(self.work(),
            lambda scene_ids, **_: np.array([[0, i] for i in scene_ids]), vision)
        errors = [items[0][0] for items, answers, error in outputs if error]
        self.assertEqual(errors, [4])
        self.assertEqual(sorted(x[0] for items, _, _ in outputs for x in items), [1, 2, 3, 4, 5, 6])


if __name__ == '__main__':
    unittest.main()
