import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pipeline import native_pipeline as native
from pipeline.runtime_settings import PHASE3_TASK_SETTINGS, TASK_SETTINGS
from pipeline.workbench import project_updated


class NativeTaskSettingsTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.video = self.root / "episode.mkv"
        self.video.touch()
        self.globals = self.root / "gui.json"
        settings = patch.object(native, "SETTINGS", str(self.globals))
        settings.start()
        self.addCleanup(settings.stop)
        self.global_defaults = {
            "workspace_root": str(self.root / "tasks"), "model_root": str(self.root / "models"),
            "game_track": "0", "voice_track": "1", "asr_batch": "4", "vlm_batch": "2",
            "extra": "phase2.vlm.batch_size=2\nphase3.asr.pack_gap=3",
        }
        self.write_defaults()

    def write_defaults(self, **changes):
        self.globals.write_text(json.dumps(self.global_defaults | changes), encoding="utf-8")

    def handle(self, request, audio_tracks=None):
        messages = []
        with patch.object(native, "read_command", return_value=json.dumps(request)), \
             patch.object(native, "audio_tracks", return_value=audio_tracks or ["game", "voice", "third"]), \
             patch.object(native, "emit", side_effect=lambda kind, **data: messages.append((kind, data))):
            native.main()
        return messages

    def test_save_load_and_isolate_global_and_new_task(self):
        request = {"action": "defaults", "video": str(self.video)}
        [(_, fresh)] = self.handle(request)
        self.assertFalse(fresh["task_saved"])
        self.assertEqual(fresh["values"]["asr_batch"], "4")
        before = self.globals.read_bytes()
        [(kind, saved)] = self.handle({
            "action": "save-task",
            "values": {"video": str(self.video), "voice_track": "2", "asr_batch": "8", "vlm_batch": "7",
                       "scene_sample_fps": "10", "reuse": "redo",
                       "extra": "--set phase3.asr.pack_gap=7\nphase2.vlm.batch_size=7"},
        })
        self.assertEqual(kind, "task-saved")
        self.assertEqual(self.globals.read_bytes(), before)
        self.assertEqual(Path(saved["path"]), self.root / "tasks" / "episode" / TASK_SETTINGS)
        self.assertEqual(Path(fresh["result"]), Path(saved["path"]).parent / "result")
        self.assertTrue(project_updated(Path(saved["path"]).parent / "result"))

        self.write_defaults(asr_batch="9", voice_track="1", vlm_batch="5",
                            extra="phase2.vlm.batch_size=5\nphase3.asr.pack_gap=5")
        [(_, restored)] = self.handle(request)
        self.assertTrue(restored["task_saved"])
        self.assertEqual(restored["values"]["asr_batch"], "8")
        self.assertEqual(restored["values"]["voice_track"], "2")
        self.assertEqual(restored["values"]["vlm_batch"], "7")
        self.assertEqual(restored["values"]["scene_sample_fps"], "10")
        self.assertEqual(restored["values"]["reuse"], "redo")
        self.assertEqual(restored["values"]["extra"], "--set phase3.asr.pack_gap=7\nphase2.vlm.batch_size=7")
        [(_, another)] = self.handle({"action": "defaults", "video": str(self.root / "another.mkv")})
        self.assertFalse(another["task_saved"])
        self.assertEqual(another["values"]["asr_batch"], "9")
        self.assertEqual(another["values"]["vlm_batch"], "5")

    def test_run_saves_last_valid_values_to_existing_project(self):
        result = self.root / "existing" / "result"
        changes = {"video": str(self.video), "voice_track": "2", "p1": False, "p2": False, "p3": True}
        request = {"action": "run", "values": changes, "result": str(result)}
        command = []
        workdir = result.parent

        def jobs(values, path, python, overrides):
            self.assertEqual(Path(path), workdir)
            command.extend((values["voice_track"], overrides["phase3.audio.voice_track"]))
            return []

        with patch.object(native, "StopSignal"), patch.object(native, "task_jobs", side_effect=jobs):
            self.handle(request)
        self.assertEqual(command, ["2", 2])
        saved = workdir / TASK_SETTINGS
        before = saved.read_bytes()
        self.assertEqual(json.loads(before)["values"]["voice_track"], "2")
        [(kind, _)] = self.handle({"action": "save-task", "result": str(result),
                                   "values": changes | {"voice_track": "9"}})
        self.assertEqual(kind, "error")
        self.assertEqual(saved.read_bytes(), before)
        [(_, restored)] = self.handle({"action": "defaults", "video": str(self.video), "result": str(result)})
        self.assertTrue(restored["task_saved"])
        self.assertEqual(restored["values"]["voice_track"], "2")
        self.assertFalse(restored["values"]["p1"])
        self.assertTrue(restored["values"]["p3"])

    def test_running_only_phases_one_and_two_saves_task_without_audio_probe(self):
        result = self.root / "existing" / "result"
        request = {"action": "run", "result": str(result), "values": {
            "video": str(self.video), "p1": True, "p2": True, "p3": False,
            "scene_sample_fps": "7", "vlm_batch": "3", "asr_batch": "8",
        }}
        with patch.object(native, "StopSignal"), patch.object(native, "task_jobs", return_value=[]), \
             patch.object(native, "audio_tracks", side_effect=AssertionError("Unexpected audio probe")), \
             patch.object(native, "read_command", return_value=json.dumps(request)), \
             patch.object(native, "emit") as emit:
            native.main()
        self.assertEqual(emit.call_args.args, ("done",))
        saved = json.loads((result.parent / TASK_SETTINGS).read_bytes())["values"]
        self.assertEqual((saved["scene_sample_fps"], saved["vlm_batch"], saved["asr_batch"]), ("7", "3", "8"))
        self.assertFalse(saved["p3"])

    def test_load_legacy_phase_three_settings_and_upgrade_on_save(self):
        result = self.root / "existing" / "result"
        result.parent.mkdir()
        legacy = result.parent / PHASE3_TASK_SETTINGS
        before = json.dumps({"schema_version": 1, "video": str(self.video),
                             "values": {"asr_batch": "6", "extra": "phase3.asr.pack_gap=7"}})
        legacy.write_text(before, encoding="utf-8")
        [(_, restored)] = self.handle({"action": "defaults", "video": str(self.video), "result": str(result)})
        self.assertTrue(restored["task_saved"])
        self.assertEqual(restored["values"]["vlm_batch"], "2")
        self.assertEqual(restored["values"]["asr_batch"], "6")
        self.assertEqual(restored["values"]["extra"], "phase2.vlm.batch_size=2\nphase3.asr.pack_gap=7")
        [(kind, _)] = self.handle({"action": "save-task", "result": str(result),
                                   "values": {"video": str(self.video), "vlm_batch": "9"}})
        self.assertEqual(kind, "task-saved")
        saved = json.loads((result.parent / TASK_SETTINGS).read_bytes())["values"]
        self.assertEqual(saved["vlm_batch"], "9")
        self.assertEqual(saved["asr_batch"], "6")
        self.assertEqual(legacy.read_text(encoding="utf-8"), before)

    def test_model_selection_comes_from_global_settings_even_for_old_tasks(self):
        self.write_defaults(vlm_model="global-vlm", asr_backend="paraformer", demucs_model="global-demucs",
                            extra='--set phase3.asr.model="global-asr"')
        result = self.root / "existing" / "result"
        settings = result.parent / TASK_SETTINGS
        settings.parent.mkdir()
        settings.write_text(json.dumps({"schema_version": 1, "video": str(self.video), "values": {
            "vlm_model": "old-vlm", "asr_backend": "whisper", "demucs_model": "old-demucs",
            "vlm_4bit": False, "extra": 'phase2.vlm.model="old-vlm"\nphase3.asr.batch_size=8',
        }}), encoding="utf-8")
        [(_, restored)] = self.handle({"action": "defaults", "video": str(self.video), "result": str(result)})
        self.assertNotIn("vlm_model", restored["values"])
        self.assertNotIn("asr_backend", restored["values"])
        self.assertEqual(restored["asr_backend"], "paraformer")
        self.assertEqual(restored["values"]["extra"], "phase3.asr.batch_size=8")
        self.assertFalse(restored["values"]["vlm_4bit"])

        request = {"action": "save-task", "result": str(result), "values": {
            "video": str(self.video), "vlm_model": "request-vlm",
            "extra": 'phase3.asr.model="request-asr"\nphase3.asr.batch_size=9',
        }}
        values, _, _, _ = native.task_inputs(request)
        self.assertEqual((values["vlm_model"], values["asr_backend"], values["demucs_model"]),
                         ("global-vlm", "paraformer", "global-demucs"))
        self.assertEqual(values["extra"], '--set phase3.asr.model="global-asr"\nphase3.asr.batch_size=9')
        [(kind, _)] = self.handle(request)
        self.assertEqual(kind, "task-saved")
        saved = json.loads(settings.read_bytes())["values"]
        self.assertNotIn("vlm_model", saved)
        self.assertNotIn("asr_backend", saved)
        self.assertEqual(saved["extra"], "phase3.asr.batch_size=9")
