"""Model installation and verification helpers for the PowerShell setup entry point."""

import json
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from pipeline.runtime_settings import MODEL_PATHS, model_path


MODEL_REPOS = {
    "Qwen2.5-VL-7B-Instruct": "Qwen/Qwen2.5-VL-7B-Instruct",
    "Qwen2.5-VL-3B-Instruct": "Qwen/Qwen2.5-VL-3B-Instruct",
    "Qwen3.5-4B": "Qwen/Qwen3.5-4B",
    "faster-whisper-medium": "Systran/faster-whisper-medium",
    "ast": "MIT/ast-finetuned-audioset-10-10-0.4593",
    "wavlm-base-plus-sv": "microsoft/wavlm-base-plus-sv",
    "funasr-fa-zh": "funasr/fa-zh",
}
PARAFORMER = MODEL_PATHS["paraformer_model"][1]
PARAFORMER_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{PARAFORMER}.tar.bz2"


def _has_files(path, *names):
    return all((path / name).is_file() and (path / name).stat().st_size for name in names)


def _has_weights(path):
    for index in path.glob("*.index.json"):
        try:
            files = set(json.loads(index.read_text(encoding="utf-8"))["weight_map"].values())
            if files and _has_files(path, *files):
                return True
        except (ValueError, KeyError, OSError):
            pass
    return _has_files(path, "model.safetensors") or _has_files(path, "pytorch_model.bin")


def _model_ready(key, path):
    if key == "aec_library":
        return path.is_file() and path.stat().st_size > 0
    needed = {"asr_model": ("config.json", "model.bin", "tokenizer.json"),
              "paraformer_model": ("model.int8.onnx", "tokens.txt"),
              "fa_model": ("config.yaml", "model.pt")}
    if key in needed:
        return _has_files(path, *needed[key])
    return _has_files(path, "config.json", "preprocessor_config.json") and _has_weights(path)


def model_sources(root, configuration):
    for key, value in configuration["models"].items():
        resolved = Path(model_path(key, value, root))
        if _model_ready(key, resolved):
            yield key, resolved, None
            continue
        default = MODEL_PATHS[key][1]
        if not resolved.is_absolute() and "/" in value and not value.startswith(("./", "../")):
            repo = value.removeprefix("hf:").strip()
            parts = repo.split("/")
            if len(parts) != 2 or not all(re.fullmatch(r"[\w-][\w.-]*", part) for part in parts):
                raise ValueError(f"Hugging Face 模型 ID 无效：{repo}")
            yield key, root.joinpath(*parts), repo
        elif resolved.name in MODEL_REPOS:
            yield key, root / resolved.name, MODEL_REPOS[resolved.name]
        elif resolved.name == Path(default).name and key in {"aec_library", "paraformer_model"}:
            yield key, root / default, key
        else:
            raise FileNotFoundError(f"找不到模型 {key}：{resolved}。自定义模型请提供本地文件或 Hugging Face 模型 ID。")


def _install_paraformer(target):
    with TemporaryDirectory() as temp:
        archive = Path(temp) / "paraformer.tar.bz2"
        with urlopen(PARAFORMER_URL, timeout=60) as source, archive.open("wb") as output:
            shutil.copyfileobj(source, output)
        with tarfile.open(archive) as tar:
            for name in ("model.int8.onnx", "tokens.txt"):
                member = tar.getmember(f"{PARAFORMER}/{name}")
                if not member.isfile():
                    raise ValueError(f"Paraformer 压缩包缺少普通文件：{name}")
                target.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as source, (target / name).open("wb") as output:
                    shutil.copyfileobj(source, output)


def install_models(root, configuration):
    from huggingface_hub import snapshot_download

    for key, path, source in model_sources(root, configuration):
        if source is None:
            print(f"复用 {key}：{path}", flush=True)
            continue
        print(f"下载 {key}：{source} → {path}", flush=True)
        if source == "aec_library":
            from pipeline.echo_cancel import download_library
            download_library()
        elif source == "paraformer_model":
            _install_paraformer(path)
        else:
            snapshot_download(source, local_dir=path,
                              allow_patterns=["*.json", "*.txt", "*.yaml", "*.model", "*.safetensors", "*.bin", "*.pt"])
        if not _model_ready(key, path):
            raise RuntimeError(f"模型文件缺失或不完整：{path}")
    if configuration["demucs"]:
        from demucs.pretrained import get_model
        print(f"准备 Demucs 模型：{configuration['demucs']}", flush=True)
        get_model(configuration["demucs"])


def verify_installation(root, configuration):
    import importlib

    modules = ["pipeline.native_pipeline", "pipeline.preview", "pipeline.draft_export",
               "pyJianYingDraft", "cv2", "scenedetect", "torch", "transformers"]
    if configuration["backend"] == "paraformer":
        modules.extend(("sherpa_onnx", "funasr"))
    elif configuration["backend"] == "whisper":
        modules.append("faster_whisper")
    if configuration["quant"] and configuration["device"] == "cuda":
        modules.append("bitsandbytes")
    for module in modules:
        importlib.import_module(module)
    if configuration["device"] == "cuda":
        from pipeline.gpu import require_cuda
        require_cuda()
    for key, path, _ in model_sources(root, configuration):
        if not _model_ready(key, path):
            raise RuntimeError(f"模型文件缺失或不完整：{path}")
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise FileNotFoundError(f"找不到 {tool}，请在运行环境配置工具目录。")


if __name__ == "__main__":
    model_root = Path(os.environ["HIGHLIGHT_MODEL_ROOT"])
    payload = json.load(sys.stdin)
    action = sys.argv[1]
    if action == "models":
        install_models(model_root, payload)
    elif action == "verify":
        verify_installation(model_root, payload)
        print(json.dumps({key: str(path) for key, path, _ in model_sources(model_root, payload)}, ensure_ascii=False))
    else:
        raise ValueError(f"Unknown bootstrap action: {action}")
