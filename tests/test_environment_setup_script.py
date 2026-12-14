import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("powershell.exe")


@unittest.skipUnless(POWERSHELL and os.name == "nt", "Windows PowerShell required")
class EnvironmentSetupScriptTests(unittest.TestCase):
    def test_offline_test_runs_without_python_and_does_not_change_files(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pipeline").mkdir()
            (root / "scripts").mkdir()
            for name in ("scripts/Setup-Video-Environment.ps1", "requirements-gpu.txt", "requirements-lock-gpu.txt",
                         "requirements-paraformer.txt", "requirements-jianying.txt", "pipeline/bootstrap_runtime.py"):
                shutil.copy(ROOT / name, root / name)
            settings = root / ".gui_settings.json"
            settings.write_text(json.dumps({"asr_backend": "paraformer", "device": "cpu"}))
            env = dict(os.environ, PATH=str(root), HIGHLIGHT_SETTINGS_FILE=str(settings))
            before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            process = subprocess.run(
                [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File",
                 str(root / "scripts" / "Setup-Video-Environment.ps1"), "-Mode", "Test"],
                env=env, cwd=root, capture_output=True, encoding="utf-8", timeout=30,
            )
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertIn("Download signed Python installer", process.stdout)
            self.assertIn("Download FFmpeg and verify its SHA256", process.stdout)
            self.assertIn("whl/cpu", process.stdout)
            self.assertIn('"paraformer_model"', process.stdout)
            self.assertEqual({p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}, before)
            self.assertFalse((root / ".venv-gpu").exists())
            self.assertFalse((root / "runtime").exists())

            (root / "requirements-gpu.txt").write_text("invalid dependency = 1")
            invalid = subprocess.run(process.args, env=env, cwd=root, capture_output=True,
                                     encoding="utf-8", timeout=30)
            self.assertNotEqual(invalid.returncode, 0)
            self.assertIn("invalid dependency declaration", invalid.stderr)
