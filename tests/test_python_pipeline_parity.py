"""Exercise the real Python task GUI against the native-compatible settings protocol."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from pipeline import gui
from pipeline.runtime_settings import PHASE3_TASK_SETTINGS, TASK_SETTINGS


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class PythonPipelineParityTests(unittest.TestCase):
    def setUp(self):
        try:
            self.window = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display required: {exc}")
        self.window.withdraw()
        self.addCleanup(self.close_window)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.globals = self.folder / "settings.json"
        self.globals.write_text(json.dumps({"workspace_root": str(self.folder), "py": sys.executable,
                                           "auto_preview": False, "auto_open": False,
                                           "p1": True, "p2": False, "p3": False, "vlm_batch": "2",
                                           "extra": "phase2.vlm.batch_size=2"}), encoding="utf-8")
        self.temp_settings = patch.object(gui, "SETTINGS", self.globals)
        self.temp_settings.start()
        self.addCleanup(self.temp_settings.stop)
        self.video = self.folder / "episode.mkv"
        self.workdir = self.folder / "custom output"
        self.make_video(self.video)

    def close_window(self):
        if not hasattr(self, "app"):
            self.window.destroy()
        elif self.window.winfo_exists():
            self.app._on_close()

    def make_video(self, destination):
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc2=s=320x180:d=2:r=12", "-f", "lavfi", "-i", "sine=f=440:d=2",
                        "-f", "lavfi", "-i", "sine=f=880:d=2", "-map", "0:v", "-map", "1:a",
                        "-map", "2:a", "-c:v", "libx264", "-threads", "1", "-c:a", "pcm_s16le",
                        str(destination)], check=True, capture_output=True, timeout=20)

    def wait(self, predicate, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.window.update()
            if predicate():
                return
            time.sleep(.025)
        log = self.app.log.get("1.0", "end")
        self.fail(f"Tk operation timed out: {self.app.task_status.cget('text')}\n{log}")

    def launch(self):
        self.app = gui.App(self.window, video=str(self.video), workdir=str(self.workdir))
        self.wait(lambda: not self.app.probing_tracks)
        self.assertEqual(self.app.track_count, 2)

    def native(self, **request):
        result = subprocess.run([sys.executable, "-m", "pipeline.native_pipeline"], text=True,
                                input=json.dumps(request) + "\n", capture_output=True, timeout=20,
                                env={**os.environ, "HIGHLIGHT_SETTINGS_FILE": str(self.globals)})
        self.assertEqual(result.returncode, 0, result.stderr)
        records = [json.loads(row) for row in result.stdout.splitlines()]
        self.assertNotIn("error", [row["kind"] for row in records], records)
        return records[-1]

    def test_saved_settings_roundtrip_between_native_bridge_and_tk(self):
        result = str(self.workdir / "result")
        self.native(action="save-task", result=result, values={
            "video": str(self.video), "vlm_batch": "5", "scene_sample_fps": "11",
            "p3": True, "game_track": "1", "voice_track": "0",
            "extra": "phase3.asr.pack_gap=7",
        })
        self.launch()
        self.assertIn("已载入任务配置", self.app.task_status.cget("text"))
        self.assertEqual(self.app.v["vlm_batch"].get(), "5")
        self.assertEqual(self.app.track_boxes["game_track"].current(), 1)
        self.assertTrue(self.app.v["p3"].get())

        before = self.globals.read_bytes()
        self.app.v["scene_sample_fps"].set("13")
        self.app.btn_save_task.invoke()
        self.wait(lambda: not self.app.saving_task)
        restored = self.native(action="defaults", result=result, video=str(self.video))
        self.assertEqual(restored["values"]["scene_sample_fps"], "13")
        self.assertEqual(restored["values"]["voice_track"], "0")
        self.assertEqual(restored["values"]["extra"], "phase3.asr.pack_gap=7")
        self.assertEqual(self.globals.read_bytes(), before)

        second = self.folder / "different.mkv"
        shutil.copy(self.video, second)
        self.app.v["video"].set(str(second))
        self.app.v["workdir"].set(str(self.folder / "other output"))
        self.wait(lambda: not self.app.probing_tracks)
        self.assertEqual(self.app.v["vlm_batch"].get(), "2")
        self.assertFalse(self.app.v["p3"].get())
        self.assertIn("使用全局默认配置", self.app.task_status.cget("text"))

    def test_run_and_task_controls_use_native_labels_and_keep_stable_ids(self):
        self.launch()
        controls = (self.app.btn_start, self.app.btn_stop, self.app.btn_save_task)
        self.assertEqual([control.cget("text") for control in controls], ["开始执行", "停止", "保存任务配置"])
        self.assertEqual(controls[0].master.pack_slaves()[:3], list(controls))

        def children(widget):
            for child in widget.winfo_children():
                yield child
                yield from children(child)

        choices = next(control for control in children(self.window) if control.winfo_class() == "TCombobox"
                       and control.cget("values") == ("校验设置并续跑", "强制重跑"))
        self.assertEqual(choices.get(), "校验设置并续跑")
        choices.current(1)
        choices.event_generate("<<ComboboxSelected>>")
        self.window.update()
        self.assertEqual(self.app.v["reuse"].get(), "redo")
        self.app.v["reuse"].set("reuse")
        self.assertEqual(choices.get(), "校验设置并续跑")

    def test_legacy_restore_then_save_rejects_duplicate_tracks(self):
        self.workdir.mkdir()
        legacy = self.workdir / PHASE3_TASK_SETTINGS
        legacy.write_text(json.dumps({"schema_version": 1, "video": str(self.video), "values": {
            "asr_batch": "8", "extra": "phase3.asr.pack_gap=6"
        }}), encoding="utf-8")
        self.launch()
        self.assertEqual(self.app.v["asr_batch"].get(), "8")
        self.assertEqual(self.app.v["vlm_batch"].get(), "2")
        self.app.v["p3"].set(True)
        self.app.v["voice_track"].set(self.app.v["game_track"].get())
        with patch.object(gui.messagebox, "showerror") as error:
            self.app.btn_save_task.invoke()
            self.assertIn("不同的游戏轨和人声轨", error.call_args.args[1])
        self.assertFalse((self.workdir / TASK_SETTINGS).is_file())
        self.app.v["voice_track"].set("1")
        self.app.btn_save_task.invoke()
        self.wait(lambda: not self.app.saving_task)
        data = json.loads((self.workdir / TASK_SETTINGS).read_bytes())
        self.assertIn("phase3.asr.pack_gap=6", data["values"]["extra"])
        self.assertEqual(data["values"]["asr_batch"], "8")
        self.assertTrue(legacy.is_file())

    def test_start_runs_real_phase_one_and_records_success(self):
        try:
            import cv2  # noqa: F401
            import scenedetect  # noqa: F401
        except ImportError:
            self.skipTest("OpenCV and PySceneDetect required for phase 1")
        self.launch()
        self.app.v["reuse"].set("redo")
        with patch.object(gui.messagebox, "showinfo") as done:
            self.app.btn_start.invoke()
            self.assertTrue(self.app.running)
            self.assertTrue(self.app.btn_save_task.instate(["disabled"]))
            self.assertTrue(self.app.extra.cget("state") == "disabled")
            self.app._on_close()
            self.assertIn("请先停止", self.app.task_status.cget("text"))
            self.wait(lambda: not self.app.running)
            self.assertTrue(done.called, self.app.log.get("1.0", "end"))
        self.assertIsNone(self.app.proc)
        self.assertTrue((self.workdir / "result" / "scenes.json").is_file())
        saved = json.loads((self.workdir / TASK_SETTINGS).read_bytes())["values"]
        self.assertEqual(saved["reuse"], "redo")
        [receipt] = (self.folder / ".workbench_tasks").glob("*.json")
        self.assertEqual(json.loads(receipt.read_bytes())["result"], str(self.workdir / "result"))
        self.assertEqual(self.app.extra.cget("state"), "normal")
        self.assertNotIn("reuse", json.loads(self.globals.read_bytes()))

    def test_stop_terminates_child_without_recording_success(self):
        self.launch()
        command = [sys.executable, "-u", "-c", "import time; print('ready'); time.sleep(30)"]
        with patch.object(gui, "task_jobs", return_value=[("阶段1", command)]):
            self.app.btn_start.invoke()
            self.wait(lambda: "ready\n" in self.app.log.get("1.0", "end") and self.app.proc is not None)
            child = self.app.proc
            self.app.btn_stop.invoke()
            self.assertTrue(self.app.btn_stop.instate(["disabled"]))
            self.wait(lambda: not self.app.running)
        self.assertIsNotNone(child.poll())
        self.assertIn("中断", self.app.lbl_total.cget("text"))
        self.assertNotIn("完成 ·", self.app.lbl_total.cget("text"))
        self.assertFalse((self.folder / ".workbench_tasks").exists())
