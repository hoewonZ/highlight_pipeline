"""Headless task configuration and progress helpers used by the Windows workbench."""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from pipeline.player_voice import DEFAULT_PLAYER_COUNT
from pipeline.runtime_settings import MODEL_PATHS, model_path, model_setting

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SETTINGS = os.environ.get("HIGHLIGHT_SETTINGS_FILE") or os.path.join(ROOT, ".gui_settings.json")

NO_CONSOLE = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

PHASE_LABELS = {1: "阶段1 场景检测", 2: "阶段2 VLM 画面分类", 3: "阶段3 音频分析"}

def default_pipeline_python():
    """流水线子进程用的解释器。

    优先使用随程序提供的 Python，其次是项目 .venv-gpu 和 PATH 上的 python。
    """
    for candidate in (("runtime", "python", "python.exe"), (".venv-gpu", "Scripts", "python.exe")):
        interpreter = os.path.join(ROOT, *candidate)
        if os.path.isfile(interpreter):
            return interpreter
    p = shutil.which("python")
    if p and "WindowsApps" not in p:
        return p
    return sys.executable

def fmt_dur(sec):
    sec = int(sec)
    return f"{sec // 60}m{sec % 60:02d}s" if sec >= 60 else f"{sec}s"

def task_defaults():
    d = {
        "video": "", "workdir": "",
        "workspace_root": os.environ.get("HIGHLIGHT_WORKSPACE_ROOT", ROOT),
        "model_root": os.environ.get("HIGHLIGHT_MODEL_ROOT", os.path.join(ROOT, "models")),
        "model_cache": "",
        "ffmpeg_dir": "",
        "p1": True, "p2": True, "p3": True, "parallel": True,
        "scene_sample_fps": "5", "scene_min_sec": "0.5", "scene_include_mid": False,
        "scene_max_sec": "0",
        "scene_thumbnail_workers": "2",
        "scene_dedup_enabled": True, "scene_dedup_threshold": "0.98",
        "scene_dedup_workers": "4",
        "scene_adapt_sampling": True,
        "scene_black_enabled": True,
        "reuse": "reuse", "death": False, "video_type": "game",
        "death_sat": "0.25", "death_glyph": True, "death_glyph_threshold": "0.60", "death_gpu": False,
        "mixed": False, "source_track": "0", "game_track": "0", "voice_track": "1",
        "voice_sep": True, "aec_enabled": True,
        "asr_backend": "whisper",
        "demucs_model": "htdemucs",
        "fa_device": "cpu", "fa_batch": "4",
        "asr_lang": "zh", "asr_beam": "5", "asr_batch": "4", "device": "cuda",
        "player_voice_game": True, "player_voice_vlog": False,
        "player_voice_count": str(DEFAULT_PLAYER_COUNT),
        "vlm_tokens": "120", "vlm_4bit": True, "vlm_batch": "1", "scene_image_count": "1",
        "extra": "",
        "py": default_pipeline_python(),
        "auto_preview": True, "auto_open": False,
    }
    d.update({key: "./" + name for key, (_, name) in MODEL_PATHS.items()})
    return d

