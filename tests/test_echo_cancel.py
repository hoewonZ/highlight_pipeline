import contextlib
import io
import json
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch

import numpy as np
from scipy.signal import lfilter

from pipeline.config import make_config, AUDIO_ANALYSIS_VERSION
from pipeline.checkpoints import phase3_key
from pipeline.echo_cancel import estimate_delay, cancel_block, cancel_files, preprocessing_signature
from pipeline.phase3 import write_wav, read_wav_mono, resolve_tracks
from pipeline.preflight import phase_status
from pipeline.task_backend import task_audio_overrides, task_defaults

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / "models/speexdsp/libspeexdsp-1.dll"


def fixture(seconds=12, sr=16000):
    rng = np.random.default_rng(42)
    n = seconds * sr
    reference = lfilter([0.7], [1, -0.3], rng.normal(0, 0.12, n)).astype(np.float32)
    impulse = np.zeros(801)
    impulse[[0, 80, 280, 800]] = [0.55, 0.14, -0.07, 0.025]
    delay = int(0.1 * sr)
    echo = lfilter(impulse, [1], np.r_[np.zeros(delay), reference])[:n].astype(np.float32)
    near = lfilter([0.6], [1, -0.4], rng.normal(0, 0.12, n)).astype(np.float32)
    near[:4*sr] = 0
    near[9*sr:] = 0
    return reference, echo, near


