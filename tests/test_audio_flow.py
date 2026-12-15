import contextlib
import io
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
from pipeline import phase3, run
from pipeline.echo_cancel import preprocessing_signature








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
