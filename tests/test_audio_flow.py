import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

import numpy as np

from pipeline.config import make_config, AUDIO_ANALYSIS_VERSION
from pipeline.checkpoints import phase3_key
from pipeline import gui, phase3, run
from pipeline.echo_cancel import preprocessing_signature


class Var:
    def __init__(self, value=None):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


def headless_app():
    app = gui.App.__new__(gui.App)
    app.v = {}
    with patch.object(gui.tk, "StringVar", Var), patch.object(gui.tk, "BooleanVar", Var):
        app._build_vars()
    app.extra = Mock()
    app.extra.get.return_value = ""
    app.v["video"].set("test.mkv")
    return app


class GuiRoutingTests(unittest.TestCase):
    def test_player_voice_switch_is_saved_for_each_video_type(self):
        from pipeline.player_voice import player_voice_count

        app = headless_app()
        for mode, default in (("game", 2), ("vlog", 0)):
            with self.subTest(mode=mode):
                app.v["video_type"].set(mode)
                self.assertEqual(player_voice_count(make_config("test.mkv", patch={
                    "phase2.vlm.video_type": mode,
                })), default)
                self.assertEqual(player_voice_count(make_config("test.mkv", patch=app._overrides())), default)
                app._player_voice_option().set(not default)
        app.v["player_voice_count"].set("3")

        with tempfile.TemporaryDirectory() as folder, patch.object(gui, "SETTINGS", Path(folder) / "settings.json"):
            app._save_settings()
            restored = headless_app()
            restored._load_settings()

        for mode, expected in (("game", 0), ("vlog", 3)):
            restored.v["video_type"].set(mode)
            self.assertEqual(player_voice_count(make_config("test.mkv", patch=restored._overrides())), expected)

    def test_formatted_phase_and_progress_logs_still_update_gui(self):
        app=headless_app()
        app.phase_t0={}
        app.phase_dur={}
        app._set_phase=Mock()
        app._complete_phase=Mock()
        app._append=Mock()
        app._parse_progress('[run] 阶段 3 准备音轨')
        app._parse_progress('########## 阶段 2 | 图片去重与VLM分类 ##########')
        self.assertEqual(set(app.phase_t0), {2, 3})
        app._complete_phase.assert_not_called()
        app._parse_progress('[p2] [1/2] #50 | 提交2图 | gameplay/general | 战斗画面')
        app._set_phase.assert_called_with(2,'1/2',50.0)
        app._parse_progress('[p2] [2/2] #2 | 提交4图 | game_ui/menu | 菜单')
        app._set_phase.assert_called_with(2,'2/2',100.0)
        app._parse_progress('[p3-asr:voice] 1/4')
        app._set_phase.assert_called_with(3,'1/4',25.0)
        app._parse_progress('[run] 阶段 2 结束 | 用时 4.50s')
        app._complete_phase.assert_called_with(2)
        app._parse_progress('[progress] ' + json.dumps(dict(phase=1, step='截图提取', current=3, total=6)))
        app._set_phase.assert_called_with(1, '截图提取 3/6', 50.0)
        app._parse_progress('[progress] ' + json.dumps(dict(phase=2, step='加载模型', current=None, total=None)))
        app._set_phase.assert_called_with(2, '加载模型', None, indeterminate=True)

    def test_short_interval_and_similarity_settings(self):
        app = headless_app()
        app.v['scene_min_sec'].set('3')
        app.v['scene_dedup_threshold'].set('0.99')
        app.v['scene_dedup_workers'].set('2')
        overrides=app._overrides()
        self.assertEqual(overrides['phase1.scene.min_scene_len_sec'],3)
        self.assertNotIn('phase1.scene.multi_image_min_sec', overrides)
        self.assertEqual(overrides['phase2.vlm.image_dedup_threshold'],.99)
        self.assertEqual(overrides['phase2.vlm.image_dedup_workers'],2)
        self.assertTrue(overrides['phase2.vlm.image_dedup_enabled'])
        for name, value in [('scene_min_sec','-1'),('scene_min_sec','nan'),
                            ('scene_dedup_threshold','0'),('scene_dedup_threshold','1.1'),
                            ('scene_dedup_workers','0'),('scene_dedup_workers','17')]:
            with self.subTest(name=name,value=value):
                old=app.v[name].get()
                app.v[name].set(value)
                with self.assertRaises(ValueError):
                    app._overrides()
                app.v[name].set(old)

    def test_vlm_hint_explains_scene_times_image_count(self):
        self.assertIn('16', gui.vlm_load_hint('4', '4'))
        self.assertIn('8 张图片', gui.vlm_load_hint('4', '2'))
        self.assertIn('选择批大小', gui.vlm_load_hint('', '4'))

    def test_track_overrides_split_and_mixed(self):
        app = headless_app()
        app.v["game_track"].set("2")
        app.v["voice_track"].set("0")
        overrides = app._overrides()
        self.assertFalse(any("speaker_cluster" in key for key in overrides))
        self.assertEqual(overrides["phase3.audio.game_track"], 2)
        self.assertEqual(overrides["phase3.audio.voice_track"], 0)
        self.assertNotIn("phase3.audio.source_track", overrides)
        app.v["mixed"].set(True)
        app.v["source_track"].set("1")
        overrides = app._overrides()
        self.assertEqual(overrides["phase3.audio.source_track"], 1)
        self.assertNotIn("phase3.audio.game_track", overrides)

    def test_probe_updates_choices_and_ignores_the_previous_video(self):
        app = headless_app()
        app.track_probe_id = 2
        app.track_boxes = {key: Mock() for key in ("game_track", "voice_track", "source_track")}
        app.track_mode, app.split_tracks, app.mixed_track, app.lbl_tracks = (Mock() for _ in range(4))
        app.v["game_track"].set("2")
        streams = [{"index": 1, "tags": {"title": "Game"}},
                   {"index": 4, "tags": {"title": "Mic"}},
                   {"index": 6, "codec_name": "aac"}]
        app._show_track_probe(1, streams, "")
        app.track_boxes["game_track"].configure.assert_not_called()
        app._show_track_probe(2, streams, "")
        app.track_boxes["game_track"].configure.assert_any_call(
            values=["第 1 轨 · Game", "第 2 轨 · Mic", "第 3 轨 · aac"])
        app.track_boxes["game_track"].current.assert_called_with(2)
        self.assertEqual(app._overrides()["phase3.audio.game_track"], 2)
        app._show_track_probe(2, streams[:1], "")
        app.track_boxes["game_track"].configure.assert_called_with(state="disabled")
        app.track_boxes["source_track"].configure.assert_called_with(state="readonly")
        self.assertEqual(app._overrides()["phase3.audio.source_track"], 0)
        app._show_track_probe(2, streams, "")
        self.assertEqual(app._overrides()["phase3.audio.game_track"], 2)

    def test_every_phase_selection_executes_only_selected_phases(self):
        for selection in itertools.product((False, True), repeat=3):
            if not any(selection):
                continue
            with self.subTest(selection=selection):
                app = headless_app()
                for n, selected in enumerate(selection, 1):
                    app.v[f"p{n}"].set(selected)
                actual = []
                for _, cmd in app._build_jobs():
                    with patch.object(sys, "argv", ["pipeline.run", *cmd[4:]]), \
                            patch.object(run, "run_phase", side_effect=lambda n, cfg: actual.append(n)), \
                            patch.object(run, "_isolated_phase",
                                         side_effect=lambda n, cfg, prepared=None, record=None: actual.append(n) or 0.0), \
                            patch.object(run, "_schedule_logger", return_value=Mock()), \
                            patch('pipeline.resource_locks.resource_lock', side_effect=lambda *a, **kw: contextlib.nullcontext()), \
                            patch.object(phase3, "prepare_phase3_inputs", return_value=("run", {}, 0.0)), \
                            contextlib.redirect_stdout(io.StringIO()):
                        run.main()
                self.assertEqual(sorted(actual), [n for n in (1, 2, 3) if selection[n - 1]])

    def test_schedule_respects_gpu_and_scene_dependencies(self):
        for vlm_device, audio_device in (("cuda", "cuda"), ("cpu", "cuda"), ("cuda", "cpu")):
            with self.subTest(vlm=vlm_device, audio=audio_device):
                cfg = make_config("test.mkv")
                cfg["phase2"]["vlm"]["device"] = vlm_device
                cfg["phase3"]["asr"]["device"] = audio_device
                cfg["phase3"]["demucs"]["device"] = audio_device
                shared_gpu = vlm_device == audio_device == "cuda"
                audio_started, audio_can_finish, audio_finished = Event(), Event(), Event()
                scene_finished = Event()
                prepared = ("run", {}, 0.0)

                def isolated(n, cfg, payload=None, record=None):
                    if n == 2:
                        return execute(n, cfg)
                    self.assertEqual((n, payload), (3, prepared))
                    audio_started.set()
                    self.assertTrue(audio_can_finish.wait(5))
                    audio_finished.set()
                    return 0.0

                def execute(n, cfg):
                    if n == 1:
                        self.assertTrue(audio_started.wait(5))
                        scene_finished.set()
                        if shared_gpu:
                            audio_can_finish.set()
                    else:
                        self.assertTrue(scene_finished.is_set())
                        self.assertEqual(audio_finished.is_set(), shared_gpu)
                        audio_can_finish.set()
                    return 0.0

                with patch.object(phase3, "prepare_phase3_inputs", return_value=prepared) as prep, \
                        patch.object(run, "_isolated_phase", side_effect=isolated), \
                        patch.object(run, "_execute_phase", side_effect=execute), \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(set(run.run_selected(1, 3, cfg)), {1, 2, 3})
                prep.assert_called_once_with(cfg)

    def test_phase3_gpu_scheduling_follows_the_work_actually_needed(self):
        cfg = make_config("test.mkv")
        p3 = cfg["phase3"]
        p3["asr"]["device"] = "cpu"
        p3["ast"]["device"] = "cuda"
        p3["voice"]["separate"] = False
        self.assertTrue(run._phase3_uses_gpu(cfg, "run"))
        self.assertFalse(run._phase3_uses_gpu(cfg, "skip"))
        self.assertFalse(run._phase3_uses_gpu(cfg, "voice_only"))

        cfg["phase2"]["vlm"]["video_type"] = "vlog"
        p3["ast"]["device"] = "cpu"
        self.assertTrue(run._phase3_uses_gpu(cfg, "run"))
        self.assertFalse(run._phase3_uses_gpu(cfg, "voice_only"))
        p3["player_voice_enabled"] = True
        self.assertTrue(run._phase3_uses_gpu(cfg, "voice_only"))

    def test_explicit_cpu_option_is_preserved(self):
        app = headless_app()
        app.v["device"].set("cpu")
        self.assertEqual(app._overrides()["phase3.asr.device"], "cpu")

    def test_scene_limit_is_passed_to_pipeline_and_validated(self):
        app = headless_app()
        self.assertEqual(app._overrides()['phase1.scene.thumbnail_workers'],2)
        app.v['scene_thumbnail_workers'].set('4')
        self.assertEqual(app._overrides()['phase1.scene.thumbnail_workers'],4)
        app.v['scene_thumbnail_workers'].set('0')
        with self.assertRaises(ValueError):
            app._overrides()
        app.v['scene_thumbnail_workers'].set('2')
        self.assertEqual(app._overrides()["phase1.scene.max_scene_len_sec"], 0)
        app.v["scene_max_sec"].set("30")
        self.assertEqual(app._overrides()["phase1.scene.max_scene_len_sec"], 30)
        app.v["scene_min_sec"].set("2")
        for invalid in ("1", "-1", "nan", "inf"):
            app.v["scene_max_sec"].set(invalid)
            with self.assertRaises(ValueError):
                app._overrides()


class AudioRoutingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.video = self.root / "two_tracks.mkv"
        subprocess.run([
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
            "sine=frequency=440:sample_rate=16000:duration=4", "-f", "lavfi", "-i",
            "sine=frequency=880:sample_rate=16000:duration=4", "-map", "0:a", "-map", "1:a",
            "-c:a", "pcm_s16le", str(self.video)], check=True, capture_output=True)
        self.cfg = make_config(str(self.video), workdir=str(self.root / "work"))
        self.p3 = self.cfg["phase3"]
        self.p3["aec"]["enabled"] = False

    def resolve(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return phase3.resolve_tracks(self.cfg, self.p3)

    def frequency(self, wav):
        data, sr = phase3.read_wav_mono(wav)
        return np.fft.rfftfreq(len(data), 1 / sr)[np.abs(np.fft.rfft(data)).argmax()]

    def test_real_ffmpeg_mapping_and_swapped_tracks(self):
        self.p3["voice"]["separate"] = False
        voice, game = self.resolve()
        self.assertAlmostEqual(self.frequency(voice), 880, delta=1)
        self.assertAlmostEqual(self.frequency(game), 440, delta=1)
        self.p3["audio"].update(game_track=1, voice_track=0)
        voice, game = self.resolve()
        self.assertAlmostEqual(self.frequency(voice), 440, delta=1)
        self.assertAlmostEqual(self.frequency(game), 880, delta=1)

    def test_split_separates_only_voice(self):
        with patch.object(phase3, "_demucs_separate", return_value=("vocals.wav", "bg.wav")) as sep:
            voice, game = self.resolve()
        self.assertEqual(voice, "vocals.wav")
        self.assertIn("voice_1_", sep.call_args.args[0])
        self.assertAlmostEqual(self.frequency(game), 440, delta=1)

    def test_mixed_separates_only_selected_source(self):
        self.p3["audio"].update(mixed=True, source_track=1)
        with patch.object(phase3, "_demucs_separate", return_value=("vocals.wav", "bg.wav")) as sep:
            self.assertEqual(self.resolve(), ("vocals.wav", "bg.wav"))
        self.assertAlmostEqual(self.frequency(sep.call_args.args[0]), 880, delta=1)
        self.assertEqual(len(list(Path(self.cfg["tmp"]["raw"]).glob("*.wav"))), 1)

    def test_invalid_and_identical_tracks_fail_before_extraction(self):
        for game, voice in ((0, 0), (-1, 1), (0, 2)):
            with self.subTest(game=game, voice=voice):
                self.p3["audio"].update(game_track=game, voice_track=voice)
                with patch.object(phase3, "prepare_audio_outputs") as extract:
                    with self.assertRaises(ValueError):
                        self.resolve()
                    extract.assert_not_called()

    def test_pipeline_order_and_output_roles(self):
        self.p3["voice"]["separate"] = False
        self.p3["player_voice_enabled"] = False
        # 历史配置不能重新启用已关闭的声纹分类。
        self.p3["speaker_cluster"] = {"enabled": True, "model": "missing-model"}
        self.p3["asr"]["device"] = "cuda"
        events = []
        batch_sizes = []
        def transcribe(*args, **kwargs):
            tag = args[8]
            events.append(tag)
            batch_sizes.append(kwargs["batch_size"])
            return [{"start": 0.2, "end": 1.2, "text": tag}]
        def classify(*args):
            events.append("ast")
            return {0: {"type": "combat", "has_speech": True, "speech_conf": 0.8,
                        "raw": "Speech", "conf": 0.8, "top": [["Speech", 0.8]]}}
        with patch.object(phase3, "load_asr", return_value=Mock()) as load, \
                patch.object(phase3, "transcribe_segments", side_effect=transcribe), \
                patch.object(phase3, "ast_classify", side_effect=classify), \
                contextlib.redirect_stdout(io.StringIO()):
            speech, sound = phase3.run_phase3(self.cfg, device="cpu")
        self.assertEqual(events, ["voice", "ast", "game"])
        self.assertEqual(batch_sizes, [4, 4])
        self.assertEqual(load.call_args.args[1], "cuda")
        self.assertEqual([s["speaker"] for s in speech["speech"]], ["player", "npc"])
        self.assertNotIn("speaker_clustering", speech)
        self.assertNotIn("n_player_speakers", speech["stats"])
        self.assertTrue(all("speaker_similarity" not in s for s in speech["speech"]))
        self.assertEqual(sound["zones"][0]["type"], "combat")

    def test_demucs_uses_current_interpreter_and_configured_model(self):
        import soundfile as sf
        source = self.root / "in.wav"
        phase3.write_wav(str(source), .1 * np.sin(np.arange(16000 * 4) / 10), 16000)
        sep = str(self.root / "sep")
        self.p3["demucs"].update(model="htdemucs_ft", device="cpu")
        calls = []
        def shell(cmd):
            calls.append(cmd)
            if "demucs" in cmd:
                base = Path(cmd[-1]).stem
                stems = Path(cmd[cmd.index("-o") + 1]) / "htdemucs_ft" / base
                stems.mkdir(parents=True)
                sf.write(stems / "vocals.wav", np.zeros((44100 * 4, 2)), 44100)
                sf.write(stems / "no_vocals.wav", np.zeros((44100 * 4, 2)), 44100)
            else:
                return subprocess.run(cmd, capture_output=True, text=True)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with patch.object(phase3, "sh", side_effect=shell):
            voice, game = phase3._demucs_separate(str(source), sep, self.p3, "voice1")
            # Identical source/model must not submit Demucs a second time.
            phase3._demucs_separate(str(source), sep, self.p3, "voice1")
        self.assertEqual(sum("demucs" in c for c in calls), 1)
        self.assertEqual(calls[1][0], sys.executable)
        self.assertEqual(calls[1][calls[1].index("--device") + 1], "cpu")
        self.assertIn("htdemucs_ft", voice)
        self.assertTrue(Path(game).exists())

    def test_redo_keeps_audio_cache_and_reuses_extraction(self):
        from pipeline.preflight import clean_phase
        self.p3["voice"]["separate"] = False
        voice, game = self.resolve()
        before = [Path(p).stat().st_mtime_ns for p in (voice, game)]
        for sub in ("aec", "sep"):
            folder = Path(self.cfg["tmp"][sub])
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "keep.txt").write_text("cached")
        clean_phase(self.cfg, 3)
        with patch.object(phase3, "sh", wraps=phase3.sh) as shell:
            self.resolve()
        self.assertFalse(any(c.args[0][0] == "ffmpeg" for c in shell.call_args_list))
        self.assertEqual(before, [Path(p).stat().st_mtime_ns for p in (voice, game)])
        for sub in ("aec", "sep"):
            self.assertTrue((Path(self.cfg["tmp"][sub]) / "keep.txt").exists())

    def test_changed_video_or_damaged_wav_is_not_reused(self):
        self.p3["voice"]["separate"] = False
        voice, game = self.resolve()
        stat = self.video.stat()
        os.utime(self.video, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1000000))
        with patch.object(phase3, "prepare_audio_outputs", wraps=phase3.prepare_audio_outputs) as extract:
            self.resolve()
        # Workspace-owned packet copies remain valid when video metadata changes.
        self.assertEqual(extract.call_count, 2)
        calls = extract.call_args_list
        raw_outputs = [str(path) for call in calls for path, _ in call.args[1]
                       if Path(path).parent == Path(self.cfg["tmp"]["raw"])]
        self.assertCountEqual(raw_outputs, [voice, game])
        self.assertTrue(all(Path(call.args[0]).parent.name != 'raw' and Path(call.args[0]) != self.video
                            for call in calls))
        Path(voice).write_bytes(b"broken")
        with patch.object(phase3, "prepare_audio_outputs", wraps=phase3.prepare_audio_outputs) as extract:
            self.resolve()
        extract.assert_called_once()
        self.assertEqual([str(path) for path, _ in extract.call_args.args[1]], [voice])
        self.assertNotEqual(Path(extract.call_args.args[0]), self.video)
        self.assertAlmostEqual(self.frequency(voice), 880, delta=1)

    def test_extracts_original_tracks_before_decoding_analysis_wavs(self):
        self.p3['voice']['separate'] = False
        original = phase3.prepare_audio_outputs
        calls = []

        def prepare(source, outputs, *args, **kwargs):
            calls.append((Path(source), list(outputs)))
            if Path(source) != self.video:
                self.assertTrue(Path(source).is_file(), '原始音轨应先完成才能转成 WAV')
            return original(source, outputs, *args, **kwargs)

        log = io.StringIO()
        with patch.object(phase3, 'prepare_audio_outputs', side_effect=prepare), contextlib.redirect_stdout(log):
            voice, game = phase3.resolve_tracks(self.cfg, self.p3)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][0], self.video)
        self.assertEqual(len(calls[0][1]), 2)
        self.assertTrue(all(args[-1] == 'copy' for _, args in calls[0][1]))
        self.assertCountEqual([str(call[1][0][0]) for call in calls[1:]], [voice, game])
        self.assertTrue(all(args[args.index('-map') + 1] == '0:a:0'
                            for _, outputs in calls[1:] for _, args in outputs))
        self.assertAlmostEqual(self.frequency(voice), 880, delta=1)
        self.assertAlmostEqual(self.frequency(game), 440, delta=1)
        self.assertIn('复制原始音轨：100%', log.getvalue())
        self.assertIn('转换 voice_1_16k_mono.wav：100%', log.getvalue())
        self.assertIn('转换 game_0_16k_mono.wav：100%', log.getvalue())

    def test_unversioned_analysis_audio_is_rebuilt_on_redo(self):
        from pipeline.preflight import clean_phase
        self.p3["voice"]["separate"] = False
        voice, game = self.resolve()
        (Path(self.cfg['tmp_dir'])/'retained_audio.json').unlink()  # Fixture predates retained-track manifests.
        for p in (voice, game):
            Path(p + ".cache.json").unlink()
        speech = Path(self.cfg["paths"]["speech"])
        speech.parent.mkdir(parents=True, exist_ok=True)
        speech.write_text(json.dumps({"video": str(self.video)}), encoding="utf-8")
        clean_phase(self.cfg, 3)
        with patch.object(phase3, "prepare_audio_outputs", wraps=phase3.prepare_audio_outputs) as extract:
            self.resolve()
        self.assertEqual(extract.call_count, 2)
        self.assertTrue(all(Path(p + ".cache.json").exists() for p in (voice, game)))


