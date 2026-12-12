"""Exercise the Tk draft-generator workflow while stubbing Windows-only codec and registration."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import tkinter as tk
import unittest
from unittest.mock import patch

from PIL import Image

from pipeline.jianying_gui import DraftGenerator

from tests.test_jianying_cover import wait_for_draft_save


@unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'), 'Tk requires a display')
class PythonDraftExportParityTests(unittest.TestCase):
    def setUp(self):
        self.workspace_context = tempfile.TemporaryDirectory()
        self.addCleanup(self.workspace_context.cleanup)
        self.workspace = Path(self.workspace_context.name)
        self.target = self.workspace / 'drafts'
        self.target.mkdir()
        self.preview = self.workspace / 'preview_tracks.json'
        self.preview.write_text(json.dumps({
            'schema_version': 1, 'tracks': [
                {'id': 'p1', 'name': '预览一', 'clips': []},
                {'id': 'p2', 'name': '预览二', 'clips': []},
            ]}), encoding='utf-8')
        self.root = tk.Tk()
        self.root.withdraw()
        self.stack = self.enterContext(ExitStack())
        self.error = self.stack.enter_context(patch('pipeline.jianying_gui.messagebox.showerror'))
        self.info = self.stack.enter_context(patch('pipeline.jianying_gui.messagebox.showinfo'))
        self.app = DraftGenerator(self.root, workspace=self.workspace)
        self.app.draft.set(str(self.target))
        self.app.install.set(str(self.workspace))

    def tearDown(self):
        self.app.close()

    def test_switching_previews_restores_own_cover(self):
        first = self.workspace / 'first.png'
        Image.new('RGB', (32, 32), '#C00000').save(first)
        with patch('pipeline.jianying_gui.filedialog.askopenfilename', return_value=str(first)):
            self.app._pick_cover()
        self.app.preview_track_box.current(1)
        self.app._preview_track_changed()
        self.assertEqual(self.app.cover_mode.get(), 'auto')
        self.assertEqual(self.app.cover_image.get(), '')
        self.app._keep_cover()
        self.app.preview_track_box.current(0)
        self.app._preview_track_changed()
        self.assertEqual(self.app.cover_mode.get(), 'image')
        self.assertEqual(self.app.cover_image.get(), str(first))
        self.app.preview_track_box.current(1)
        self.app._preview_track_changed()
        self.assertEqual(self.app.cover_mode.get(), 'original')
        self.error.assert_not_called()

    def test_explicit_manual_mix_uses_only_the_selected_stream(self):
        self.app.audio_stream_options = {1: '游戏', 2: '麦克风', 3: '混合'}
        self.app._refresh_audio_source_preferences()
        self.app.mixed_source_box.set('混合')
        self.app._manual_mix_selected()
        self.assertTrue(self.app._using_mixed_audio())
        self.assertEqual(self.app.audio_streams, [3])
        self.assertTrue(self.app.mic_volume_box.instate(['disabled']))
        self.app.mixed_source_box.set('不手选混合轨')
        self.app._manual_mix_selected()
        self.assertFalse(self.app._using_mixed_audio())
        self.assertEqual(self.app.audio_streams, [1, 2])

    def test_declining_overwrite_does_not_start_worker(self):
        target = self.app.project_path()
        target.mkdir()
        entry = target / 'draft_content.json'
        entry.write_text('original', encoding='utf-8')
        self.app.pending = {'id': 'unchanged'}
        with patch('pipeline.jianying_gui.messagebox.askyesno', return_value=False) as prompt,\
             patch.object(self.app, '_save_snapshot') as save:
            self.app.save_button.invoke()
        prompt.assert_called_once()
        save.assert_not_called()
        self.assertEqual(entry.read_text(encoding='utf-8'), 'original')
        self.assertFalse(self.app.saving)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'requires ffmpeg/ffprobe')
    def test_generate_and_export_button_keep_fps_and_single_line_style(self):
        video = self.workspace / 'source.mp4'
        subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
                        'color=size=320x180:rate=30:duration=3', '-c:v', 'libx264', '-threads', '1',
                        str(video)], check=True)
        self.app.video.set(str(video))
        doc = {'schema_version': 1, 'video': str(video), 'tracks': [
            {'id': 'p1', 'name': '预览一', 'clips': [
                {'track': 'scenes', 'sub': 'game', 'start': 0, 'end': 2.5},
                {'track': 'voice', 'sub': 'player', 'src': 'v1', 'start': 0.5, 'end': 1.5,
                 'label': '仅这一句', 'subtitle_override': {'size': 23, 'color': '#FF0000'}},
                {'track': 'voice', 'sub': 'player', 'src': 'v2', 'start': 1.5, 'end': 2.0,
                 'label': '保持原样'},
            ]}
        ]}
        self.preview.write_text(json.dumps(doc), encoding='utf-8')
        self.app.parse_preview()
        self.app.fps.set('25')
        self.app.target_version.set('9.0.1')
        self.app.use_default_audio.set(True)
        self.app.save_workspace_config()
        self.app.generate_button.invoke()
        def finish():
            if self.app.generating:
                self.root.after(20, finish)
            else:
                self.root.quit()
        self.root.after(20, finish)
        timeout = self.root.after(8000, self.root.quit)
        self.root.mainloop()
        self.root.after_cancel(timeout)
        self.error.assert_not_called()
        self.assertIsNotNone(self.app.pending)
        self.assertIn('导出单句字幕样式：1 条', self.app.log.get('1.0', 'end'))
        self.assertFalse(list(self.target.iterdir()), 'preview is read-only for draft directory')
        main_id = threading.get_ident()
        stages = []
        original = self.app._save_snapshot

        def observe(snapshot, progress):
            self.assertNotEqual(threading.get_ident(), main_id)
            def record(stage):
                stages.append(stage)
                progress(stage)
            return original(snapshot, record)

        with patch.object(self.app, '_save_snapshot', side_effect=observe),\
             patch('pipeline.draft_export.builder.sync_media_metadata'),\
             patch('pyJianYingDraft.JianyingDraftCryptoCodec') as codec,\
             patch('pyJianYingDraft.draft_registration.DraftFolderRegistration') as registration:
            codec.return_value.encode.side_effect = lambda s: s.encode('utf-8')
            registration.return_value.current_timestamp_us.return_value = 1
            registration.return_value.build_root_meta_entry.return_value = {}
            registration.return_value.read_root_meta_payload.return_value = {'all_draft_store': []}
            self.app.save_button.invoke()
            self.assertTrue(self.app.saving)
            wait_for_draft_save(self.app)
        self.error.assert_not_called()
        self.info.assert_called_once()
        self.assertIsNotNone(self.app.saved_output)
        raw = json.loads((self.app.saved_output / 'draft_content.json').read_text(encoding='utf-8'))
        subtitles = {json.loads(item['content'])['text']: json.loads(item['content'])['styles'][0]
                     for item in raw['materials']['texts']}
        self.assertEqual(raw['fps'], 25)
        self.assertEqual(subtitles['仅这一句']['size'], 23)
        self.assertEqual(subtitles['仅这一句']['fill']['content']['solid']['color'], [1, 0, 0])
        self.assertNotEqual(subtitles['保持原样']['size'], 23)
        self.assertEqual(stages, ['检查草稿设置', '生成封面', '写入并登记草稿'])
        self.assertFalse(self.app.open_output_button.instate(['disabled']))
