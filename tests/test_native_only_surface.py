from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class NativeOnlySurfaceTests(unittest.TestCase):
    def test_python_ui_and_html_entry_modules_are_absent(self):
        for relative in (
            "timeline.html",
            "pipeline/timeline.html",
            "pipeline/gui.py",
            "pipeline/jianying_gui.py",
            "pipeline/player_settings_gui.py",
            "pipeline/cover_editor.py",
            "pipeline/audio_check.py",
            "pipeline/color_swatches.py",
        ):
            with self.subTest(path=relative):
                self.assertFalse((ROOT / relative).exists())

    def test_native_python_services_do_not_import_tk(self):
        for relative in (
            "pipeline/task_backend.py",
            "pipeline/native_pipeline.py",
            "pipeline/jianying_runtime.py",
            "pipeline/draft_export.py",
            "pipeline/mkv_merge.py",
            "pipeline/preview.py",
        ):
            source = (ROOT / relative).read_text(encoding="utf-8")
            with self.subTest(path=relative):
                self.assertNotIn("tkinter", source)

    def test_runtime_manifest_uses_headless_opencv_without_duplicate_torch(self):
        manifest = (ROOT / "requirements-gpu.txt").read_text(encoding="utf-8")
        self.assertIn("opencv-python-headless", manifest)
        self.assertNotIn("opencv-python>=", manifest)
        self.assertNotRegex(manifest, r"(?m)^(torch|torchvision|torchaudio)==")


if __name__ == "__main__":
    unittest.main()
