import contextlib
import io
from pathlib import Path
import tempfile
import unittest
import threading

import cv2
import numpy as np
from scenedetect import FrameTimecode
from scenedetect.detectors import AdaptiveDetector
from unittest.mock import patch

from pipeline.config import make_config
from pipeline.phase1 import (detect_scenes, refine_long_scenes, replay_scene_samples,
                             read_sample_frame, extract_scene_thumbnails)
from pipeline.black_frames import BlackFrameDetector, merge_black_intervals


class LongSceneTests(unittest.TestCase):
    def test_cached_measurements_match_pixel_detector_on_same_samples(self):
        fps, step = 10.0, 2
        cfg = make_config('test.mkv')['phase1']['scene']
        cfg.update(min_scene_len_sec=1)
        args = dict(adaptive_threshold=3, min_scene_len=10, min_content_val=15, window_width=2)
        full = AdaptiveDetector(**args)
        images, samples = {}, []
        for n in range(0, 100, step):
            value = 0 if 40 <= n < 60 else (180 if n >= 20 else 60)
            image = np.full((90, 160, 3), value, dtype=np.uint8)
            images[n] = image
            full.process_frame(n, image)
            samples.append((n, full._frame_score, value == 0))
        start, end = FrameTimecode(8, fps), FrameTimecode(88, fps)
        local, black = AdaptiveDetector(**args), BlackFrameDetector(fps, step, cfg)
        points = {8, 88}
        for n, image in images.items():
            if 8 <= n < 88:
                points.update(local.process_frame(n, image))
                black.process_frame(n, image)
        points = sorted(points)
        expected = merge_black_intervals([(FrameTimecode(a, fps), FrameTimecode(b, fps))
            for a, b in zip(points, points[1:])], black, fps)
        actual, spans = replay_scene_samples([x for x in samples if 8 <= x[0] < 88],
                                             start, end, fps, step, cfg, args)
        self.assertEqual(actual, expected)
        self.assertEqual(spans, black.intervals)

    def test_rescans_only_long_scenes_and_keeps_chunk_boundaries(self):
        tc = lambda frame: FrameTimecode(frame, 10.0)
        calls = []

        def rescan(start, end):
            a, b = start.get_frames(), end.get_frames()
            calls.append((a, b))
            return [(start, tc(a + 10)), (tc(a + 10), end)]

        with contextlib.redirect_stdout(io.StringIO()):
            result = refine_long_scenes([(tc(0), tc(20)), (tc(20), tc(123))],
                                        10.0, 4.0, rescan)
        pairs = [(a.get_frames(), b.get_frames()) for a, b in result]
        self.assertEqual(calls, [(20, 54), (54, 88), (88, 123)])
        self.assertEqual(pairs[0], (0, 20))
        self.assertEqual(pairs[-1][1], 123)
        self.assertTrue(all(b - a <= 40 for a, b in pairs))
        self.assertTrue(all(b == c for (_, b), (c, _) in zip(pairs, pairs[1:])))
        self.assertIn((20, 30), pairs)

    def test_disabled_does_not_rescan(self):
        scenes = [(FrameTimecode(0, 10.0), FrameTimecode(100, 10.0))]
        def fail(*args):
            self.fail('disabled limit must not rescan')
        self.assertEqual(refine_long_scenes(scenes, 10.0, 0, fail), scenes)

    def test_real_video_limits_reextract_four_frames_and_preserve_black(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for level in (100, 0):
                with self.subTest(level=level):
                    video = root / f'constant_{level}.avi'
                    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'MJPG'),
                                             10.0, (160, 90))
                    self.assertTrue(writer.isOpened())
                    try:
                        for _ in range(120):
                            writer.write(np.full((90, 160, 3), level, dtype=np.uint8))
                    finally:
                        writer.release()
                    cfg = make_config(str(video), workdir=str(root / f'work_{level}'))
                    scene_cfg = cfg['phase1']['scene']
                    scene_cfg.update(max_scene_len_sec=5, min_scene_len_sec=1,
                                     images_per_scene=4)
                    from scenedetect import SceneManager
                    original_scan = SceneManager.detect_scenes
                    with contextlib.redirect_stdout(io.StringIO()), patch.object(
                            SceneManager, 'detect_scenes', autospec=True,
                            side_effect=original_scan) as scans:
                        rows, fps, total = detect_scenes(str(video), cfg['tmp']['frames'], scene_cfg)
                    self.assertEqual(scans.call_count, 1)
                    self.assertEqual([(r['start'], r['end']) for r in rows],
                                     [(0.0, 4.0), (4.0, 8.0), (8.0, 12.0)])
                    self.assertEqual(total, 12.0)
                    for r in rows:
                        self.assertEqual(len(r['frames']), 4)
                        self.assertTrue(all(r['start'] <= t < r['end'] for t in r['frame_times']))
                        self.assertTrue(all((Path(cfg['tmp']['frames']) / p).is_file()
                                            for p in r['frames']))
                        self.assertEqual(r.get('black_screen', False), level == 0)
                    scene_cfg['min_scene_len_sec']=5
                    short_log=io.StringIO()
                    with contextlib.redirect_stdout(short_log):
                        short_rows, _, _ = detect_scenes(str(video), cfg['tmp']['frames'], scene_cfg)
                    self.assertTrue(all(len(r['frames']) == 1 for r in short_rows))
                    self.assertTrue(all(r.get('short_scene_single_frame') for r in short_rows))
                    self.assertRegex(short_log.getvalue(),r'短区间改取1帧\s*:\s*3 个')
                    self.assertRegex(short_log.getvalue(),r'按配置原计划图片\s*:\s*12 张')
                    self.assertRegex(short_log.getvalue(),r'实际保存图片\s*:\s*3 张')
                    scene_cfg['min_scene_len_sec']=4
                    with contextlib.redirect_stdout(io.StringIO()):
                        equal_rows, _, _ = detect_scenes(str(video), cfg['tmp']['frames'], scene_cfg)
                    self.assertTrue(all(len(r['frames']) == 4 for r in equal_rows))

    def test_forward_thumbnail_reads_match_independent_seeks(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / 'frames.avi')
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*'MJPG'), 10.0, (160, 90))
            try:
                for n in range(60):
                    writer.write(np.full((90, 160, 3), n * 4, dtype=np.uint8))
            finally:
                writer.release()
            cap, reference = cv2.VideoCapture(path), cv2.VideoCapture(path)
            try:
                for t in (0.0, .2, .6, 4.0, 4.3, 1.0):
                    ok, actual = read_sample_frame(cap, t, 10.0)
                    reference.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
                    rok, expected = reference.read()
                    self.assertTrue(ok and rok)
                    np.testing.assert_array_equal(actual, expected)
            finally:
                cap.release()
                reference.release()
            serial, parallel = Path(folder)/'serial', Path(folder)/'parallel'
            serial.mkdir()
            parallel.mkdir()
            jobs=[(i+1,i*2,(i+1)*2,
                   [('start',i*2,f'{i}_start.jpg'),('midpoint',i*2+1,f'{i}_mid.jpg')])
                  for i in range(3)]
            first=extract_scene_thumbnails(path,str(serial),jobs,10.0,160,workers=1)
            second=extract_scene_thumbnails(path,str(parallel),jobs,10.0,160,workers=3)
            self.assertEqual(first,second)
            for row in first:
                for name in row['frames']:
                    self.assertEqual((serial/name).read_bytes(),(parallel/name).read_bytes())

    def test_thumbnail_workers_use_independent_decoders_and_release_them(self):
        barrier=threading.Barrier(2)
        instances=[]
        class Capture:
            def __init__(self, video):
                self.owner=threading.get_ident()
                self.released=False
                instances.append(self)
            def isOpened(self):
                return True
            def release(self):
                self.released=True
        def read(cap, sample_time, fps):
            self.assertEqual(cap.owner,threading.get_ident())
            barrier.wait(timeout=2)
            return True,np.full((90,160,3),100,dtype=np.uint8)
        with tempfile.TemporaryDirectory() as folder, \
                patch('cv2.VideoCapture',side_effect=Capture), \
                patch('pipeline.phase1.read_sample_frame',side_effect=read):
            jobs=[(1,0,2,[('start',0,'one.jpg')]),(2,2,4,[('start',2,'two.jpg')])]
            result=extract_scene_thumbnails('test.mkv',folder,jobs,10.0,160,workers=2)
            self.assertEqual([r['idx'] for r in result],[1,2])
        self.assertEqual(len({cap.owner for cap in instances}),2)
        self.assertTrue(all(cap.released for cap in instances))


if __name__ == '__main__':
    unittest.main()