class AsrOptionsTests(unittest.TestCase):
    def test_auto_language_is_none(self):
        model = Mock()
        model.transcribe.return_value = ([], None)
        phase3.transcribe_wav(model, "input.wav", "auto", 5)
        self.assertIsNone(model.transcribe.call_args.kwargs["language"])

    def test_old_clustered_results_require_reprocessing(self):
        from pipeline.preflight import phase_status
        with tempfile.TemporaryDirectory() as folder:
            cfg = make_config("test.mkv", workdir=folder)
            cfg["phase3"]["player_voice_enabled"] = False
            self.assertNotIn("speaker_cluster", cfg["phase3"])
            result = Path(cfg["result_dir"])
            result.mkdir()
            speech = Path(cfg["paths"]["speech"])
            Path(cfg["paths"]["game_sound"]).write_text("{}")
            speech.write_text(json.dumps({"speaker_clustering": {"enabled": True}}))
            self.assertFalse(phase_status(cfg, 3)["done"])
            speech.write_text(json.dumps({"speech": [{"speaker": "player"}]}))
            self.assertFalse(phase_status(cfg, 3)["done"])
            speech.write_text(json.dumps({"analysis_version": AUDIO_ANALYSIS_VERSION, "analysis_signature": phase3_key(cfg),
                                          "video": cfg["video"],
                                          "asr_batch_size": 4,
                                          "reference_aec": {"signature": preprocessing_signature(cfg)},
                                          "speech": [{"speaker": "player"}]}))
            self.assertTrue(phase_status(cfg, 3)["voice_only"])
            self.assertFalse(phase_status(cfg, 3)["done"])
            document = json.loads(speech.read_text())
            document['speech'][0].update(rms_dbfs=-30, peak_dbfs=-20)
            speech.write_text(json.dumps(document))
            self.assertTrue(phase_status(cfg, 3)["done"])
            cfg["phase3"]["player_voice_enabled"] = True
            self.assertTrue(phase_status(cfg, 3)["voice_only"])
            self.assertFalse(phase_status(cfg, 3)["done"])
            cfg["phase3"]["player_voice_enabled"] = False
            cfg["phase3"]["asr"]["batch_size"] = 1
            self.assertFalse(phase_status(cfg, 3)["done"])


class AstGatingTests(unittest.TestCase):
    def test_combat_and_speech_can_coexist(self):
        import torch
        model = Mock()
        model.config.id2label = {0: "Speech", 1: "Explosion", 2: "Music"}
        model.return_value.logits = torch.tensor([[2.0, 2.0, -4.0]])
        fe = Mock(return_value={})
        ast_cfg = make_config("test.mkv")["phase3"]["ast"]
        with patch.object(phase3, "load_ast", return_value=(model, fe, torch)), \
                patch.object(torch.cuda, "is_available", return_value=False):
            result = phase3.ast_classify(np.ones(16000, dtype=np.float32), 16000,
                                        [(0, 1, "combat", 0.1)], ast_cfg)
        self.assertEqual(result[0]["type"], "combat")
        self.assertTrue(result[0]["has_speech"])
        self.assertAlmostEqual(result[0]["speech_conf"], 0.881, places=3)


if __name__ == "__main__":
    unittest.main()
