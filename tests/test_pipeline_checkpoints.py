"""Interrupt real scene scans/image extraction and mocked inference, then resume."""
import contextlib
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image
from scenedetect import SceneManager, FrameTimecode

from pipeline import phase1, phase2, phase3
from pipeline.checkpoints import ResultPublisher, phase3_key, fingerprint, identity
from pipeline.common import read_json, write_json
from pipeline.config import make_config
from pipeline.preflight import phase_status


class SceneCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.video = self.root / 'sample.avi'
        writer = cv2.VideoWriter(str(self.video), cv2.VideoWriter_fourcc(*'MJPG'), 10, (160, 90))
        self.assertTrue(writer.isOpened())
        for i in range(120):
            value = 0 if 40 <= i < 60 else (60 if i < 30 else 180)
            writer.write(np.full((90, 160, 3), value, dtype=np.uint8))
        writer.release()
        self.cfg = make_config(str(self.video), workdir=str(self.root / 'work'))
        self.cfg['pipeline']['reuse'] = 'reuse'
        self.cfg['phase1']['scene'].update(images_per_scene=2, thumbnail_workers=1,
                                          max_scene_len_sec=3, min_scene_len_sec=.5)
        self.silent = contextlib.redirect_stdout(io.StringIO())
        self.silent.__enter__()

    def tearDown(self):
        self.silent.__exit__(None, None, None)
        self.temp.cleanup()

    def test_interrupted_scan_reuses_measurements_with_identical_boundaries(self):
        scan = SceneManager.detect_scenes
        def partial(manager, video, **kwargs):
            return scan(manager, video, duration=FrameTimecode(35, 10), **kwargs)
        with patch.object(SceneManager, 'detect_scenes', partial):
            with self.assertRaisesRegex(RuntimeError, 'reuse'):
                phase1.run_phase1(self.cfg)
        samples_path, = (Path(self.cfg['tmp_dir']) / 'checkpoints' / 'phase1').glob('*/samples.jsonl')
        original = samples_path.read_bytes()
        with samples_path.open('ab') as f:
            f.write(b'{broken')
        resumed = phase1.run_phase1(self.cfg)
        self.assertTrue(samples_path.read_bytes().startswith(original))
        uninterrupted, _, _ = phase1.detect_scenes(str(self.video), str(self.root / 'reference'),
                                                   self.cfg['phase1']['scene'])
        fields = lambda rows: [(r['start'], r['end'], r.get('black_screen', False), r['frame_times']) for r in rows]
        self.assertEqual(fields(resumed['scenes']), fields(uninterrupted))
        self.assertTrue(phase_status(self.cfg, 1)['done'])
        with patch.object(SceneManager, 'detect_scenes', side_effect=AssertionError('must reuse')):
            self.assertEqual(phase1.run_phase1(self.cfg), resumed)

    def test_transient_early_decode_resumes_tail_automatically(self):
        scan = SceneManager.detect_scenes
        calls = []
        def transient(manager, video, **kwargs):
            calls.append(video.frame_number)
            if len(calls) == 1:
                return scan(manager, video, duration=FrameTimecode(35, 10), **kwargs)
            return scan(manager, video, **kwargs)
        with patch.object(SceneManager, 'detect_scenes', transient):
            resumed = phase1.run_phase1(self.cfg)
        self.assertEqual(len(calls), 2)
        self.assertGreater(calls[1], 0)
        reference, _, _ = phase1.detect_scenes(str(self.video), str(self.root/'reference'), self.cfg['phase1']['scene'])
        fields = lambda rows: [(r['start'], r['end'], r.get('black_screen',False), r['frame_times']) for r in rows]
        self.assertEqual(fields(resumed['scenes']), fields(reference))
        marker, = (Path(self.cfg['tmp_dir'])/'checkpoints/phase1').glob('*/scan_complete.json')
        self.assertEqual(len(read_json(marker)['attempts']), 2)


    def test_persistent_early_eof_never_marks_scan_complete(self):
        scan = SceneManager.detect_scenes
        def truncated(manager, video, **kwargs):
            return scan(manager, video, end_time=FrameTimecode(35, 10), **kwargs)
        with patch.object(SceneManager, 'detect_scenes', truncated):
            with self.assertRaisesRegex(RuntimeError, 'reuse'):
                phase1.run_phase1(self.cfg)
        checkpoint = Path(self.cfg['tmp_dir'])/'checkpoints/phase1'
        self.assertFalse(list(checkpoint.glob('*/scan_complete.json')))
        failure, = checkpoint.glob('*/scan_incomplete.json')
        self.assertEqual(len(read_json(failure)['attempts']), 2)
        self.assertLess(read_json(failure)['attempts'][-1]['end_frame'], 120)


    def test_images_are_saved_before_failure_and_sampling_change_reuses_scan(self):
        write_image = phase1.write_image_unicode
        count = 0
        def fail_second(*args):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError('interrupted image write')
            return write_image(*args)
        with patch.object(phase1, 'write_image_unicode', side_effect=fail_second):
            with self.assertRaises(OSError):
                phase1.run_phase1(self.cfg)
        partial = read_json(self.cfg['paths']['scenes'])
        self.assertFalse(partial['phase1_checkpoint']['complete'])
        self.assertEqual(sum(len(r.get('frames', [])) for r in partial['scenes']), 1)
        first_image, = Path(self.cfg['tmp']['frames']).glob('*.jpg')
        timestamp = first_image.stat().st_mtime_ns
        with patch.object(SceneManager, 'detect_scenes', side_effect=AssertionError('scan should be saved')):
            completed = phase1.run_phase1(self.cfg)
            self.assertEqual(first_image.stat().st_mtime_ns, timestamp)
            self.cfg['phase1']['scene']['images_per_scene'] = 4
            self.assertFalse(phase_status(self.cfg, 1)['done'])
            changed = phase1.run_phase1(self.cfg)
        self.assertGreater(sum(len(r['frames']) for r in changed['scenes']),
                           sum(len(r['frames']) for r in completed['scenes']))


class VlmCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.cfg = make_config(str(self.root / 'source.mkv'), workdir=str(self.root))
        self.cfg['pipeline']['reuse'] = 'reuse'
        self.cfg['phase2']['vlm'].update(batch_size=1, quant_4bit=False)
        frames = Path(self.cfg['tmp']['frames'])
        frames.mkdir(parents=True)
        scenes = []
        for i in (1, 2):
            Image.new('RGB', (40, 30), 'orange').save(frames / f'scene_{i:03d}.jpg')
            scenes.append(dict(idx=i, start=i-1, end=i, frames=[f'scene_{i:03d}.jpg'],
                               frame_times=[i-1], frame_roles=['start']))
        write_json(self.cfg['paths']['scenes'], dict(video=self.cfg['video'], scenes=scenes, stats={}))
        self.silent = contextlib.redirect_stdout(io.StringIO())
        self.silent.__enter__()

    def tearDown(self):
        self.silent.__exit__(None, None, None)
        self.temp.cleanup()

    def batches(self, work, *args, **kwargs):
        for item in work:
            category = 'gameplay' if item[1]['idx'] == 1 else 'game_ui'
            yield [item], [json.dumps(dict(category=category, subtype='general', reason='test'))], None

    def test_partial_inference_reuses_only_saved_items_and_config_changes_invalidate(self):
        def interrupted(work, *args, **kwargs):
            yield next(self.batches(work))
            raise KeyboardInterrupt()
        with patch.object(phase2, 'load_vlm_model', return_value=(None, None, None, None)), \
                patch('pipeline.vlm_batch.infer_scene_batches', side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                phase2.run_phase2(self.cfg)
        partial = read_json(self.cfg['paths']['scenes'])
        self.assertEqual(partial['scenes'][0]['category'], 'gameplay')
        self.assertFalse(phase_status(self.cfg, 2)['done'])
        with patch.object(phase2, 'load_vlm_model', return_value=(None, None, None, None)), \
                patch('pipeline.vlm_batch.infer_scene_batches', side_effect=self.batches) as infer:
            result = phase2.run_phase2(self.cfg)
            self.assertEqual([x[1]['idx'] for x in infer.call_args.args[0]], [2])
        self.assertTrue(phase_status(self.cfg, 2)['done'])
        with patch.object(phase2, 'load_vlm_model', side_effect=AssertionError('must skip')):
            phase2.run_phase2(self.cfg)
        self.cfg['phase2']['vlm']['max_new_tokens'] += 1
        self.assertFalse(phase_status(self.cfg, 2)['done'])
        with patch.object(phase2, 'load_vlm_model', return_value=(None, None, None, None)), \
                patch('pipeline.vlm_batch.infer_scene_batches', side_effect=self.batches) as infer:
            phase2.run_phase2(self.cfg)
            self.assertEqual(len(infer.call_args.args[0]), 2)

    def test_inference_errors_are_not_completed_checkpoints(self):
        def failures(work, *args, **kwargs):
            yield work, None, 'failure'
        with patch.object(phase2, 'load_vlm_model', return_value=(None, None, None, None)), \
                patch('pipeline.vlm_batch.infer_scene_batches', side_effect=failures):
            with self.assertRaisesRegex(RuntimeError, 'reuse'):
                phase2.run_phase2(self.cfg)
        self.assertFalse(phase_status(self.cfg, 2)['done'])
        with patch.object(phase2, 'load_vlm_model', return_value=(None, None, None, None)), \
                patch('pipeline.vlm_batch.infer_scene_batches', side_effect=self.batches) as infer:
            phase2.run_phase2(self.cfg)
            self.assertEqual(len(infer.call_args.args[0]), 2)

    def test_response_disk_error_aborts_and_can_resume(self):
        failure = PermissionError('response file locked')
        real_write = phase2.write_json
        def fail_response(path, *args, **kwargs):
            if Path(path).parent.name == 'vlm_responses':
                raise failure
            return real_write(path, *args, **kwargs)
        with patch.object(phase2, 'load_vlm_model', return_value=(None, None, None, None)), \
                patch('pipeline.vlm_batch.infer_scene_batches', side_effect=self.batches), \
                patch.object(phase2, 'write_json', side_effect=fail_response):
            with self.assertRaises(PermissionError) as caught:
                phase2.run_phase2(self.cfg)
        self.assertIs(caught.exception, failure)
        self.assertFalse(phase_status(self.cfg, 2)['done'])
        with patch.object(phase2, 'load_vlm_model', return_value=(None, None, None, None)), \
                patch('pipeline.vlm_batch.infer_scene_batches', side_effect=self.batches):
            phase2.run_phase2(self.cfg)
        self.assertTrue(phase_status(self.cfg, 2)['done'])

    def test_interruption_after_sample_split_does_not_duplicate_children(self):
        data = read_json(self.cfg['paths']['scenes'])
        scene = data['scenes'][0]
        Image.new('RGB', (40, 30), 'blue').save(Path(self.cfg['tmp']['frames']) / 'second.jpg')
        scene.update(frames=scene['frames'] + ['second.jpg'], frame_times=[0, .5], frame_roles=['start', 'midpoint'])
        write_json(self.cfg['paths']['scenes'], data)
        self.cfg['phase2']['vlm']['image_dedup_enabled'] = False
        def interrupted(work, *args, **kwargs):
            yield [work[0]], [json.dumps(dict(frame_results=[dict(category='game_ui'), dict(category='gameplay')]))], None
            raise KeyboardInterrupt()
        with patch.object(phase2, 'load_vlm_model', return_value=(None, None, None, None)), \
                patch('pipeline.vlm_batch.infer_scene_batches', side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                phase2.run_phase2(self.cfg)
        with patch.object(phase2, 'load_vlm_model', return_value=(None, None, None, None)), \
                patch('pipeline.vlm_batch.infer_scene_batches', side_effect=self.batches) as infer:
            result = phase2.run_phase2(self.cfg)
            self.assertEqual([item[1]['idx'] for item in infer.call_args.args[0]], [2])
        self.assertEqual([(r['start'], r['end']) for r in result['scenes']], [(0, .5), (.5, 1), (1, 2)])
        self.assertTrue(phase_status(self.cfg, 2)['done'])


class PublicationTests(unittest.TestCase):
    def test_ordered_audio_parts_have_a_reusable_signature(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / name for name in ('part1.wav', 'part2.wav')]
            for path in paths:
                path.write_bytes(b'original')
            before = fingerprint(identity(paths))
            self.assertEqual(before, fingerprint(identity([str(p) for p in paths])))
            self.assertNotEqual(before, fingerprint(identity(list(reversed(paths)))))
            paths[1].write_bytes(b'changed audio part')
            self.assertNotEqual(before, fingerprint(identity(paths)))

    def test_failed_atomic_write_preserves_previous_json(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'result.json'
            write_json(path, {'old': True})
            with patch('pipeline.common.json.dump', side_effect=RuntimeError('interrupted')):
                with self.assertRaises(RuntimeError):
                    write_json(path, {'new': True})
            self.assertEqual(read_json(path), {'old': True})

    def test_background_publication_keeps_latest_snapshot_and_joins_on_error(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'result.json'
            with self.assertRaises(KeyboardInterrupt):
                with ResultPublisher(path) as publisher:
                    for n in range(20):
                        publisher.submit({'n': n})
                    raise KeyboardInterrupt()
            self.assertEqual(read_json(path), {'n': 19})

    def test_asr_restarts_after_last_committed_batch(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            count = 0
            def transcribe(model, data, language, beam):
                nonlocal count
                count += 1
                if count == 2:
                    raise KeyboardInterrupt()
                return [{'start': 0, 'end': 1, 'text': 'sample'}]
            kwargs = dict(model=None, data=np.ones(16000*8, dtype=np.float32), sr=16000,
                          segs=[(0, 1), (4, 5)], pad=0, language='zh', beam_size=5,
                          asr_tmp=folder, tag='voice', pack_gap=0, batch_size=1, checkpoint_key='same-source')
            with patch.object(phase3, 'transcribe_wav', side_effect=transcribe):
                with self.assertRaises(KeyboardInterrupt):
                    phase3.transcribe_segments(**kwargs)
            with patch.object(phase3, 'transcribe_wav', return_value=[{'start': 0, 'end': 1, 'text': 'second'}]) as call:
                rows = phase3.transcribe_segments(**kwargs)
            self.assertEqual(call.call_count, 1)
            self.assertEqual([r['start'] for r in rows], [0, 4])


if __name__ == '__main__':
    unittest.main()