def task_overrides(values, model_root, track_count):
    """把面板参数转成 --set 列表（绝对路径，避免 {ROOT} 未解析）。"""
    sample_fps = float(values["scene_sample_fps"])
    min_scene_sec = float(values["scene_min_sec"])
    max_scene_sec = float(values["scene_max_sec"])
    thumbnail_workers = int(values['scene_thumbnail_workers'])
    if not 1 <= thumbnail_workers <= 16:
        raise ValueError('截图提取线程数必须在1~16之间')
    dedup_threshold = float(values['scene_dedup_threshold'])
    dedup_workers = int(values['scene_dedup_workers'])
    if not 1 <= dedup_workers <= 16:
        raise ValueError('CPU图片去重线程数必须在1~16之间')
    if not 0 < dedup_threshold <= 1:
        raise ValueError('相似度阈值必须大于0且不超过1')
    if not (max_scene_sec == 0 or min_scene_sec <= max_scene_sec < float('inf')):
        raise ValueError("最长区间设为0关闭，开启时不能小于最短场景")
    if not 0 < sample_fps <= 240 or not 0 < min_scene_sec <= 60:
        raise ValueError("阶段1采样频率必须在0~240帧/秒之间，最短场景必须在0~60秒之间（均不含0）")
    image_count, vlm_batch = int(values["scene_image_count"]), int(values["vlm_batch"])
    if image_count not in (1,2,4) or not 1 <= vlm_batch <= 16:
        raise ValueError('每场景图片数只能为1、2、4，VLM批大小为1~16')
    sat = float(values["death_sat"])
    glyph_threshold = float(values["death_glyph_threshold"])
    if not 0 < sat <= 1 or not 0 < glyph_threshold <= 1:
        raise ValueError("死亡检测饱和度、字形阈值必须大于0且不超过1")
    return {
        **task_audio_overrides(values, track_count),
        **{option: model_path(key, values[key], model_root)
           for key, (option, _) in MODEL_PATHS.items()},
        "pipeline.parallel": values["parallel"],
        "phase1.scene.images_per_scene": image_count,
        "phase1.scene.adapt_to_sampling": values["scene_adapt_sampling"],
        "phase1.scene.black_enabled": values["video_type"] == "game" and values["scene_black_enabled"],
        "phase1.scene.include_midpoint": image_count >= 2,
        "phase2.vlm.batch_size": vlm_batch,
        "phase1.scene.scene_sample_sec": 1.0 / sample_fps,
        "phase1.scene.min_scene_len_sec": min_scene_sec,
        "phase1.scene.max_scene_len_sec": max_scene_sec,
        "phase1.scene.thumbnail_workers": thumbnail_workers,
        "phase2.vlm.image_dedup_enabled": values['scene_dedup_enabled'],
        "phase2.vlm.image_dedup_threshold": dedup_threshold,
        "phase2.vlm.image_dedup_workers": dedup_workers,
        "death_detect.red_sat_min": sat,
        "death_detect.glyph_enabled": values["death_glyph"],
        "death_detect.glyph_threshold": glyph_threshold,
        "death_detect.gpu_review": values["death_gpu"],
        "phase2.vlm.device": values["device"],
        "phase2.vlm.max_new_tokens": int(values["vlm_tokens"] or 120),
        "phase2.vlm.quant_4bit": values["vlm_4bit"],
    }

def task_audio_overrides(values, track_count):
    mixed = track_count == 1 or values["video_type"] == "vlog" or values["mixed"]
    batch_size = int(values["asr_batch"] or 4)
    if not 1 <= batch_size <= 32:
        raise ValueError("转写批大小必须在 1~32 之间")
    o = {
        "phase2.vlm.video_type": values["video_type"],
        "phase3.audio.mixed": mixed,
        "phase3.voice.separate": values["voice_sep"],
        "phase3.aec.enabled": values["aec_enabled"],
        "phase3.asr.backend": values["asr_backend"],
        "phase3.asr.fa_device": values["fa_device"],
        "phase3.asr.fa_batch_size": int(values["fa_batch"]),
        "phase3.asr.language": values["asr_lang"].strip(),
        "phase3.asr.beam_size": int(values["asr_beam"] or 5),
        "phase3.asr.batch_size": batch_size,
        "phase3.player_voice_enabled": values["player_voice_" + values["video_type"]],
        "phase3.player_voice_count": int(values["player_voice_count"]),
        "phase3.asr.device": values["device"],
        "phase3.demucs.model": values["demucs_model"].strip() or "htdemucs",
        "phase3.demucs.device": values["device"],
    }
    if mixed:
        o["phase3.audio.source_track"] = int(values["source_track"] or 0)
    else:
        o["phase3.audio.game_track"] = int(values["game_track"] or 0)
        o["phase3.audio.voice_track"] = int(values["voice_track"] or 0)
    return o

