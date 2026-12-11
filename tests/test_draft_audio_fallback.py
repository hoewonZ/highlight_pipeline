"""Draft generation always prepares independent audio unless explicitly disabled."""
import json
from pathlib import Path
import subprocess
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

from pipeline.jianying_gui import DraftGenerator


class DraftAudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = DraftGenerator(self.root, workspace=self.temp.name)
        self.snapshot = {'video': 'source.mkv', 'audio_streams': (1, 2),
                         'use_default_audio': False, 'game_volume': 75, 'mic_volume': 120}

    def tearDown(self):
        self.app.close()
        self.temp.cleanup()

    def test_prepares_tracks_and_applies_volumes_even_with_legacy_skip_flags(self):
        # Old saved settings must not silently disable extraction or volume settings.
        snapshot = dict(self.snapshot, skip_uncached_audio=True, audio_fallback=True)
        paths = [Path('game.m4a'), Path('mic.m4a')]
        with patch.object(self.app, '_extract_audio_tracks', return_value=paths) as extract:
            tracks = self.app._prepare_draft_audio(snapshot)
        extract.assert_called_once_with('source.mkv', (1, 2), self.app._set_generation_status, None)
        self.assertEqual([t['volume'] for t in tracks], [.75, 1.2])
        self.assertEqual([t['path'] for t in tracks], [str(p) for p in paths])
        self.assertEqual([t['role'] for t in tracks], ['game', 'player'])

    def test_reordered_source_tracks_are_saved_and_used_by_the_correct_roles(self):
        source = Path(self.temp.name) / 'reordered.mkv'
        subprocess.run(
            ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=32x32:d=1',
             '-f', 'lavfi', '-i', 'sine=440:d=1', '-f', 'lavfi', '-i', 'sine=660:d=1',
             '-f', 'lavfi', '-i', 'sine=880:d=1', '-map', '0:v', '-map', '1:a', '-map', '2:a',
             '-map', '3:a', '-c:v', 'mpeg4', '-c:a', 'aac', '-metadata:s:a:0', 'title=Microphone',
             '-metadata:s:a:1', 'title=Aux', '-metadata:s:a:2', 'title=Game', str(source)], check=True)
        self.app.video.set(str(source))
        self.assertEqual(self.app.audio_streams, [1, 2])
        game_box, mic_box = self.app.audio_source_boxes
        self.assertIn('Game', game_box.cget('values')[2])

        labels = source.parent / 'tmp' / 'preview_audio' / 'labels.json'
        labels.parent.mkdir(parents=True)
        labels.write_text(json.dumps({'3': '游戏音', '1': '麦克风', '2': '游戏音 + 麦克风'}), encoding='utf-8')
        self.app.audio_sources[self.app._audio_source_key()] = [1, 2]  # legacy selection
        self.app._refresh_audio_source_preferences()
        self.assertEqual(self.app.audio_streams, [3, 1])
        self.assertTrue(all(box.instate(['disabled']) for box in self.app.audio_source_boxes))
        self.app.follow_phase3_audio_check.invoke()
        self.assertEqual(self.app.audio_streams, [1, 2])
        mic_box.current(0)
        self.app._audio_source_selected(1)
        self.assertEqual(self.app.audio_streams, [2, 1])
        game_box.current(2)
        self.app._audio_source_selected(0)
        self.assertEqual(self.app.audio_streams, [3, 1])
        settings = json.loads(self.app.workspace_config.read_text(encoding='utf-8'))
        self.assertEqual(list(settings['audio_sources'].values()), [[3, 1]])

        self.app.close()
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = DraftGenerator(self.root, workspace=self.temp.name)
        self.assertEqual(self.app.audio_streams, [3, 1])
        self.app.use_default_audio.set(True)
        self.app._default_audio_changed()
        self.assertTrue(all(box.instate(['disabled']) for box in self.app.audio_source_boxes))
        self.app.use_default_audio.set(False)
        self.app._default_audio_changed()
        self.assertTrue(all(box.instate(['readonly']) for box in self.app.audio_source_boxes))

        snapshot = dict(self.snapshot, video=str(source), audio_streams=tuple(self.app.audio_streams))
        tracks = self.app._prepare_draft_audio(snapshot)
        self.assertEqual([track['role'] for track in tracks], ['game', 'player'])
        def packets(path, selector):
            return subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path), '-map', selector,
                                            '-c:a', 'copy', '-f', 'adts', '-'])

        for track, stream in zip(tracks, (3, 1)):
            self.assertEqual(packets(track['path'], '0:a:0'), packets(source, f'0:{stream}'))

        other = source.with_name('different-order.mkv')
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(source), '-map', '0:v', '-map', '0:3',
                        '-map', '0:2', '-map', '0:1', '-c', 'copy', str(other)], check=True)
        self.app.preview_data = {'video': str(source)}
        self.app.video.set(str(other))
        self.assertEqual(self.app.audio_streams, [1, 2])
        self.app.audio_source_boxes[1].current(2)
        self.app._audio_source_selected(1)
        cache_dir = self.app._draft_audio_cache_dir(other, str(source))
        tracks = self.app._prepare_draft_audio(dict(snapshot, video=str(other), audio_cache_dir=cache_dir,
                                                     audio_streams=tuple(self.app.audio_streams)))
        for track, stream in zip(tracks, (1, 3)):
            self.assertEqual(packets(track['path'], '0:a:0'), packets(other, f'0:{stream}'))
        self.app.video.set(str(source))
        self.assertEqual(self.app.audio_streams, [3, 1])
        self.assertFalse(self.app.follow_phase3_audio.get())

        labels.write_text(json.dumps({'2': '混合音轨'}), encoding='utf-8')
        self.app.follow_phase3_audio_check.invoke()
        self.assertTrue(self.app.follow_phase3_audio.get())
        settings = json.loads(self.app.workspace_config.read_text(encoding='utf-8'))
        self.assertNotIn(self.app._audio_source_key(), settings['manual_audio_sources'])
        self.assertEqual(self.app.audio_streams, [2])
        self.assertTrue(self.app.cut_dialogue_audio_check.instate(['disabled']))
        mixed = self.app._prepare_draft_audio(dict(snapshot, audio_streams=(2,), phase3_mixed_audio=True))
        self.assertEqual([(track['role'], track['volume']) for track in mixed], [('mixed', 1.0)])
        self.assertEqual(packets(mixed[0]['path'], '0:a:0'), packets(source, '0:2'))

    def test_low_volume_settings_are_persisted(self):
        self.assertFalse(self.app.hide_low_volume.get())
        self.app.hide_low_volume.set(True)
        self.app.low_volume_threshold.set('-38')
        self.app.save_workspace_config()
        saved = json.loads(self.app.workspace_config.read_text(encoding='utf-8'))
        self.assertTrue(saved['hide_low_volume'])
        self.assertEqual(saved['low_volume_threshold'], '-38')

    def test_explicit_default_audio_skips_extraction(self):
        with patch.object(self.app, '_extract_audio_tracks') as extract:
            self.assertEqual(self.app._prepare_draft_audio(dict(self.snapshot, use_default_audio=True)), [])
        extract.assert_not_called()

    def test_dialogue_audio_options_persist_and_disable_padding(self):
        self.assertTrue(self.app.cut_dialogue_audio.get())
        self.assertEqual(self.app.audio_pre_ms.get(), '100')
        self.assertEqual(self.app.audio_post_ms.get(), '100')
        self.assertEqual(self.app.game_volume.get(), '50')
        self.assertEqual(self.app.mic_volume.get(), '130')
        self.assertTrue(self.app.cut.get())
        self.app.cut_dialogue_audio.set(False)
        self.app.audio_pre_ms.set('200')
        self.app.audio_post_ms.set('350')
        self.app._default_audio_changed()
        self.assertTrue(all(str(box.cget('state')) == 'disabled' for box in self.app.audio_padding_boxes))
        saved = json.loads(self.app.workspace_config.read_text(encoding='utf-8'))
        self.assertFalse(saved['cut_dialogue_audio'])
        self.assertEqual((saved['audio_pre_ms'], saved['audio_post_ms']), ('200', '350'))
        self.app.cut_dialogue_audio.set(True)
        self.app._default_audio_changed()
        self.assertTrue(all(str(box.cget('state')) == 'normal' for box in self.app.audio_padding_boxes))
        self.app.use_default_audio.set(True)
        self.app._default_audio_changed()
        self.assertEqual(str(self.app.cut_dialogue_audio_check.cget('state')), 'disabled')
        self.assertTrue(all(str(box.cget('state')) == 'disabled' for box in self.app.audio_padding_boxes))


if __name__ == '__main__':
    unittest.main()
