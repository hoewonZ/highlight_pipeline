"""Settings operations shared by the WPF workbench and the pipeline."""
import importlib
import importlib.util
import os
from pathlib import Path
import shutil
import sys

from pipeline.runtime_settings import directory, media_tool_environment


def handle(action, request, preferences):
    if action == "workbench-read":
        from pipeline.draft_export import default_settings, schema
        from pipeline.player_profiles import SLOT_COUNT, default_profile_slot, get_profile, load_profiles

        profiles = load_profiles()
        return {
            "values": preferences(),
            "draft": default_settings(),
            "draft_fields": schema(),
            "profiles": {str(slot): get_profile(slot, profiles) for slot in range(1, SLOT_COUNT + 1)},
            "default_profile": default_profile_slot(),
        }
    if action == "workbench-save-draft":
        from pipeline.draft_export import save_defaults
        save_defaults(request["values"])
    elif action == "workbench-save-profile":
        from pipeline.player_profiles import save_profile
        save_profile(request["slot"], request["profile"], expected=request["expected"])
    elif action == "workbench-default-profile":
        from pipeline.player_profiles import set_default_profile
        set_default_profile(request["slot"])
    elif action == "workbench-detect":
        from pipeline.runtime_settings import probe_profile
        values = request["values"]
        return probe_profile(directory(values.get("model_root"), Path.cwd() / "models"))
    elif action == "workbench-check":
        return {"summary": check_environment(request["values"])}
    else:
        raise ValueError("未知的工作台配置操作。")
    return {}


def check_environment(values):
    os.environ.update(media_tool_environment(values.get("ffmpeg_dir")))
    lines = [f"解释器：{sys.executable}", f"版本：{sys.version.split()[0]}"]
    for tool in ("ffmpeg", "ffprobe"):
        lines.append(f"{tool}：{shutil.which(tool) or '未找到'}")
    for module in ("pipeline.native_pipeline", "pipeline.preview", "pipeline.draft_export"):
        try:
            importlib.import_module(module)
            lines.append(f"可用：{module}")
        except Exception as error:
            lines.append(f"无法导入 {module}：{error}")
    asr = "sherpa_onnx" if values.get("asr_backend") == "paraformer" else "faster_whisper"
    for module in ("PIL", "torch", asr, "transformers", "bitsandbytes", "demucs", "numpy", "scipy"):
        lines.append(f"{'可用' if importlib.util.find_spec(module) else '缺失'}：{module}")
    try:
        from pipeline.gpu import require_cuda
        require_cuda()
        lines.append("CUDA 内核可用")
    except Exception as error:
        lines.append(f"CUDA：{error}")
    return "\n".join(lines)
