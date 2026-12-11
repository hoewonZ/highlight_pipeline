"""Storage paths and a local-only default profile for video analysis."""

import importlib.util
import json
import os
from pathlib import Path

PROGRAM_ROOT = Path(__file__).resolve().parents[1]
PHASE3_TASK_SETTINGS = "phase3_settings.json"
TASK_SETTINGS = "task_settings.json"
MODEL_PATHS = {
    "vlm_model": ("phase2.vlm.model", "Qwen2.5-VL-7B-Instruct"),
    "asr_model": ("phase3.asr.model", "faster-whisper-medium"),
    "paraformer_model": ("phase3.asr.paraformer_model", "sherpa-onnx-paraformer-zh-small-2024-03-09"),
    "fa_model": ("phase3.asr.fa_model", "funasr-fa-zh"),
    "ast_model": ("phase3.ast.model_dir", "ast"),
    "player_voice_model": ("phase3.player_voice_model", "wavlm-base-plus-sv"),
    "aec_library": ("phase3.aec.library", "speexdsp/libspeexdsp-1.dll"),
}


def directory(value, fallback, *, base=PROGRAM_ROOT):
    if not value or not str(value).strip():
        return Path(fallback)
    path = Path(os.path.expandvars(str(value).strip())).expanduser()
    return Path(os.path.abspath(base / path))


def media_tool_environment(value, *, base=PROGRAM_ROOT):
    bundled = base / "runtime" / "ffmpeg" / "bin"
    if value and str(value).strip():
        tools = directory(value, bundled, base=base)
        if not tools.is_dir():
            raise ValueError(f"FFmpeg 工具目录不存在：{tools}")
    elif bundled.is_dir():
        tools = bundled
    else:
        return {}
    current = os.environ.get("PATH", "")
    return {"PATH": os.pathsep.join(part for part in (str(tools), current) if part)}


def model_path(key, value, root):
    value = value.strip() or "./" + MODEL_PATHS[key][1]
    if value.startswith("hf:"):
        return value.removeprefix("hf:").strip()
    expanded = value.replace("{MODELS}", str(root)).replace("{ROOT}", str(PROGRAM_ROOT))
    path = Path(os.path.expandvars(expanded)).expanduser()
    if path.is_absolute():
        return str(path)
    if value.startswith(("./", ".\\", "../", "..\\")) or (root / path).exists():
        return str(directory(path, root, base=root))
    # Keep existing Hugging Face IDs and Whisper aliases usable.
    return value


def model_setting(path, root):
    path = Path(path)
    return "./" + path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)


def cache_environment(root):
    if not root:
        return {}
    hf = str(root / "huggingface")
    hub = str(root / "huggingface" / "hub")
    return {"HF_HOME": hf, "HF_HUB_CACHE": hub, "HUGGINGFACE_HUB_CACHE": hub,
            "TORCH_HOME": str(root / "torch"), "MODELSCOPE_CACHE": str(root / "modelscope")}