class DelayTests(unittest.TestCase):
    def test_positive_and_negative_delay(self):
        rng = np.random.default_rng(3)
        ref = rng.normal(0, 0.1, 3*16000).astype(np.float32)
        for delay in (1600, -800):
            mic = np.zeros_like(ref)
            if delay > 0:
                mic[delay:] = 0.4 * ref[:-delay]
            else:
                mic[:delay] = 0.4 * ref[-delay:]
            found, score = estimate_delay(mic, ref, 16000)
            self.assertLessEqual(abs(found-delay), 2)
            self.assertGreater(score, 0.8)

    def test_unrelated_audio_has_low_correlation(self):
        rng = np.random.default_rng(4)
        a, b = rng.normal(0, 0.1, (2, 5*16000)).astype(np.float32)
        _, score = estimate_delay(a, b, 16000)
        self.assertLess(score, 0.08)

    def test_task_defaults_and_cache_signature_track_aec_setting(self):
        values = task_defaults()
        self.assertTrue(task_audio_overrides(values, 2)["phase3.aec.enabled"])
        cfg = make_config("test.mkv")
        before = preprocessing_signature(cfg)
        cfg["phase3"]["aec"]["enabled"] = False
        self.assertNotEqual(before, preprocessing_signature(cfg))
        cfg["phase3"]["audio"]["mixed"] = True
        before = preprocessing_signature(cfg)
        cfg["phase3"]["aec"]["enabled"] = True
        self.assertEqual(before, preprocessing_signature(cfg))

    def test_old_aec_settings_do_not_reuse_final_results(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg = make_config("test.mkv", workdir=folder)
            cfg["phase3"]["player_voice_enabled"] = False
            Path(cfg["result_dir"]).mkdir()
            Path(cfg["paths"]["game_sound"]).write_text("{}")
            Path(cfg["paths"]["speech"]).write_text(json.dumps({
                "analysis_version": AUDIO_ANALYSIS_VERSION, "analysis_signature": phase3_key(cfg), "asr_batch_size": 4,
                "reference_aec": {"signature": preprocessing_signature(cfg)}}))
            self.assertTrue(phase_status(cfg, 3)["done"])
            cfg["phase3"]["aec"]["strength"] = 0.5
            self.assertFalse(phase_status(cfg, 3)["done"])


class EchoRoutingTests(unittest.TestCase):
    def test_aec_precedes_demucs_and_uses_original_game_reference(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg = make_config("test.mkv", workdir=folder)
            events = []
            def aec(mic, ref, output, settings):
                events.append(("aec", mic, ref))
                return "clean_microphone.wav", {"applied_blocks": 1, "signature": "abc123", "output": "clean_microphone.wav"}
            def demucs(source, directory, p3, tag, *, keep_background=True):
                self.assertFalse(keep_background)
                events.append(("demucs", source, tag))
                return "vocals.wav", "unused_bg.wav"
            with patch("pipeline.phase3._prepare_source_tracks",
                       return_value={"game": (0, "game.wav"), "voice": (1, "mic.wav")}), \
                    patch("pipeline.echo_cancel.cancel_files", side_effect=aec), \
                    patch("pipeline.phase3._demucs_separate", side_effect=demucs), \
                    contextlib.redirect_stdout(io.StringIO()):
                voice, game = resolve_tracks(cfg, cfg["phase3"])
            self.assertEqual([e[0] for e in events], ["aec", "demucs"])
            self.assertEqual(events[0][2], game)
            self.assertEqual(events[1][1], "clean_microphone.wav")
            self.assertEqual(events[1][2], "voice1_aec_abc123")
            self.assertEqual(voice, "vocals.wav")

    def test_mixed_mode_never_uses_its_own_audio_as_aec_reference(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg = make_config("test.mkv", workdir=folder)
            cfg["phase3"]["audio"]["mixed"] = True
            with patch("pipeline.phase3._prepare_source_tracks", return_value={"track": (0, "mixed.wav")}), \
                    patch("pipeline.phase3._demucs_separate", return_value=("vocals.wav", "bg.wav")), \
                    patch("pipeline.echo_cancel.cancel_files") as aec, \
                    contextlib.redirect_stdout(io.StringIO()):
                resolve_tracks(cfg, cfg["phase3"])
            aec.assert_not_called()


@unittest.skipUnless(LIBRARY.exists(), "Native SpeexDSP fixture requires the installed Windows DLL")
class NativeEchoTests(unittest.TestCase):
    def test_echo_is_reduced_while_near_speech_survives_double_talk(self):
        sr = 16000
        reference, echo, near = fixture()
        cfg = make_config("test.mkv")["phase3"]["aec"]
        cfg["strength"] = 1
        # Exact 100ms delay, with 20ms causal margin for the adaptive filter.
        aligned = np.r_[np.zeros(1280), reference][:len(reference)].astype(np.float32)
        clean = cancel_block(echo + near, aligned, sr, cfg)
        echo_slice = slice(2*sr, 4*sr)
        reduction = 10*np.log10(np.mean(echo[echo_slice]**2)/(np.mean(clean[echo_slice]**2)+1e-15))
        self.assertGreater(reduction, 15)
        double = slice(5*sr, 9*sr)
        gain = np.dot(clean[double], near[double]) / np.dot(near[double], near[double])
        self.assertTrue(0.85 < gain < 1.15, gain)
        self.assertLess(np.mean((clean[double]-near[double])**2), np.mean(echo[double]**2)*0.5)
        self.assertEqual(len(clean), len(near))

    def test_file_timeline_cache_and_low_correlation_passthrough(self):
        sr = 16000
        rng = np.random.default_rng(5)
        mic = rng.normal(0, 0.05, 4*sr).astype(np.float32)
        ref = rng.normal(0, 0.05, 4*sr).astype(np.float32)
        cfg = make_config("test.mkv")["phase3"]["aec"]
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            microphone, reference = str(Path(folder)/"mic.wav"), str(Path(folder)/"ref.wav")
            write_wav(microphone, mic, sr)
            write_wav(reference, ref, sr)
            returned, report = cancel_files(microphone, reference, str(Path(folder)/"aec"), cfg)
            self.assertEqual(returned, microphone)
            self.assertEqual(report["applied_blocks"], 0)
            a, _ = read_wav_mono(report["output"])
            b, _ = read_wav_mono(microphone)
            np.testing.assert_array_equal(a, b)
            with patch("pipeline.echo_cancel.estimate_delay", side_effect=AssertionError("cache missed")):
                _, cached = cancel_files(microphone, reference, str(Path(folder)/"aec"), cfg)
            self.assertEqual(cached["signature"], report["signature"])

    def test_file_echo_cancellation_has_original_length_and_reference_unchanged(self):
        ref, echo, near = fixture(seconds=12)
        cfg = make_config("test.mkv")["phase3"]["aec"]
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            microphone, reference = str(Path(folder)/"mic.wav"), str(Path(folder)/"ref.wav")
            write_wav(microphone, echo+near, 16000)
            write_wav(reference, ref, 16000)
            reference_bytes = Path(reference).read_bytes()
            returned, report = cancel_files(microphone, reference, str(Path(folder)/"aec"), cfg)
            data, sr = read_wav_mono(returned)
            self.assertEqual((len(data), sr), (len(ref), 16000))
            self.assertEqual(Path(reference).read_bytes(), reference_bytes)
            self.assertEqual(report["applied_blocks"], 1)
            self.assertAlmostEqual(report["blocks"][0]["delay_ms"], 100, delta=1)
            old_path = returned
            cfg["strength"] = 0.5
            returned, _ = cancel_files(microphone, reference, str(Path(folder)/"aec"), cfg)
            self.assertNotEqual(old_path, returned)


if __name__ == "__main__":
    unittest.main()
