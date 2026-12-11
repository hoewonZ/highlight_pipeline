import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from pipeline import draft_export


class DraftExportProgressTests(unittest.TestCase):
    def test_preflight_milestone_does_not_hide_export_error(self):
        with patch.object(draft_export, "ensure_jianying_closed", side_effect=RuntimeError("stop")):
            events = []
            with self.assertRaisesRegex(RuntimeError, "stop"):
                draft_export.export_draft(None, None, None, None, {}, events.append)
            self.assertEqual(events, ["检查草稿设置"])

    def test_cli_stdout_stays_json_and_no_progress_without_opt_in(self):
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "sample.mp4"
            video.touch()
            request = {
                "action": "export", "workspace": directory, "video": str(video),
                "preview": {"tracks": [{"id": "p"}]}, "track_id": "p",
                "settings": {}, "name": "test",
            }
            for enabled in (False, True):
                with self.subTest(enabled=enabled):
                    result = subprocess.run(
                        [sys.executable, "-m", "pipeline.draft_export"],
                        input=json.dumps({**request, "progress": enabled}),
                        capture_output=True, text=True, encoding="utf-8", timeout=10,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("error", json.loads(result.stdout))
                    self.assertEqual("[draft-progress] 检查草稿设置" in result.stderr, enabled)
