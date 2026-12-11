from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pipeline import gui
from test_audio_flow import headless_app


class PreviewTests(unittest.TestCase):
    def test_picking_video_replaces_previous_workdir_leaf(self):
        app = headless_app()
        with tempfile.TemporaryDirectory() as folder:
            app.v['workdir'].set(str(Path(folder) / '旧录像'))
            chosen = str(Path(folder) / '新录像.mkv')
            with patch.object(gui.filedialog, 'askopenfilename', return_value=chosen):
                app._pick_video()
            self.assertEqual(app.v['workdir'].get(), str(Path(folder) / '新录像'))
            self.assertEqual(app.v['video'].get(), chosen)
            self.assertEqual(app._result_dir(), str(Path(folder) / '新录像' / 'result'))

    def test_first_selection_uses_project_root_and_cancel_preserves_fields(self):
        app = headless_app()
        with patch.object(gui.filedialog, 'askopenfilename', return_value=str(Path(gui.ROOT) / '首次.mkv')):
            app._pick_video()
        self.assertEqual(app.v['workdir'].get(), str(Path(gui.ROOT) / '首次'))
        before = (app.v['video'].get(), app.v['workdir'].get())
        with patch.object(gui.filedialog, 'askopenfilename', return_value=''):
            app._pick_video()
        self.assertEqual((app.v['video'].get(), app.v['workdir'].get()), before)

if __name__ == '__main__':
    unittest.main()