def local_profile(root, *, cuda, vram, vlm_types, quant, whisper, paraformer, torch_available, demucs):
    def has(folder, *files):
        return all((folder / name).is_file() and (folder / name).stat().st_size for name in files)

    def weights(folder):
        index = folder / "model.safetensors.index.json"
        if index.is_file():
            mapping = json.loads(index.read_text(encoding="utf-8")).get("weight_map", {})
            return bool(mapping) and has(folder, *set(mapping.values()))
        return any(has(folder, name) for name in ("model.safetensors", "pytorch_model.bin"))

    models = sorted(path for path in root.iterdir() if path.is_dir())
    candidates = []
    for path in models:
        try:
            config = json.loads((path / "config.json").read_text(encoding="utf-8"))
            kind = config.get("model_type")
            if kind in vlm_types and weights(path) and has(path, "preprocessor_config.json", "tokenizer.json"):
                size = sum(item.stat().st_size for item in path.glob("*.safetensors"))
                if not size:
                    size = (path / "pytorch_model.bin").stat().st_size
                candidates.append((size, path))
        except (OSError, ValueError, TypeError, AttributeError):
            continue

    use_quant = cuda and quant
    # Leave room for activations and the vision encoder on top of model weights.
    limit = max(0, vram - 2 * 1024**3)
    vlm = next((path for size, path in sorted(candidates)
                if not cuda or size * (.40 if use_quant else 1) <= limit), None)
    whisper_model = next((path for path in sorted(models, key=lambda p: (p.name != "faster-whisper-medium", p.name))
                          if has(path, "config.json", "model.bin", "tokenizer.json")), None)
    paraformer_model = next((path for path in models if has(path, "model.int8.onnx", "tokens.txt")), None)
    aligner = root / MODEL_PATHS["fa_model"][1]
    paraformer_ready = bool(paraformer and paraformer_model and has(aligner, "config.yaml", "model.pt"))
    whisper_ready = bool(whisper and whisper_model)
    backend = "paraformer" if paraformer_ready and (not cuda or not whisper_ready) else "whisper"

    ast = root / MODEL_PATHS["ast_model"][1]
    voice = root / MODEL_PATHS["player_voice_model"][1]
    aec = root / MODEL_PATHS["aec_library"][1]
    ast_ready = torch_available and "ast" in vlm_types and has(ast, "config.json", "preprocessor_config.json") and weights(ast)
    voice_ready = torch_available and "wavlm" in vlm_types and has(voice, "config.json", "preprocessor_config.json") and weights(voice)
    audio_ready = whisper_ready or paraformer_ready
    choices = {
        "device": "cuda" if cuda else "cpu",
        "p1": True, "p2": vlm is not None, "p3": bool(audio_ready),
        "vlm_4bit": use_quant, "vlm_batch": "1", "scene_image_count": "1",
        "asr_backend": backend, "asr_batch": "4" if cuda else "1", "fa_device": "cpu", "fa_batch": "4",
        "voice_sep": demucs, "aec_enabled": aec.is_file(), "player_voice_game": bool(voice_ready),
        "player_voice_vlog": False,
    }
    for key, path in (("vlm_model", vlm), ("asr_model", whisper_model), ("paraformer_model", paraformer_model),
                      ("fa_model", aligner), ("ast_model", ast), ("player_voice_model", voice), ("aec_library", aec)):
        if path and path.exists():
            choices[key] = model_setting(path, root)

    notes = [f"画面分类：{vlm.name}" if vlm else "未找到当前环境可用的本地视觉模型，默认关闭阶段 2。",
             f"转写：{(paraformer_model if backend == 'paraformer' else whisper_model).name}"
             if audio_ready else "未找到可用转写模型，默认关闭阶段 3。"]
    if audio_ready and not ast_ready:
        notes.append("未检测到可用的 AST，游戏场景音分类可能不完整。")
    if audio_ready and not demucs:
        notes.append("当前解释器缺少 Demucs，默认关闭语音分离。混合音轨任务仍需安装 Demucs。")
    return choices, notes


def probe_profile(root):
    from pipeline.gpu import require_cuda

    def installed(*names):
        return all(importlib.util.find_spec(name) is not None for name in names)

    cuda = False
    vram = 0
    gpu = ""
    if installed("torch"):
        try:
            torch = require_cuda()
            cuda = True
            gpu = torch.cuda.get_device_name(0)
            vram = torch.cuda.get_device_properties(0).total_memory
        except (ImportError, OSError, RuntimeError):
            pass
    supported = set()
    if installed("transformers", "torch"):
        import transformers
        for kind, symbol in (("qwen2_5_vl", "Qwen2_5_VLForConditionalGeneration"),
                             ("qwen3_5", "Qwen3_5ForConditionalGeneration"),
                             ("ast", "ASTForAudioClassification"), ("wavlm", "WavLMForXVector")):
            try:
                if getattr(transformers, symbol, None) is not None:
                    supported.add(kind)
            except (ImportError, OSError, RuntimeError):
                continue
    if not installed("qwen_vl_utils", "accelerate"):
        supported -= {"qwen2_5_vl", "qwen3_5"}
    choices, notes = local_profile(
        root, cuda=cuda, vram=vram, vlm_types=supported, quant=installed("bitsandbytes"),
        whisper=installed("faster_whisper", "ctranslate2"),
        paraformer=installed("sherpa_onnx", "funasr"),
        torch_available=installed("torch"), demucs=installed("demucs"),
    )
    device = f"{gpu} · {vram / 1024**3:.1f} GiB" if cuda else "CPU"
    return {"values": choices, "summary": "\n".join([f"设备：{device}", *notes])}


if __name__ == "__main__":
    import sys
    print(json.dumps(probe_profile(Path(sys.argv[1])), ensure_ascii=False))
