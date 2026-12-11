import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pipeline.config import make_config
from pipeline.runtime_settings import local_profile, media_tool_environment, model_path


class RuntimeSettingsTests(unittest.TestCase):
    def test_media_tools_prefer_configured_directory_then_bundled_directory(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            configured = root / "custom tools"
            bundled = root / "runtime" / "ffmpeg" / "bin"
            configured.mkdir()
            bundled.mkdir(parents=True)
            with patch.dict(os.environ, PATH="system-tools"):
                self.assertEqual(media_tool_environment("custom tools", base=root)["PATH"],
                                 str(configured) + os.pathsep + "system-tools")
                self.assertEqual(media_tool_environment("", base=root)["PATH"],
                                 str(bundled) + os.pathsep + "system-tools")
                with self.assertRaisesRegex(ValueError, "missing"):
                    media_tool_environment("missing", base=root)

    def test_external_roots_and_model_override(self):
        with TemporaryDirectory() as temp:
            base = Path(temp)
            models, jobs = base / "模型", base / "任务"
            with patch.dict(os.environ, HIGHLIGHT_WORKSPACE_ROOT=str(jobs), HIGHLIGHT_MODEL_ROOT=str(models)):
                cfg = make_config("录像.mkv", patch={"phase3.ast.model_dir": "{MODELS}/custom-ast"})
            self.assertEqual(Path(cfg["paths"]["scenes"]), jobs / "录像" / "result" / "scenes.json")
            self.assertEqual(Path(cfg["phase3"]["asr"]["model"]), models / "faster-whisper-medium")
            self.assertEqual(Path(cfg["phase3"]["ast"]["model_dir"]), models / "custom-ast")
            self.assertEqual(model_path("vlm_model", "hf:org/model", models), "org/model")

    def test_default_profile_skips_models_with_incomplete_weights(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp) / "vision"
            folder.mkdir()
            (folder / "config.json").write_text(json.dumps({"model_type": "qwen2_5_vl"}), encoding="utf-8")
            for name in ("preprocessor_config.json", "tokenizer.json"):
                (folder / name).write_text("{}", encoding="utf-8")
            (folder / "model.safetensors.index.json").write_text(
                json.dumps({"weight_map": {"layer": "model-shard.safetensors"}}), encoding="utf-8")
            hardware = dict(cuda=True, vram=8 * 1024**3, vlm_types={"qwen2_5_vl"}, quant=True,
                            whisper=False, paraformer=False, torch_available=True, demucs=False)
            defaults, _ = local_profile(folder.parent, **hardware)
            self.assertFalse(defaults["p2"])
            self.assertFalse(defaults["p3"])

            (folder / "model-shard.safetensors").write_bytes(b"weights")
            defaults, _ = local_profile(folder.parent, **hardware)
            self.assertTrue(defaults["p2"])
            self.assertTrue(defaults["vlm_4bit"])
            self.assertEqual(defaults["vlm_model"], "./vision")