def task_jobs(values, wd, python, overrides):
    video = values["video"].strip()
    phases = [n for n in (1, 2, 3) if values[f"p{n}"]]
    if not phases:
        return []
    sets = [f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in overrides.items()]
    for line in values["extra"].strip().splitlines():
        line = line.strip()
        if line and not line.startswith("--set"):
            sets.append(line)
        elif line.startswith("--set"):
            sets.append(line[5:].strip())

    def cmd(extra):
        c = [python, "-u", "-m", "pipeline.run", "--video", video,
             "--reuse", values["reuse"]]
        if wd:
            c += ["--workdir", wd]
        for s in sets:
            c += ["--set", s]
        if values["death"] and values["video_type"] == "game":
            c.append("--death-detect")
        return c + extra

    jobs = []
    i = 0
    while i < len(phases):                       # 连续段合并成 --from，保留死亡检测语义
        j = i
        while j + 1 < len(phases) and phases[j + 1] == phases[j] + 1:
            j += 1
        if phases[i] == phases[j]:
            jobs.append((f"阶段{phases[i]}", cmd(["--phase", str(phases[i])])))
        else:
            # --from 总会执行到阶段3；不能用于只选择阶段1、2的情况。
            if phases[j] == 3:
                jobs.append((f"阶段{phases[i]}-{phases[j]}", cmd(["--from", str(phases[i])])))
            else:
                jobs.append((f"阶段{phases[i]}-{phases[j]}",
                             cmd(["--from", str(phases[i]), "--to", str(phases[j])])))
        i = j + 1
    return jobs

class ProgressParser:
    RE_PHASE = re.compile(r"##########\s*阶段\s*(\d)")
    RE_PHASE_EVENT = re.compile(r"\[run\] 阶段 ([123]) (准备音轨|结束|失败)")
    RE_LOG_PHASE = re.compile(r"^\[p([123])(?:\]|[-:])")
    RE_NM = re.compile(r"\[(\d+)/(\d+)\]")
    RE_ASR = re.compile(r"\[p3-asr:(?:voice|game)\]\s*(\d+)/(\d+)")
    RE_DEMUCS = re.compile(r"\[p3-demucs\] 已完成 \d+ 段（([\d.]+)%）")
    RE_P1 = re.compile(r"\[p1\]\s*切出\s*(\d+)\s*个场景（耗时\s*([\d.]+)s")

    def _parse_progress(self, line):
        if line.startswith('[progress] '):
            try:
                event = json.loads(line[len('[progress] '):])
                n, step = int(event['phase']), event['step']
                if n not in PHASE_LABELS:
                    return
                self._progress_protocol_phases = getattr(self, '_progress_protocol_phases', set()) | {n}
                current, total = event.get('current'), event.get('total')
                self.phase_t0.setdefault(n, time.monotonic())
                if current is None or total is None:
                    self._set_phase(n, step, None, indeterminate=True)
                else:
                    self._set_phase(n, f'{step} {current}/{total}', 100 * current / max(1, total))
            except (ValueError, TypeError, KeyError):
                pass
            return
        m = self.RE_PHASE.search(line)
        if m:
            n = int(m.group(1))
            self.phase_t0.setdefault(n, time.monotonic())
            self._set_phase(n, "运行中…", None, indeterminate=True)
        event = self.RE_PHASE_EVENT.search(line)
        if event:
            n, state = int(event.group(1)), event.group(2)
            if state == "准备音轨":
                self.phase_t0.setdefault(n, time.monotonic())
                self._set_phase(n, state, None, indeterminate=True)
            elif state == "结束":
                self._complete_phase(n)
            else:
                self.phase_t0.pop(n, None)
                self._set_phase(n, "失败", 0)
        phase = self.RE_LOG_PHASE.match(line)
        m = self.RE_ASR.search(line) or self.RE_NM.search(line)
        if m and phase and int(phase.group(1)) not in getattr(self, '_progress_protocol_phases', set()):
            cur, tot = int(m.group(1)), int(m.group(2))
            self._set_phase(int(phase.group(1)), f"{cur}/{tot}", 100.0 * cur / max(tot, 1))
        m = self.RE_DEMUCS.search(line)
        if m:
            self._set_phase(3, f"分离 {m.group(1)}%", float(m.group(1)))
        m = self.RE_P1.search(line)
        if m and 1 not in getattr(self, '_progress_protocol_phases', set()):
            self._set_phase(1, f"{m.group(1)} 个场景", 100)
        if "Traceback" in line or line.lstrip().startswith(("ValueError", "RuntimeError")):
            self._append(line, "err")

    def _complete_phase(self, n):
        if n in self.phase_t0:
            self.phase_dur[n] = time.monotonic() - self.phase_t0[n]
        dur = self.phase_dur.get(n)
        self._set_phase(n, f"完成 · {fmt_dur(dur)}" if dur else "完成", 100)

def legacy_model_value(value):
    if isinstance(value, str) and value:
        path = Path(value)
        if path.is_absolute():
            return model_setting(path, Path(ROOT) / "models")
    return value
