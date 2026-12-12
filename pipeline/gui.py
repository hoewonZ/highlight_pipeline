# -*- coding: utf-8 -*-
"""高光流水线 · 桌面控制面板（tkinter，零第三方依赖）。

把「选视频 -> 配参数 -> 执行分析 -> 看实时进度 -> 开预览」串成一个窗口，
避免命令行反复拼接参数、重跑时忘记改路径的衔接成本。

启动：
    python -m pipeline.gui            # 在项目根目录
    或双击项目根的「启动高光流水线.bat」/ 桌面快捷方式

实现要点：
  * 复用现有 CLI（pipeline.run / pipeline.preview），以子进程方式执行，
    不复制任何流水线逻辑；GUI 只负责组装参数与展示进度。
  * 子进程用 -u + PYTHONIOENCODING=utf-8 保证中文日志实时、不乱码。
  * 日志行驱动进度条：[N/M]、阶段标题、[p1]/[p3-asr:voice] 等标记。
  * 停止 = taskkill /T /F 杀整棵进程树（含 Demucs / ffmpeg 子进程）。
"""
import argparse
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
from pathlib import Path

from pipeline.common import write_json
from pipeline.player_settings_gui import edit_player_settings
from pipeline.player_voice import DEFAULT_PLAYER_COUNT, MAX_PLAYERS
from pipeline.mkv_merge import MergeDialog
from pipeline.audio_check import AudioCheckDialog
from pipeline.runtime_settings import (MODEL_PATHS, cache_environment, directory, media_tool_environment,
                                       model_path, model_setting)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETTINGS = os.environ.get("HIGHLIGHT_SETTINGS_FILE") or os.path.join(ROOT, ".gui_settings.json")
NO_CONSOLE = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
PHASE_LABELS = {1: "阶段1 场景检测", 2: "阶段2 VLM 画面分类", 3: "阶段3 音频分析"}
SCENE_TAB = "阶段1 · 场景检测"
CLASSIFY_TAB = "阶段2 · 画面分类"
AUDIO_TAB = "阶段3 · 音频分析"
TASK_SETTINGS = "任务配置"
PATH_SETTINGS = "目录与模型"
VIDEO_TYPES = [("视频文件", "*.mkv *.mp4 *.mov *.avi *.flv *.ts *.webm"), ("所有文件", "*.*")]


def vlm_load_hint(batch, images):
    try:
        batch, images = int(batch), int(images)
        if batch < 1 or images not in (1, 2, 4):
            raise ValueError
        return (f'每批最多 {batch} 个场景 × 每场景 {images} 张 = {batch * images} 张图片。'
                '图片越多耗时和显存占用越高；短区间、去重、跳过及末批可能更少。')
    except (TypeError, ValueError):
        return '选择批大小和每场景图片数后显示每批图片量。'


def default_pipeline_python():
    """流水线子进程用的解释器。

    本 GUI 可能由「带 tkinter 的 Python 3.11」启动，而 torch/faster-whisper/
    demucs/transformers 等依赖装在另一个 Python（平时命令行跑流水线那个）上，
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


class App(ProgressParser):
    def __init__(self, root, *, video=None, workdir=None, workbench_receipt=None, settings_only=False):
        self.root = root
        self.workbench_receipt = workbench_receipt
        self.settings_only = settings_only
        if settings_only:
            root.title("高光流水线 · 全局设置")
            width = min(940, root.winfo_screenwidth() - 48)
            height = min(660, root.winfo_screenheight() - 80)
            left = (root.winfo_screenwidth() - width) // 2
            top = (root.winfo_screenheight() - height) // 2
            root.geometry(f"{width}x{height}+{left}+{top}")
            root.minsize(760, 500)
        else:
            root.title("高光流水线 · 视频任务" if workbench_receipt else "高光流水线 · 控制面板")
            width = min(1080, root.winfo_screenwidth() - 48)
            height = min(860, root.winfo_screenheight() - 100)
            root.geometry(f"{width}x{height}")
            root.minsize(940, 600)

        self.q = queue.Queue()
        self.proc = None
        self.preview_proc = None
        self.jobs = []            # 待执行的子进程命令序列
        self.running = False
        self.saving_task = False
        self.stop_requested = False
        self.t0 = None
        self.phase_t0 = {}
        self.phase_dur = {}
        self.phase_state = {}
        self.track_count = 0
        self.track_probe_id = 0
        self.track_probe_after = None
        self.track_probe_message = ""
        self.probing_tracks = False
        self.task_profile_key = None
        self.task_profile_error = ""
        self.locked_widgets = []

        self.v = {}               # tk 变量
        self.asr_controls = {"whisper": [], "paraformer": []}
        self._build_vars()
        self.settings_pages = {}
        if settings_only:
            self._build_settings_ui()
        else:
            self._build_ui()
        self.v["asr_backend"].trace_add("write", self._update_asr_controls)
        self._load_settings()
        self._update_asr_controls()
        if video is not None:
            self.v["video"].set(video)
        if workdir is not None:
            self.v["workdir"].set(workdir)
        self._toggle_video_type()
        self.saved_settings = self._settings_values()
        if not settings_only:
            for key in ("video", "workdir"):
                self.v[key].trace_add("write", self._schedule_track_probe)
            for phase in PHASE_LABELS:
                self.v[f"p{phase}"].trace_add("write", self._refresh_task_actions)
            self.detect_tracks()
            self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        else:
            self.root.bind("<Destroy>", self._cancel_settings_poll)
            self.root.bind("<Escape>", lambda event: self.root.destroy())
        self.poll_after = self.root.after(80, self._poll)

    # ------------------------------------------------------------------ 变量
    def _build_vars(self):
        d = task_defaults()
        for k, val in d.items():
            if isinstance(val, bool):
                self.v[k] = tk.BooleanVar(value=val)
            else:
                self.v[k] = tk.StringVar(value=val)

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        pad = {"padx": 6, "pady": 3}
        main = ttk.Frame(self.root)
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(2, weight=1)

        # ---- 1. 视频 / 工作目录 ----
        top = ttk.LabelFrame(main, text="① 选择要分析的视频")
        top.grid(row=0, column=0, sticky="ew", **pad)
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="视频文件").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(top, textvariable=self.v["video"]).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(top, text="选择视频…", command=self._pick_video).grid(row=0, column=2, **pad)
        ttk.Button(top, text="MKV 合并…", command=lambda: MergeDialog(self.root)).grid(row=0, column=3, **pad)
        ttk.Button(top, text="检查音频异常…", command=self._check_audio).grid(row=0, column=4, **pad)
        ttk.Label(top, text="工作目录").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(top, textvariable=self.v["workdir"]).grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(top, text="选择目录…", command=self._pick_workdir).grid(row=1, column=2, **pad)
        ttk.Label(top, text="（JSON 在 result，预览在 根目录/timeline.html，中间数据在 tmp；"
                            "选新视频时同步更新末级目录名）",
                  foreground="#777").grid(row=2, column=1, sticky="w", padx=6)

        self._build_video_type(top, row=3)

        # ---- 2. 执行范围（各阶段共用）----
        scope = ttk.LabelFrame(main, text="② 执行范围")
        scope.grid(row=1, column=0, sticky="ew", **pad)
        self._build_scope(scope)

        # ---- 3. 参数 ----
        split = ttk.Panedwindow(main, orient="vertical")
        split.grid(row=2, column=0, sticky="nsew", **pad)
        param = ttk.LabelFrame(split, text="③ 参数设置")
        split.add(param, weight=1)
        nb = ttk.Notebook(param)
        nb.pack(fill="both", expand=True, padx=4, pady=4)
        self.settings_notebook = nb
        self._tab_common(nb)
        self._tab_phase1(nb)
        self._tab_phase2(nb)
        self._tab_phase3(nb)
        self._tab_extra(nb)
        for page in self.settings_pages.values():
            self._bind_settings_scroll(page)

        # ---- 4. 执行 / 进度 ----
        run = ttk.LabelFrame(split, text="④ 执行与进度")
        split.add(run, weight=1)

        bar = ttk.Frame(run)
        bar.pack(fill="x", padx=6, pady=4)
        self.btn_start = ttk.Button(bar, text="开始执行", command=self.start)
        self.btn_start.pack(side="left", padx=4)
        self.btn_stop = ttk.Button(bar, text="停止", command=self.stop, state="disabled")
        self.btn_stop.pack(side="left", padx=4)
        self.btn_save_task = ttk.Button(bar, text="保存任务配置", command=self.save_task, state="disabled")
        self.btn_save_task.pack(side="left", padx=4)
        ttk.Button(bar, text="打开结果目录", command=self.open_result).pack(side="left", padx=4)
        ttk.Button(bar, text="打开时间轴浏览页", command=self.make_preview).pack(side="left", padx=4)
        if os.name == "nt":
            ttk.Button(bar, text="Windows 时间轴", command=self.open_native_timeline).pack(side="left", padx=4)
        ttk.Button(bar, text="编辑草稿", command=self.open_draft_editor).pack(side="left", padx=4)

        self.lbl_total = ttk.Label(bar, text="就绪", foreground="#0F6E56")
        self.lbl_total.pack(side="right", padx=8)
        self.task_status = ttk.Label(run, text="请选择视频以读取任务配置。", foreground="#435775")
        self.task_status.pack(fill="x", padx=10, pady=(0, 3))
        self.task_input_panels = (top, scope, param)

        self.phase_widgets = {}
        grid = ttk.Frame(run)
        grid.pack(fill="x", padx=6, pady=2)
        grid.columnconfigure(1, weight=1)
        for i, n in enumerate(PHASE_LABELS):
            ttk.Label(grid, text=PHASE_LABELS[n]).grid(row=i, column=0, sticky="w", padx=4, pady=2)
            pb = ttk.Progressbar(grid, mode="determinate", maximum=100)
            pb.grid(row=i, column=1, sticky="ew", padx=4, pady=2)
            lb = ttk.Label(grid, text="等待", width=30, anchor="w")
            lb.grid(row=i, column=2, sticky="w", padx=4, pady=2)
            self.phase_widgets[n] = (pb, lb)
            self.phase_state[n] = "等待"

        self.log = scrolledtext.ScrolledText(run, height=8, wrap="none",
                                             font=("Consolas", 9), state="disabled",
                                             bg="#1e1e1e", fg="#d4d4d4")
        self.log.pack(fill="both", expand=True, padx=6, pady=4)
        self.log.tag_config("err", foreground="#f48771")
        self.log.tag_config("ok", foreground="#4ec9b0")
        self.log.tag_config("phase", foreground="#dcdcaa")

        self.status = ttk.Label(main, text="提示：阶段2(VLM) 与 阶段3(ASR) 需要 GPU，"
                                           "首次运行会加载模型，耗时较长属正常。",
                                anchor="w", foreground="#666")
        self.status.grid(row=3, column=0, sticky="ew", padx=8, pady=2)

    def _build_video_type(self, parent, row):
        pad = {"padx": 6, "pady": 3}
        ttk.Label(parent, text="视频类型").grid(row=row, column=0, sticky="w", **pad)
        option = self._task_choice(parent, "video_type", {"game": "游戏", "vlog": "Vlog"},
                                   width=12, on_select=self._toggle_video_type)
        option.grid(row=row, column=1, sticky="w", **pad)

    def _task_choice(self, parent, key, labels, *, width, on_select=None):
        """Show the same human labels as WPF, keeping persisted IDs unchanged."""
        variable = self.v[key]
        by_label = {label: value for value, label in labels.items()}
        control = ttk.Combobox(parent, values=list(by_label), state="readonly", width=width)

        def sync(*_):
            control.set(labels.get(variable.get(), ""))

        def select(_event):
            value = by_label.get(control.get())
            if value is not None:
                variable.set(value)
                if on_select is not None:
                    on_select()

        variable.trace_add("write", sync)
        control.bind("<<ComboboxSelected>>", select)
        sync()
        return control

    def _build_scope(self, parent, *, vertical=False):
        stages = ttk.Frame(parent) if vertical else parent
        for n, label in PHASE_LABELS.items():
            ttk.Checkbutton(stages, text=label, variable=self.v[f"p{n}"]).pack(
                side="top" if vertical else "left", anchor="w", padx=6, pady=5)
        if vertical:
            stages.pack(fill="x")
        strategy = ttk.Frame(parent) if vertical else parent
        ttk.Label(strategy, text="产物策略").pack(side="left", padx=(6 if vertical else 20, 4))
        choice = self._task_choice(strategy, "reuse", {"reuse": "校验设置并续跑", "redo": "强制重跑"}, width=15)
        choice.pack(side="left", padx=4)
        if vertical:
            strategy.pack(fill="x", pady=(6, 8))

    def _build_settings_ui(self):
        body = ttk.Frame(self.root)
        body.pack(fill="both", expand=True, padx=12, pady=(12, 0))
        body.columnconfigure(1, weight=1)
        body.rowconfigure(1, weight=1)

        style = ttk.Style(self.root)
        surface = "#F5F7FA"
        self.root.configure(background=surface)
        for widget_style in ("TFrame", "TLabel", "TCheckbutton", "TLabelframe", "TLabelframe.Label"):
            style.configure(widget_style, background=surface)
        style.configure("Settings.Treeview", rowheight=34, borderwidth=0, padding=5)
        style.map("Settings.Treeview", background=[("selected", "#D8E6FC")],
                  foreground=[("selected", "#173D76")])
        sidebar = ttk.Treeview(body, show="tree", selectmode="browse", style="Settings.Treeview")
        sidebar.column("#0", width=164, stretch=False)
        sidebar.grid(row=0, column=0, rowspan=2, sticky="ns", padx=(0, 12))
        self.settings_nav = sidebar
        self.settings_heading = ttk.Label(body, font=("Microsoft YaHei UI", 15, "bold"), padding=(9, 7))
        self.settings_heading.grid(row=0, column=1, sticky="ew")
        content = ttk.Frame(body)
        content.grid(row=1, column=1, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(0, weight=1)

        self._tab_common(content)
        self._tab_paths(content)
        task = self._settings_page(content, TASK_SETTINGS)
        video = ttk.LabelFrame(task, text="新任务默认参数")
        video.pack(fill="x", padx=6, pady=5)
        self._build_video_type(video, row=0)
        scope = ttk.LabelFrame(task, text="执行范围")
        scope.pack(fill="x", padx=6, pady=5)
        self._build_scope(scope, vertical=True)
        audio = ttk.LabelFrame(task, text="新任务音轨默认值")
        audio.pack(fill="x", padx=6, pady=5)
        ttk.Checkbutton(audio, text="多轨视频也默认使用混合音轨", variable=self.v["mixed"]).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=6, pady=5)
        for row, (key, label) in enumerate((("game_track", "游戏轨"), ("voice_track", "人声轨"),
                                            ("source_track", "混音源轨")), 1):
            ttk.Label(audio, text=label).grid(row=row, column=0, sticky="w", padx=6, pady=3)
            ttk.Spinbox(audio, from_=0, to=99, width=5, textvariable=self.v[key]).grid(
                row=row, column=1, sticky="w", padx=6, pady=3)
        ttk.Label(audio, text="音轨索引从 0 开始，选视频后以实际音轨为准。", foreground="#646C79").grid(
            row=4, column=0, columnspan=2, sticky="w", padx=6, pady=5)
        self._tab_phase1(content)
        self._tab_phase2(content)
        self._tab_phase3(content)
        self._tab_extra(content)
        self._tab_draft_export(content)
        self._tab_player_profiles(content)
        for page in self.settings_pages.values():
            self._bind_settings_scroll(page)

        sidebar.bind("<<TreeviewSelect>>", self._show_settings_section)
        sidebar.selection_set("通用")
        sidebar.focus("通用")
        self._show_settings_section()

        actions = ttk.Frame(self.root, padding=12)
        actions.pack(fill="x")
        ttk.Button(actions, text="确定", command=self._confirm_settings).pack(side="right")
        ttk.Button(actions, text="取消", command=self.root.destroy).pack(side="right", padx=8)
        ttk.Button(actions, text="应用", command=self._save_settings).pack(side="right")

    def _show_settings_section(self, event=None):
        selected = self.settings_nav.selection()
        if selected:
            title = selected[0]
            self.settings_heading.config(text=title)
            self.settings_pages[title]._settings_canvas.master.tkraise()

    def _cancel_settings_poll(self, event):
        if event.widget is self.root:
            self.root.after_cancel(self.poll_after)

    def _confirm_settings(self):
        if self._save_settings():
            self.root.destroy()

    def _tab_draft_export(self, parent):
        from pipeline.draft_export import default_settings, schema

        page = self._settings_page(parent, "剪映草稿导出")
        self.draft_defaults = {}
        try:
            original = default_settings()
        except (OSError, ValueError):
            original = default_settings({})
        location = ttk.LabelFrame(page, text="剪映位置")
        info = ttk.LabelFrame(page, text="草稿信息")
        common = ttk.LabelFrame(page, text="通用默认配置")
        for group in (location, info, common):
            group.pack(fill="x", padx=6, pady=5)
        summary = ttk.Frame(common)
        summary.pack(fill="x", padx=6, pady=5)
        use_defaults = tk.BooleanVar(value=original["use_defaults"])
        self.draft_defaults["use_defaults"] = ({"kind": "bool"}, use_defaults)
        ttk.Checkbutton(summary, text="导出时默认勾选「使用默认配置」", variable=use_defaults).pack(side="left")
        details = ttk.Frame(common)

        def toggle_details():
            if details.winfo_manager():
                details.pack_forget()
                edit.config(text="编辑…")
            else:
                details.pack(fill="x", padx=4, pady=(0, 6))
                edit.config(text="收起")

        edit = ttk.Button(summary, text="编辑…", command=toggle_details)
        edit.pack(side="right")

        for field in schema():
            key, kind, label = field["key"], field["kind"], field["label"]
            if kind == "object" or key == "cover_default_font":
                continue
            panel = location if key in ("install", "draft_root") else info if key in ("target_version", "fps") else details
            panel.columnconfigure(1, weight=1)
            row = panel.grid_size()[1]
            value = original[key]
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="nw", padx=6, pady=5)
            if kind == "bool":
                control = tk.BooleanVar(value=value)
                ttk.Checkbutton(panel, variable=control).grid(row=row, column=1, sticky="w", padx=6, pady=5)
            elif kind == "choice":
                choices = field["choices"]
                selected = choices.get(str(value), next(iter(choices.values())))
                control = tk.StringVar(value=selected)
                ttk.Combobox(panel, textvariable=control, values=list(choices.values()), state="readonly").grid(
                    row=row, column=1, sticky="ew", padx=6, pady=5)
            else:
                control = tk.StringVar(value=value)
                ttk.Entry(panel, textvariable=control).grid(row=row, column=1, sticky="ew", padx=6, pady=5)
                if kind in ("directory", "file"):
                    ttk.Button(panel, text="浏览…", command=lambda v=control, k=kind: self._choose_draft_path(v, k)).grid(
                        row=row, column=2, padx=6, pady=5)
            self.draft_defaults[key] = (field, control)
        self.saved_draft_defaults = self._draft_export_values()

    def _tab_player_profiles(self, parent):
        from pipeline.player_profiles import SLOT_COUNT, get_profile, load_profiles, default_profile_slot, set_default_profile

        page = self._settings_page(parent, "玩家配置")
        roster = ttk.Treeview(page, show="headings", columns=("slot", "name", "count"), height=SLOT_COUNT,
                              selectmode="browse")
        for column, label, width in (("slot", "槽位", 56), ("name", "配置名称", 245), ("count", "玩家", 110)):
            roster.heading(column, text=label)
            roster.column(column, width=width, stretch=column == "name", anchor="w")
        roster.pack(fill="x", padx=6, pady=(6, 9))
        for slot in range(1, SLOT_COUNT + 1):
            roster.insert("", "end", iid=str(slot))
        status = ttk.Label(page, foreground="#646C79")
        status.pack(anchor="w", padx=6)

        def refresh():
            try:
                profiles = load_profiles()
                status.config(text="")
            except (OSError, ValueError) as error:
                profiles = {}
                status.config(text=f"读取玩家配置失败：{error}")
            for slot in range(1, SLOT_COUNT + 1):
                profile = get_profile(slot, profiles)
                count = len(profile["players"])
                summary = f"{count} 位玩家" if count else "共用表情" if profile["expression_directory"] else "未配置"
                roster.item(str(slot), values=(f"{slot:02d}" + (" ★" if str(slot) == default_profile_slot() else ""), profile["name"], summary))

        def edit_selected(event=None):
            slot = roster.identify_row(event.y) if event else next(iter(roster.selection()), "")
            if slot and edit_player_settings(self.root, profile_slot=int(slot)):
                refresh()

        actions = ttk.Frame(page)
        actions.pack(fill="x", padx=6)
        ttk.Button(actions, text="编辑所选配置…", command=edit_selected).pack(side="left")
        def set_default():
            slot = next(iter(roster.selection()), "")
            try:
                set_default_profile(slot)
                refresh()
                status.config(text="已设为默认全局配置")
            except (OSError, ValueError) as error:
                messagebox.showerror("设置默认配置失败", str(error), parent=self.root)

        ttk.Button(actions, text="设为默认全局配置", command=set_default).pack(side="left", padx=8)
        roster.bind("<Double-1>", edit_selected)
        roster.selection_set("1")
        refresh()

    def _choose_draft_path(self, variable, kind):
        picker = filedialog.askdirectory if kind == "directory" else filedialog.askopenfilename
        if path := picker(parent=self.root):
            variable.set(path)

    def _draft_export_values(self):
        values = {}
        for key, (field, control) in self.draft_defaults.items():
            kind = field["kind"]
            if kind == "choice":
                value = next(key for key, name in field["choices"].items() if name == control.get())
            else:
                value = control.get()
            values[key] = value.strip() if isinstance(value, str) else value
        return values

    def _tab_paths(self, parent):
        page = self._settings_page(parent, PATH_SETTINGS)
        folders = ttk.LabelFrame(page, text="存储位置")
        folders.pack(fill="x", padx=6, pady=5)
        for row, (label, key) in enumerate((("任务工作目录", "workspace_root"), ("模型根目录", "model_root"),
                                             ("模型缓存目录", "model_cache"))):
            self._path_field(folders, row, label, key)
        ttk.Label(folders, text="每个任务在工作目录下仍有自己的 result 和 tmp。缓存留空时沿用系统设置。",
                  foreground="#646C79", wraplength=500).grid(row=3, column=0, columnspan=3, sticky="w", padx=6, pady=(3, 8))

        profile = ttk.LabelFrame(page, text="本机默认配置")
        profile.pack(fill="x", padx=6, pady=5)
        self.profile_button = ttk.Button(profile, text="按本机生成默认配置", command=self._detect_default_profile)
        self.profile_button.pack(anchor="w", padx=6, pady=5)
        self.profile_status = ttk.Label(profile, wraplength=510, justify="left")
        self.profile_status.pack(anchor="w", padx=6, pady=(0, 6))

        models = ttk.LabelFrame(page, text="各模型与运行库")
        models.pack(fill="x", padx=6, pady=5)
        names = ("视觉分类", "Faster Whisper", "Paraformer", "fa-zh 对齐", "AST 场景音", "WavLM 声纹", "SpeexDSP 回声消除")
        for row, (key, label) in enumerate(zip(MODEL_PATHS, names)):
            controls = self._path_field(models, row, label, key, file=key == "aec_library")
            if key == "asr_model":
                self.asr_controls["whisper"].extend(controls)
            elif key in ("paraformer_model", "fa_model"):
                self.asr_controls["paraformer"].extend(controls)
        row = len(MODEL_PATHS)
        ttk.Label(models, text="Demucs 模型名").grid(row=row, column=0, sticky="w", padx=6, pady=4)
        ttk.Entry(models, textvariable=self.v["demucs_model"]).grid(row=row, column=1, sticky="ew", padx=6, pady=4)
        ttk.Label(models, text="./ 开头的路径相对于模型根目录。也可填绝对路径，支持模型 ID 的字段可用 hf: 前缀。",
                  foreground="#646C79", wraplength=510).grid(row=row + 1, column=0, columnspan=3, sticky="w", padx=6, pady=(3, 8))

    def _path_field(self, parent, row, label, key, *, file=False):
        parent.columnconfigure(1, weight=1)
        caption = ttk.Label(parent, text=label)
        caption.grid(row=row, column=0, sticky="w", padx=6, pady=4)
        entry = ttk.Entry(parent, textvariable=self.v[key])
        entry.grid(row=row, column=1, sticky="ew", padx=6, pady=4)
        browse = ttk.Button(parent, text="浏览…", command=lambda: self._pick_dir_into(key, file=file))
        browse.grid(row=row, column=2, padx=6, pady=4)
        return caption, entry, browse

    def _update_asr_controls(self, *_):
        backend = self.v["asr_backend"].get()
        for name, controls in self.asr_controls.items():
            for control in controls:
                control.state(["!disabled" if backend == name else "disabled"])

    def _detect_default_profile(self):
        root = self._model_root()
        if not root.is_dir():
            self.profile_status.config(text=f"模型根目录不存在：{root}")
            return
        self.profile_button.config(state="disabled")
        self.profile_status.config(text="正在检测设备、推理环境和本地模型…")
        interpreter = self._pipeline_py()

        def detect():
            try:
                env = dict(os.environ, PYTHONIOENCODING="utf-8")
                process = subprocess.run([interpreter, "-m", "pipeline.runtime_settings", str(root)],
                                         cwd=ROOT, env=env, capture_output=True, encoding="utf-8",
                                         errors="replace", timeout=60, creationflags=NO_CONSOLE)
                if process.returncode:
                    raise RuntimeError(process.stderr.strip().splitlines()[-1] if process.stderr.strip() else
                                       f"检测程序退出码 {process.returncode}")
                self.q.put(("local_profile", (root, json.loads(process.stdout.splitlines()[-1]), None)))
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, IndexError) as error:
                self.q.put(("local_profile", (root, None, str(error))))

        threading.Thread(target=detect, daemon=True).start()

    def _show_local_profile(self, root, profile, error):
        self.profile_button.config(state="normal")
        if error:
            self.profile_status.config(text="检测失败：" + error)
        elif root != self._model_root():
            self.profile_status.config(text="模型根目录已更改，请重新检测。")
        else:
            for key, value in profile["values"].items():
                self.v[key].set(value)
            self._toggle_video_type()
            self.profile_status.config(text=profile["summary"] + "\n点击「应用」或「确定」保存。")

    def _settings_page(self, nb, title):
        """参数页独立滚动，可通过分隔条调整可见高度。"""
        shell = ttk.Frame(nb)
        if self.settings_only:
            shell.grid(row=0, column=0, sticky="nsew")
            parent = "" if title in ("通用", PATH_SETTINGS, TASK_SETTINGS, "剪映草稿导出", "玩家配置") else TASK_SETTINGS
            self.settings_nav.insert(parent, "end", iid=title, text=title, open=True)
        else:
            nb.add(shell, text=title)
        canvas = tk.Canvas(shell, height=185, highlightthickness=0,
                           background=ttk.Style().lookup("TFrame", "background") or "#f0f0f0")
        scrollbar = ttk.Scrollbar(shell, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        body = ttk.Frame(canvas, padding=6)
        body._settings_canvas = canvas
        window = canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        canvas.bind("<MouseWheel>", lambda event: self._scroll_settings(event, canvas))
        self.settings_pages[title] = body
        return body

    @staticmethod
    def _scroll_settings(event, canvas):
        bounds = canvas.bbox("all")
        if bounds and bounds[3] > canvas.winfo_height():
            steps = -int(event.delta / 120) if abs(event.delta) >= 120 else (-1 if event.delta > 0 else 1)
            canvas.yview_scroll(steps, "units")
        return "break"

    def _bind_settings_scroll(self, page):
        canvas = page._settings_canvas

        def bind_children(widget):
            # 高级文本框保留自身滚动；下拉列表展开后也保留原生行为。
            if not isinstance(widget, tk.Text):
                widget.bind("<MouseWheel>", lambda event: self._scroll_settings(event, canvas))
            for child in widget.winfo_children():
                bind_children(child)

        bind_children(page)

    def _tab_common(self, nb):
        f = self._settings_page(nb, "通用")
        pad = {"padx": 6, "pady": 5}
        env = ttk.LabelFrame(f, text="运行环境")
        env.pack(fill="x", **pad)
        env.columnconfigure(1, weight=1)
        ttk.Label(env, text="模型运行设备").grid(row=0, column=0, sticky="w", **pad)
        ttk.Combobox(env, textvariable=self.v["device"], width=10, state="readonly",
                     values=["cuda", "cpu"]).grid(row=0, column=1, sticky="w", **pad)
        ttk.Label(env, text="阶段2 VLM 与阶段3 ASR / Demucs 共用；场景检测等使用 CPU。",
                  foreground="#777").grid(row=1, column=1, sticky="w", **pad)
        self._path_field(env, 2, "流水线 Python", "py", file=True)
        self._path_field(env, 3, "FFmpeg 工具目录", "ffmpeg_dir")
        ttk.Label(env, text="选择装有分析和草稿依赖的 Python，以及包含 ffmpeg 和 ffprobe 的目录。工具目录留空时自动查找。",
                  wraplength=520, foreground="#777").grid(row=4, column=1, sticky="w", **pad)
        ttk.Button(env, text="检查环境", command=self.check_env).grid(row=4, column=2, **pad)
        ttk.Checkbutton(env, text="并行运行阶段1与阶段3", variable=self.v["parallel"]).grid(row=5, column=1, sticky="w", **pad)
        ttk.Label(env, text="关闭后按阶段顺序执行；阶段2和阶段3共用 GPU 时会依次运行。",
                  foreground="#777").grid(row=6, column=1, sticky="w", **pad)
        setup = ttk.Frame(env)
        setup.grid(row=7, column=1, sticky="w", **pad)
        self.setup_install = ttk.Button(setup, text="一键安装运行环境…", command=lambda: self._run_runtime_setup("Install"))
        self.setup_test = ttk.Button(setup, text="测试安装脚本", command=lambda: self._run_runtime_setup("Test"))
        self.setup_install.pack(side="left", padx=(0, 8))
        self.setup_test.pack(side="left")
        if not self.settings_only:
            players = ttk.LabelFrame(f, text="玩家配置")
            players.pack(fill="x", **pad)
            ttk.Button(players, text="编辑默认玩家配置…", command=self._edit_global_players).pack(side="left", **pad)
            ttk.Label(players, text="共用名单、颜色与默认 PNG 素材目录").pack(side="left", **pad)
        after = ttk.LabelFrame(f, text="完成后")
        after.pack(fill="x", **pad)
        if not self.workbench_receipt:
            browser_label = "打开时间轴浏览页（独立分析控制面板）" if self.settings_only else "打开时间轴浏览页"
            ttk.Checkbutton(after, text=browser_label, variable=self.v["auto_preview"]).pack(side="left", **pad)
        ttk.Checkbutton(after, text="打开结果目录", variable=self.v["auto_open"]).pack(side="left", **pad)
        if self.settings_only:
            self.env_output = ttk.LabelFrame(f, text="环境检查结果")
            self.log = scrolledtext.ScrolledText(self.env_output, height=8, state="disabled", font=("Consolas", 9))
            self.log.pack(fill="both", padx=6, pady=5)

    def _edit_global_players(self):
        from pipeline.player_profiles import default_profile_slot
        return edit_player_settings(self.root, profile_slot=int(default_profile_slot() or 1))

    def _tab_phase1(self, nb):
        f = self._settings_page(nb, SCENE_TAB)
        pad = {"padx": 6, "pady": 5}
        sampling = ttk.LabelFrame(f, text="场景边界与图片采样")
        sampling.pack(fill="x", **pad)
        ttk.Label(sampling, text="采样频率（帧/秒）").grid(row=0, column=0, sticky="w", **pad)
        ttk.Combobox(sampling, textvariable=self.v["scene_sample_fps"],
                     values=["2", "5", "10", "15", "30", "60"], width=6).grid(row=0, column=1, **pad)
        ttk.Label(sampling, text="最短场景（秒）").grid(row=0, column=2, sticky="w", **pad)
        ttk.Spinbox(sampling, textvariable=self.v["scene_min_sec"], from_=0.1, to=10,
                    increment=0.1, width=6).grid(row=0, column=3, **pad)
        ttk.Label(sampling, text="每场景图片数").grid(row=0, column=4, sticky="w", **pad)
        ttk.Combobox(sampling, textvariable=self.v["scene_image_count"], values=["1", "2", "4"],
                     state="readonly", width=4).grid(row=0, column=5, **pad)
        ttk.Checkbutton(sampling, text="随采样频率自动适配变化量阈值与参考窗口",
                        variable=self.v["scene_adapt_sampling"]).grid(row=1, column=0, columnspan=6, sticky="w", **pad)
        self.scene_black_option = ttk.Checkbutton(sampling, text="补充分割持续黑屏（CPU，复用采样帧）",
                        variable=self.v["scene_black_enabled"])
        self.scene_black_option.grid(row=2, column=0, columnspan=6, sticky="w", **pad)
        ttk.Label(sampling, text="最长区间（秒，0关闭）").grid(row=3, column=0, sticky="w", **pad)
        ttk.Spinbox(sampling, textvariable=self.v["scene_max_sec"], from_=0, to=3600,
                    increment=5, width=7).grid(row=3, column=1, **pad)
        ttk.Label(sampling, text="过长区间拆分后逐段CPU复查，再提取图片。",
                  foreground="#777").grid(row=3, column=2, columnspan=4, sticky="w", **pad)
        ttk.Label(sampling, text="最短场景仅针对阶段一：用于场景检测，短于该值的区间只取起点1图；阶段二切分不受此限制。",
                  foreground='#777', wraplength=640).grid(row=4, column=0, columnspan=6, sticky='w', **pad)
        ttk.Label(sampling, text="截图提取线程数").grid(row=5, column=0, sticky='w', **pad)
        ttk.Spinbox(sampling, textvariable=self.v['scene_thumbnail_workers'], from_=1, to=16,
                    increment=1, width=7).grid(row=5, column=1, **pad)
        ttk.Label(sampling, text='仅并行取图、缩放和保存；1为串行，主场景检测不变。',
                  foreground='#777').grid(row=5, column=2, columnspan=4, sticky='w', **pad)
        ttk.Label(sampling, text="图片在阶段1提取，供阶段2分类；调整以上采样参数后需重跑阶段1、2。",
                  foreground="#777").grid(row=6, column=0, columnspan=6, sticky="w", **pad)
        death = self.death_frame = ttk.LabelFrame(f, text="死亡检测 · 阶段1后、阶段2前")
        death.pack(fill="x", **pad)
        ttk.Checkbutton(death, text="启用死亡检测", variable=self.v["death"],
                        command=self._toggle_death).grid(row=0, column=0, sticky="w", **pad)
        self.death_options = ttk.Frame(death)
        self.death_options.grid(row=1, column=0, sticky="ew", **pad)
        ttk.Label(self.death_options, text="红色饱和度下限").grid(row=0, column=0, sticky="w", **pad)
        ttk.Spinbox(self.death_options, textvariable=self.v["death_sat"], from_=0.05, to=1,
                    increment=0.05, width=5).grid(row=0, column=1, **pad)
        ttk.Checkbutton(self.death_options, text="CPU 字形检测",
                        variable=self.v["death_glyph"]).grid(row=0, column=2, sticky="w", **pad)
        ttk.Label(self.death_options, text="字形阈值").grid(row=0, column=3, **pad)
        ttk.Spinbox(self.death_options, textvariable=self.v["death_glyph_threshold"], from_=0.05, to=1,
                    increment=0.05, width=5).grid(row=0, column=4, **pad)
        ttk.Checkbutton(self.death_options, text="增补疑似场景供阶段2确认（每区域1帧）",
                        variable=self.v["death_gpu"]).grid(row=1, column=0, columnspan=5, sticky="w", **pad)

    def _tab_phase2(self, nb):
        f = self._settings_page(nb, CLASSIFY_TAB)
        pad = {"padx": 6, "pady": 5}
        model = ttk.LabelFrame(f, text="视觉模型（VLM）")
        model.pack(fill="x", **pad)
        model.columnconfigure(1, weight=1)
        ttk.Label(model, text="模型路径").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(model, textvariable=self.v["vlm_model"]).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(model, text="浏览…", command=lambda: self._pick_dir_into("vlm_model")).grid(row=0, column=2, **pad)
        ttk.Checkbutton(model, text="4-bit 量化（节省显存）",
                        variable=self.v["vlm_4bit"]).grid(row=1, column=1, sticky="w", **pad)
        inference = ttk.LabelFrame(f, text="分类推理")
        inference.pack(fill="x", **pad)
        ttk.Label(inference, text="推理批大小（场景数）").grid(row=0, column=0, sticky="w", **pad)
        ttk.Combobox(inference, textvariable=self.v["vlm_batch"], values=["1", "2", "4", "8"],
                     state="readonly", width=8).grid(row=0, column=1, sticky="w", **pad)
        self.vlm_load_hint_var = tk.StringVar()
        def update_load_hint(*_):
            self.vlm_load_hint_var.set(vlm_load_hint(self.v['vlm_batch'].get(), self.v['scene_image_count'].get()))
        for key in ('vlm_batch', 'scene_image_count'):
            self.v[key].trace_add('write', update_load_hint)
        update_load_hint()
        ttk.Label(inference, textvariable=self.vlm_load_hint_var, wraplength=540,
                  foreground='#777').grid(row=1, column=0, columnspan=3, sticky='w', **pad)
        ttk.Label(inference, text="最大输出长度（tokens）").grid(row=2, column=0, sticky="w", **pad)
        ttk.Entry(inference, textvariable=self.v["vlm_tokens"], width=10).grid(row=2, column=1, sticky="w", **pad)
        dedup = ttk.LabelFrame(f, text='提交VLM前 · CPU场景内图片去重')
        dedup.pack(fill='x', **pad)
        ttk.Checkbutton(dedup, text='启用相似图片去重', variable=self.v['scene_dedup_enabled']).grid(
            row=0, column=0, sticky='w', **pad)
        ttk.Label(dedup, text='相似度阈值').grid(row=0, column=1, **pad)
        ttk.Spinbox(dedup, textvariable=self.v['scene_dedup_threshold'], from_=0.5, to=1,
                    increment=0.005, width=7).grid(row=0, column=2, **pad)
        ttk.Label(dedup, text='CPU线程数').grid(row=1, column=0, sticky='w', **pad)
        ttk.Spinbox(dedup, textvariable=self.v['scene_dedup_workers'], from_=1, to=16,
                    increment=1, width=7).grid(row=1, column=1, sticky='w', **pad)
        ttk.Label(dedup, text='0~1，越高越保守；按场景并行去重，全部完成再组批。保留原图片和采样时间。调整后重跑阶段2。',
                  wraplength=540, foreground='#777').grid(row=2, column=0, columnspan=3, sticky='w', **pad)
        ttk.Label(f, text="使用阶段1生成的场景图片。图片数量在阶段1设置；更换模型后，选择 redo 重跑阶段2。",
                  foreground="#777").pack(anchor="w", **pad)

    def _toggle_video_type(self):
        if self.v["video_type"].get() == "vlog":
            self.death_frame.pack_forget()
            self.scene_black_option.grid_remove()
        else:
            self.death_frame.pack(fill="x", padx=6, pady=5)
            self.scene_black_option.grid()
        self._toggle_death()
        self._toggle_tracks()
        self.player_voice_switch.configure(variable=self._player_voice_option())
        self._toggle_player_voice()

    def _player_voice_option(self):
        return self.v["player_voice_" + self.v["video_type"].get()]

    def _toggle_player_voice(self):
        self.player_voice_count_widget.configure(state="readonly" if self._player_voice_option().get() else "disabled")

    def _toggle_death(self):
        if self.v["death"].get():
            self.death_options.grid()
        else:
            self.death_options.grid_remove()

    def check_env(self):
        """在日志区打印流水线解释器的依赖与 GPU 情况，便于衔接前自检。"""
        asr_module = "sherpa_onnx" if self.v["asr_backend"].get() == "paraformer" else "faster_whisper"
        modules = ["PIL", "torch", asr_module, "transformers", "bitsandbytes", "demucs", "numpy", "scipy"]
        code = (
            "import sys, shutil, importlib as il, importlib.util as u\n"
            "print('解释器:', sys.executable)\n"
            "print('版本  :', sys.version.split()[0])\n"
            "for tool in ('ffmpeg', 'ffprobe'):\n"
            "    print(tool + ':', shutil.which(tool) or '未找到')\n"
            "for m in ('pipeline.native_pipeline', 'pipeline.preview', 'pipeline.draft_export'):\n"
            "    try:\n"
            "        il.import_module(m)\n"
            "        print('  OK   ', m)\n"
            "    except Exception as e:\n"
            "        print('  失败 ', m, ':', e)\n"
            f"for m in {modules!r}:\n"
            "    print(('  OK   ' if u.find_spec(m) else '  缺失 '), m)\n"
            "try:\n"
            "    import torch\n"
            "    print('CUDA  :', torch.cuda.is_available(),\n"
            "          torch.cuda.get_device_name(0) if torch.cuda.is_available() else '')\n"
            "    from pipeline.gpu import require_cuda\n"
            "    require_cuda()\n"
            "    print('GPU kernel: OK')\n"
            "except Exception as e:\n"
            "    print('torch 检查失败:', e)\n"
        )

        def work():
            try:
                r = subprocess.run([self._pipeline_py(), "-c", code], cwd=ROOT,
                                   env=dict(os.environ, PYTHONIOENCODING="utf-8") | self._media_tool_env(),
                                   capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=240, creationflags=NO_CONSOLE)
                self.q.put(("log", (r.stdout or "") + (r.stderr or "")))
            except Exception as e:
                self.q.put(("log", f"环境检查失败: {e}\n"))

        if hasattr(self, "env_output"):
            self.env_output.pack(fill="both", padx=6, pady=5)
        self._clear_log()
        self._append(f"环境检查：{self._pipeline_py()}\n")
        threading.Thread(target=work, daemon=True).start()

    def _run_runtime_setup(self, mode):
        if getattr(self, "runtime_setup_running", False) or self.running:
            return
        if mode == "Install" and not messagebox.askokcancel(
            "一键安装运行环境",
            "将下载缺少的 Python、依赖和模型到当前程序目录。模型可能占用数 GB，安装验证通过后才更新配置。\n\n继续安装？",
            parent=self.root,
        ):
            return
        executable = shutil.which("powershell.exe")
        if not executable:
            messagebox.showerror("无法启动安装脚本", "找不到 Windows PowerShell。", parent=self.root)
            return
        values = self._settings_values()
        for button in (self.setup_install, self.setup_test):
            button.state(["disabled"])
        self.runtime_setup_running = True
        if hasattr(self, "env_output"):
            self.env_output.pack(fill="both", expand=True, padx=6, pady=5)
        self._clear_log()
        self._append("开始测试安装脚本（离线）。\n" if mode == "Test" else "开始安装运行环境。\n")

        def setup_worker():
            command = [executable, "-NoProfile", "-ExecutionPolicy", "RemoteSigned",
                       "-File", os.path.join(ROOT, "Setup-Video-Environment.ps1"), "-Mode", mode, "-ReadOptions"]
            error = None
            try:
                with subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                      creationflags=NO_CONSOLE) as process:
                    process.stdin.write(json.dumps(values, ensure_ascii=False))
                    process.stdin.close()
                    for line in process.stdout:
                        self.q.put(("log", line))
                    if process.wait():
                        error = f"脚本退出码 {process.returncode}，详情见上方日志。"
            except OSError as exc:
                error = str(exc)
            self.q.put(("runtime_setup_done", (mode, values, error)))

        threading.Thread(target=setup_worker, daemon=True).start()

    def _runtime_setup_done(self, mode, started_values, error):
        self.runtime_setup_running = False
        for button in (self.setup_install, self.setup_test):
            button.state(["!disabled"])
        if error:
            self._append(f"运行环境操作失败：{error}\n", "err")
            return
        if mode == "Install":
            keys = ("py", "ffmpeg_dir", "model_root", "model_cache", "device", "asr_backend", *MODEL_PATHS)
            try:
                saved = json.loads(Path(SETTINGS).read_text(encoding="utf-8-sig"))
                if not isinstance(saved, dict):
                    raise ValueError("全局配置格式无效。")
            except (OSError, ValueError) as exc:
                self._append(f"安装结束，但无法回读全局配置：{exc}\n", "err")
                return
            for key in keys:
                if key in saved:
                    if self.v[key].get() == started_values[key]:
                        self.v[key].set(saved[key])
                    self.saved_settings[key] = saved[key]
            self._append("安装通过，全局运行环境已更新。\n", "ok")
        else:
            self._append("离线测试通过。未下载、未安装，配置未改动。\n", "ok")

    def _build_audio_tracks(self, parent):
        pad = {"padx": 6, "pady": 4}
        au = ttk.LabelFrame(parent, text="音轨来源")
        au.pack(fill="x", **pad)
        self.track_mode = tk.BooleanVar()
        modes = ttk.Frame(au)
        modes.grid(row=0, column=0, columnspan=4, sticky="w", **pad)
        self.split_tracks = ttk.Radiobutton(modes, text="已分轨", variable=self.track_mode,
                                            value=False, command=self._select_track_mode)
        self.split_tracks.pack(side="left", padx=(0, 12))
        self.mixed_track = ttk.Radiobutton(modes, text="混合音轨", variable=self.track_mode,
                                          value=True, command=self._select_track_mode)
        self.mixed_track.pack(side="left")
        self.track_boxes = {}
        for row, col, key, label in (
            (1, 0, "game_track", "游戏轨"), (1, 2, "voice_track", "人声轨"),
            (2, 0, "source_track", "混合源轨"),
        ):
            ttk.Label(au, text=label).grid(row=row, column=col, sticky="e", **pad)
            box = ttk.Combobox(au, width=24, state="disabled")
            box.grid(row=row, column=col + 1, sticky="ew", **pad)
            box.bind("<<ComboboxSelected>>", lambda event, key=key:
                     self.v[key].set(str(event.widget.current())))
            self.track_boxes[key] = box
        au.columnconfigure(1, weight=1)
        au.columnconfigure(3, weight=1)
        ttk.Button(au, text="重新检测", command=self.detect_tracks).grid(row=2, column=3, sticky="w", **pad)
        self.lbl_tracks = ttk.Label(au, text="选择视频后自动检测音轨。", foreground="#777")
        self.lbl_tracks.grid(row=3, column=0, columnspan=4, sticky="w", padx=6)
        au.bind("<Configure>", lambda event: self.lbl_tracks.configure(
            wraplength=max(240, event.width - 20)))

    def _tab_phase3(self, nb):
        f = self._settings_page(nb, AUDIO_TAB)
        pad = {"padx": 6, "pady": 5}
        if not self.settings_only:
            self._build_audio_tracks(f)
        preprocess = ttk.LabelFrame(f, text="玩家语音预处理")
        preprocess.pack(fill="x", **pad)
        ttk.Checkbutton(preprocess, text="参考游戏轨消除麦克风中的电视游戏声（CPU，仅分轨）",
                        variable=self.v["aec_enabled"]).pack(anchor="w", **pad)
        ttk.Checkbutton(preprocess, text="人声轨经 Demucs 提干声后转写（只处理人声轨）",
                        variable=self.v["voice_sep"]).pack(anchor="w", **pad)
        asr = ttk.LabelFrame(f, text="语音转写（ASR，玩家与 NPC 共用）")
        asr.pack(fill="x", **pad)
        asr.columnconfigure(1, weight=1)
        self.asr_controls["whisper"].extend(self._path_field(asr, 0, "Whisper 模型路径", "asr_model"))
        options = ttk.Frame(asr)
        options.grid(row=1, column=0, columnspan=3, sticky="w", **pad)
        ttk.Label(options, text="识别语言").pack(side="left", padx=6)
        ttk.Combobox(options, textvariable=self.v["asr_lang"], width=8,
                     values=["zh", "en", "ja", "ko", "auto"]).pack(side="left", padx=6)
        whisper_options = (
            ttk.Label(options, text="搜索束宽（beam_size）"),
            ttk.Entry(options, textvariable=self.v["asr_beam"], width=6),
            ttk.Label(options, text="转写批大小"),
            ttk.Combobox(options, textvariable=self.v["asr_batch"], values=["1", "2", "4", "8"],
                         width=4, state="readonly"),
        )
        for widget in whisper_options:
            widget.pack(side="left", padx=6)
        self.asr_controls["whisper"].extend(whisper_options)
        backend = ttk.Frame(asr)
        backend.grid(row=2, column=0, columnspan=3, sticky="w", **pad)
        ttk.Label(backend, text="识别方案").pack(side="left", padx=6)
        ttk.Combobox(backend, textvariable=self.v["asr_backend"], values=["whisper", "paraformer"],
                     state="readonly", width=12).pack(side="left", padx=6)
        ttk.Label(backend, text="paraformer = CPU INT8 ONNX + fa-zh").pack(side="left", padx=6)
        for row, title, key in ((3, "Paraformer（CPU ONNX）", "paraformer_model"), (4, "fa-zh 模型路径", "fa_model")):
            self.asr_controls["paraformer"].extend(self._path_field(asr, row, title, key))
        alignment = ttk.Frame(asr)
        alignment.grid(row=5, column=0, columnspan=3, sticky="w", **pad)
        alignment_options = (
            ttk.Label(alignment, text="fa-zh 设备"),
            ttk.Combobox(alignment, textvariable=self.v["fa_device"], values=["cpu", "cuda"],
                         state="readonly", width=6),
            ttk.Label(alignment, text="fa-zh 对齐批大小"),
            ttk.Combobox(alignment, textvariable=self.v["fa_batch"], values=["1", "2", "4", "8", "16", "32"],
                         state="readonly", width=4),
        )
        for widget in alignment_options:
            widget.pack(side="left", padx=6)
        self.asr_controls["paraformer"].extend(alignment_options)
        voices = ttk.LabelFrame(f, text="玩家声纹分类")
        voices.pack(fill="x", **pad)
        self.player_voice_switch = ttk.Checkbutton(voices, text="启用玩家声纹分类",
                                                  variable=self._player_voice_option(),
                                                  command=self._toggle_player_voice)
        self.player_voice_switch.pack(side="left", **pad)
        ttk.Label(voices, text="玩家人数").pack(side="left", **pad)
        self.player_voice_count_widget = ttk.Combobox(
            voices, textvariable=self.v["player_voice_count"], width=4,
            values=list(range(1, MAX_PLAYERS + 1)), state="readonly")
        self.player_voice_count_widget.pack(side="left", **pad)
        ttk.Label(voices, text="Game 默认开启，Vlog 默认关闭。").pack(side="left", **pad)
        ttk.Label(f, justify="left", foreground="#777", text=(
            "玩家语音来自人声轨，NPC 语音来自游戏轨。转写批大小为1时逐块处理。\n"
            "混合音轨模式只分析分离源轨；分离人声可能影响 NPC 转写，多轨录像优先使用已分轨模式。"
        )).pack(anchor="w", **pad)

    def _tab_extra(self, nb):
        f = self._settings_page(nb, "高级覆盖")
        ttk.Label(f, text="额外 --set 覆盖（每行一条，形如 phase3.vad.sil_db=-40；"
                          "会覆盖上面同名参数）").pack(anchor="w", padx=6, pady=4)
        self.extra = tk.Text(f, height=5, font=("Consolas", 9))
        self.extra.pack(fill="both", expand=True, padx=6, pady=4)

    def _mixed_audio(self):
        return (getattr(self, "track_count", 0) == 1 or self.v["video_type"].get() == "vlog"
                or self.v["mixed"].get())

    def _select_track_mode(self):
        self.v["mixed"].set(self.track_mode.get())
        self._toggle_tracks()

    def _refresh_task_actions(self, *_):
        if not hasattr(self, "btn_save_task"):
            return
        available = (not self.running and not self.saving_task and not self.task_profile_error
                     and self.track_probe_after is None
                     and os.path.isfile(self.v["video"].get().strip()))
        selected = any(self.v[f"p{n}"].get() for n in PHASE_LABELS)
        self.btn_save_task.configure(state="normal" if available and not self.probing_tracks else "disabled")
        can_start = available and selected and (not self.v["p3"].get() or not self.probing_tracks)
        self.btn_start.configure(state="normal" if can_start else "disabled")

    def _set_task_inputs_locked(self, locked):
        """Disable only editable controls; keep notebook navigation and the log usable."""
        if locked:
            def visit(parent):
                for widget in parent.winfo_children():
                    if isinstance(widget, (ttk.Entry, ttk.Button, ttk.Checkbutton, ttk.Radiobutton, ttk.Combobox)):
                        if not widget.instate(["disabled"]):
                            widget.state(["disabled"])
                            self.locked_widgets.append(widget)
                    elif isinstance(widget, tk.Text) and widget.cget("state") == "normal":
                        widget.configure(state="disabled")
                        self.locked_widgets.append(widget)
                    visit(widget)
            for parent in self.task_input_panels:
                visit(parent)
        else:
            for widget in self.locked_widgets:
                if isinstance(widget, tk.Text):
                    widget.configure(state="normal")
                else:
                    widget.state(["!disabled"])
            self.locked_widgets.clear()
            self._toggle_video_type()
            self._update_asr_controls()
        self._refresh_task_actions()

    def _load_task_profile(self, video):
        from pipeline.native_pipeline import NON_TASK_FIELDS, preferences, task_preferences
        workdir = self._workdir()
        key = (str(Path(video).resolve()), workdir) if video and workdir else None
        if key is None:
            self.task_profile_key = None
            self.task_profile_error = ""
            self.task_status.configure(text="请选择视频以读取任务配置。")
            return
        if key == self.task_profile_key:
            return
        try:
            values, saved = task_preferences({"video": video, "result": str(Path(workdir) / "result")},
                                              defaults=preferences(SETTINGS))
        except (OSError, ValueError) as exc:
            self.task_profile_key = None
            self.task_profile_error = str(exc)
            self.task_status.configure(text=f"读取任务配置失败：{exc}")
            return
        self.task_profile_key = key
        self.task_profile_error = ""
        for name, value in values.items():
            if name in self.v and name not in NON_TASK_FIELDS and name != "extra":
                self.v[name].set(value)
        self.extra.delete("1.0", "end")
        self.extra.insert("1.0", values["extra"])
        self._toggle_video_type()
        self.task_status.configure(text=("已载入任务配置" if saved else "使用全局默认配置")
                                   + " · 保存只影响当前任务")

    def _toggle_tracks(self):
        mixed = self._mixed_audio()
        if hasattr(self, "track_boxes"):
            ready = self.track_count > 0 and not getattr(self, "running", False) and not getattr(self, "saving_task", False)
            vlog = self.v["video_type"].get() == "vlog"
            usable = ready and (not vlog or self.track_count == 1)
            self.track_mode.set(mixed)
            self.split_tracks.configure(state="normal" if usable and self.track_count >= 2 else "disabled")
            self.mixed_track.configure(state="normal" if usable and self.track_count >= 2 else "disabled")
            for key, box in self.track_boxes.items():
                active = usable and mixed == (key == "source_track")
                box.configure(state="readonly" if active else "disabled")
        if not hasattr(self, "status"):      # 状态栏尚未创建（构建 UI 期间）
            return
        self.status.config(text=(
            "当前：混合音轨 —— 仅分析分离源轨，其它音轨不转写，NPC 人声可能被 Demucs 剥离。"
            if mixed else
            "当前：已分轨 —— 玩家语音取自人声轨，NPC 语音取自游戏轨（保留 NPC 转写）。"))

    def _check_audio(self):
        video = self.v["video"].get().strip()
        if not os.path.isfile(video):
            messagebox.showwarning("缺少视频", "请先选择有效的视频文件。")
            return
        AudioCheckDialog(self.root, video)

    def _schedule_track_probe(self, *_):
        if self.running or self.saving_task:
            return
        self._reset_track_probe()
        self.track_probe_after = self.root.after(350, self.detect_tracks)
        self._refresh_task_actions()

    def _reset_track_probe(self):
        if self.track_probe_after is not None:
            self.root.after_cancel(self.track_probe_after)
            self.track_probe_after = None
        self.track_probe_id += 1
        self.track_count = 0
        self.probing_tracks = bool(self.v["video"].get().strip())
        self.track_probe_message = ("正在检测当前视频的音轨…" if self.v["video"].get().strip()
                                    else "请先选择视频。")
        for box in self.track_boxes.values():
            box.configure(values=())
            box.set("")
        self.lbl_tracks.configure(text=self.track_probe_message, foreground="#777")
        self._toggle_tracks()
        self._refresh_task_actions()

    def detect_tracks(self):
        if self.running or self.saving_task:
            return
        self._reset_track_probe()
        video = self.v["video"].get().strip()
        self._load_task_profile(video)
        self._refresh_task_actions()
        if not video:
            return
        probe_id = self.track_probe_id
        if not os.path.isfile(video):
            self._show_track_probe(probe_id, [], "未找到视频文件，请检查路径。")
            return
        try:
            tools = self._media_tool_env()
        except ValueError as exc:
            self._show_track_probe(probe_id, [], f"音轨检测失败：{exc}")
            return

        def probe():
            try:
                ffprobe = shutil.which("ffprobe", path=tools.get("PATH"))
                if not ffprobe:
                    raise RuntimeError("未在 PATH 中找到 ffprobe。")
                cmd = [ffprobe, "-v", "error", "-select_streams", "a", "-show_entries",
                       "stream=codec_name:stream_tags=language,title", "-of", "json", video]
                result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                        errors="replace", timeout=60, creationflags=NO_CONSOLE)
                if result.returncode:
                    raise RuntimeError(result.stderr.strip() or "ffprobe 无法读取视频。")
                streams = json.loads(result.stdout).get("streams", [])
                self.q.put(("audio_probe", (probe_id, streams, "")))
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                self.q.put(("audio_probe", (probe_id, [], f"音轨检测失败：{exc}")))

        threading.Thread(target=probe, daemon=True).start()

    def _show_track_probe(self, probe_id, streams, error):
        if probe_id != self.track_probe_id:
            return
        self.probing_tracks = False
        self.track_count = len(streams)
        if not streams:
            self.track_probe_message = error or "这个视频没有音轨。"
            self.lbl_tracks.configure(text=self.track_probe_message, foreground="#c0392b")
            self._toggle_tracks()
            self._refresh_task_actions()
            return
        labels = []
        for index, stream in enumerate(streams):  # ffmpeg 的 0:a:index，不是容器流编号
            tags = {key.lower(): value for key, value in (stream.get("tags") or {}).items()}
            detail = tags.get("title") or tags.get("language") or stream.get("codec_name", "")
            labels.append(f"第 {index + 1} 轨" + (f" · {detail}" if detail else ""))
        for key, box in self.track_boxes.items():
            box.configure(values=labels)
            try:
                index = int(self.v[key].get())
            except (ValueError, TypeError):
                index = -1
            if not 0 <= index < self.track_count:
                index = int(key == "voice_track" and self.track_count >= 2)
            if (key == "voice_track" and self.track_count >= 2
                    and index == int(self.v["game_track"].get())):
                index = 1 if index == 0 else 0
            box.current(index)
            if self.track_count >= 2 or key == "source_track":
                self.v[key].set(str(index))
        self.track_probe_message = f"检测到 {self.track_count} 条音轨。"
        if self.track_count == 1:
            self.track_probe_message += " 使用第 1 轨作为混合音轨。"
        self.lbl_tracks.configure(text=self.track_probe_message, foreground="#0F6E56")
        self._toggle_tracks()
        self._refresh_task_actions()

    # ------------------------------------------------------------- 选择器
    def _workspace_root(self):
        return directory(self.v["workspace_root"].get(), ROOT)

    def _model_root(self):
        return directory(self.v["model_root"].get(), Path(ROOT) / "models")

    def _pick_video(self):
        p = filedialog.askopenfilename(title="选择要分析的视频", filetypes=VIDEO_TYPES)
        if p:
            self.v["video"].set(p)
            current = self.v["workdir"].get().strip()
            if current:
                current = directory(current, self._workspace_root(), base=self._workspace_root())
                base = current if current in (self._workspace_root(), Path(ROOT)) else current.parent
            else:
                base = self._workspace_root()
            self.v["workdir"].set(str(base / Path(p).stem))

    def _pick_workdir(self):
        p = filedialog.askdirectory(title="选择工作目录", initialdir=str(self._workspace_root()))
        if p:
            self.v["workdir"].set(p)

    def _pick_dir_into(self, key, *, file=False):
        root = self._model_root()
        chooser = filedialog.askopenfilename if file else filedialog.askdirectory
        initial = self._workspace_root() if key == "workspace_root" else root
        p = chooser(title="选择文件" if file else "选择目录", initialdir=str(initial), parent=self.root)
        if p:
            self.v[key].set(model_setting(p, root) if key in MODEL_PATHS else p)

    # ------------------------------------------------------------- 参数组装
    def _overrides(self):
        return task_overrides({key: var.get() for key, var in self.v.items()},
                              self._model_root(), getattr(self, "track_count", 0))

    def _pipeline_py(self):
        interpreter = self.v["py"].get().strip()
        if "/" in interpreter or "\\" in interpreter:
            return str(directory(interpreter, ROOT))
        return interpreter or default_pipeline_python()

    def _media_tool_env(self):
        return media_tool_environment(self.v["ffmpeg_dir"].get(), base=Path(ROOT))

    def _build_jobs(self):
        values = self._settings_values()
        if not any(values[f"p{n}"] for n in PHASE_LABELS):
            return []
        return task_jobs(values, self._workdir(), self._pipeline_py(), self._overrides())

    def _task_snapshot(self):
        values = self._settings_values()
        video = Path(values["video"].strip()).expanduser().resolve()
        workdir = self._workdir()
        if not values["video"].strip() or not video.is_file() or not workdir:
            raise ValueError("请先选择有效的视频文件和工作目录。")
        if self.track_probe_after is not None or self.task_profile_error:
            raise ValueError(self.task_profile_error or "请等待任务配置加载。")
        values["video"] = str(video)
        if values["video_type"] not in ("game", "vlog") or values["reuse"] not in ("reuse", "redo"):
            raise ValueError("请选择有效的视频类型和产物策略。")
        if values["p3"]:
            count = self.track_count
            if not count:
                raise ValueError(self.track_probe_message or "这个视频没有音轨，无法执行阶段 3。")
            if values["video_type"] == "vlog" and count != 1:
                raise ValueError(f"Vlog 第三阶段需要一条音轨，当前视频有 {count} 条。")
            keys = ("source_track",) if self._mixed_audio() else ("game_track", "voice_track")
            try:
                tracks = [int(values[key]) for key in keys]
            except (TypeError, ValueError):
                tracks = []
            if (len(tracks) != len(keys) or any(not 0 <= index < count for index in tracks)
                    or len(set(tracks)) != len(tracks)):
                raise ValueError("请选择有效且不同的游戏轨和人声轨，或使用混合音轨。")
        overrides = task_overrides(values, self._model_root(), self.track_count)
        return values, Path(workdir), video, overrides

    def save_task(self):
        if self.running or self.saving_task or self.probing_tracks:
            return
        try:
            values, workdir, video, _ = self._task_snapshot()
        except (OSError, ValueError) as exc:
            messagebox.showerror("任务配置未保存", str(exc), parent=self.root)
            return
        self.saving_task = True
        self._set_task_inputs_locked(True)
        self.task_status.configure(text="正在保存任务配置…")

        def worker():
            from pipeline.native_pipeline import save_task_settings
            try:
                path = save_task_settings(values, workdir, video)
                self.q.put(("task_saved", (path, None)))
            except (OSError, ValueError) as exc:
                self.q.put(("task_saved", (None, str(exc))))

        threading.Thread(target=worker, daemon=True).start()

    def _task_save_finished(self, path, error):
        if self.saving_task:
            self.saving_task = False
            self._set_task_inputs_locked(False)
        if error:
            self.task_status.configure(text=f"保存任务配置失败：{error}")
            self._append(f"保存任务配置失败：{error}\n", "err")
        else:
            self.task_status.configure(text=f"已保存任务配置：{path}")
            self._append(f"已保存任务配置：{path}\n", "ok")

    # ------------------------------------------------------------- 执行
    def start(self):
        if self.running or self.saving_task or (self.probing_tracks and self.v["p3"].get()):
            return
        if not any(self.v[key].get() for key in ("p1", "p2", "p3")):
            messagebox.showwarning("缺少阶段", "请至少勾选一个执行阶段。")
            return
        try:
            values, workdir, video, overrides = self._task_snapshot()
            self.jobs = task_jobs(values, str(workdir), self._pipeline_py(), overrides)
            self.run_media_env = self._media_tool_env()
            task_id = uuid.uuid4().hex
            for _, cmd in self.jobs:
                cmd.extend(['--task-id', task_id])
        except Exception as e:
            messagebox.showerror("参数错误", str(e))
            return
        if not self._save_settings():
            return
        cache = values["model_cache"].strip()
        self.run_cache_env = cache_environment(directory(cache, ROOT) if cache else None)
        self.run_result_dir = str(workdir / "result")
        self.run_video = str(video)
        self.run_auto_open = values["auto_open"]
        preview = None
        if values["auto_preview"] and not self.workbench_receipt:
            preview = (self.run_result_dir, self.run_video, self._pipeline_py())
        self.running = True
        self.stop_requested = False
        self.t0 = time.monotonic()
        self.phase_dur, self.phase_t0 = {}, {}
        self._progress_protocol_phases = set()
        selected = {n for n in PHASE_LABELS if values[f"p{n}"]}
        for n in PHASE_LABELS:
            self._set_phase(n, "等待" if n in selected else "未选", 0)
        self._clear_log()
        self.q.put(("log", f"任务 ID：{task_id}\n"))
        self._set_task_inputs_locked(True)
        self.btn_stop.config(state="normal")
        self.lbl_total.config(text="运行中…", foreground="#b8860b")
        threading.Thread(target=self._worker, args=(preview, values, workdir, video, task_id), daemon=True).start()

    def _worker(self, preview, values, workdir, video, task_id):
        try:
            from pipeline.native_pipeline import save_task_settings
            try:
                path = save_task_settings(values, workdir, video)
            except (OSError, ValueError) as exc:
                self.q.put(("task_saved", (None, str(exc))))
                self.q.put(("fail", f"任务配置未保存，未开始执行：{exc}"))
                return
            self.q.put(("task_saved", (path, None)))
            for name, cmd in self.jobs:
                if self.stop_requested:
                    break
                self.q.put(("log", f"\n===== 启动 {name} =====\n{' '.join(cmd)}\n"))
                rc = self._spawn(cmd)
                if self.stop_requested:
                    self.q.put(("fail", "已被用户停止"))
                    return
                if rc != 0:
                    self.q.put(("fail", f"{name} 退出码 {rc}（详见日志）"))
                    return
            if self.stop_requested:
                self.q.put(("fail", "已停止"))
                return
            if preview:
                self.q.put(("log", "\n===== 打开公共时间轴浏览页 =====\n"))
                try:
                    self._open_timeline_page(*preview, media_env=self.run_media_env)
                    self.q.put(("log", "已打开时间轴浏览页并加载当前工作目录与视频。\n"))
                except Exception as e:
                    self.q.put(("log", f"无法打开时间轴浏览页：{e}\n"))
            self._record_recent_task(task_id)
            self.q.put(("done", "全部完成"))
        except Exception as e:
            self.q.put(("fail", f"执行异常: {e}"))

    def _spawn(self, cmd):
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        env.update(self.run_media_env)
        env.update(getattr(self, "run_cache_env", {}))
        flags = (subprocess.CREATE_NEW_PROCESS_GROUP | NO_CONSOLE) if os.name == "nt" else 0
        proc = self.proc = subprocess.Popen(
            cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", env=env,
            creationflags=flags, start_new_session=os.name != "nt", bufsize=1)
        try:
            if self.stop_requested:
                self._stop_process(proc)
            with proc.stdout:
                for line in proc.stdout:
                    self.q.put(("line", line))
            return proc.wait()
        finally:
            self.proc = None

    def _workdir(self):
        wd = self.v["workdir"].get().strip()
        base = self._workspace_root()
        if not wd:
            video = self.v["video"].get().strip()
            if not video:
                return None
            return str(base / Path(video).stem)
        return str(directory(wd, base, base=base))

    def _open_timeline_page(self, result_dir, video, python, *, media_env=None):
        if not result_dir:
            raise FileNotFoundError("请先选择视频或设置工作目录")
        cmd = [python, "-m", "pipeline.preview",
               "--serve", "--dir", result_dir, "--port", "0"]
        if video:
            cmd.extend(["--video", video])
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        env.update(self._media_tool_env() if media_env is None else media_env)
        if self.preview_proc and self.preview_proc.poll() is None:
            self.preview_proc.terminate()
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", env=env,
                                creationflags=NO_CONSOLE)
        ready = proc.stdout.readline() if proc.stdout else ""
        match = re.search(r"http://127\.0\.0\.1:\d+/", ready)
        if not match:
            proc.terminate()
            raise RuntimeError(ready.strip() or "无法启动时间轴数据服务")
        self.preview_proc = proc
        from urllib.parse import urlencode
        params = {"server": "1", "dir": result_dir}
        if video:
            params["video"] = video
        url = match.group(0) + "?" + urlencode(params)
        if os.name == "nt":
            os.startfile(url)
        else:
            subprocess.Popen(["xdg-open", url])

    def stop(self):
        if not self.running or self.stop_requested:
            return
        self.stop_requested = True
        self.btn_stop.configure(state="disabled")
        self.lbl_total.config(text="正在停止…", foreground="#b8860b")
        threading.Thread(target=self._stop_process, args=(self.proc,), daemon=True).start()

    def _stop_process(self, p):
        if p and p.poll() is None:
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                                   capture_output=True, creationflags=NO_CONSOLE)
                else:
                    os.killpg(p.pid, signal.SIGTERM)
            except Exception as e:
                self.q.put(("log", f"停止失败: {e}\n"))

    # ------------------------------------------------------------- 日志/进度
    def _poll(self):
        try:
            for _ in range(160):
                kind, payload = self.q.get_nowait()
                if kind in ("line", "log"):
                    self._append(payload)
                    if kind == "line":
                        self._parse_progress(payload)
                elif kind == "done":
                    self._finish(True, payload)
                elif kind == "fail":
                    self._finish(False, payload)
                elif kind == "audio_probe":
                    self._show_track_probe(*payload)
                elif kind == "task_saved":
                    self._task_save_finished(*payload)
                elif kind == "local_profile":
                    self._show_local_profile(*payload)
                elif kind == "runtime_setup_done":
                    self._runtime_setup_done(*payload)
        except queue.Empty:
            pass
        if self.running and self.t0:
            el = time.monotonic() - self.t0
            active = sorted(self.phase_t0.keys() - self.phase_dur.keys())
            if active and not self.stop_requested:
                names = "、".join(PHASE_LABELS[n] for n in active)
                self.lbl_total.config(text=f"{names} · 已用 {fmt_dur(el)}")
        self.poll_after = self.root.after(80, self._poll)

    def _set_phase(self, n, text, value, indeterminate=False):
        pb, lb = self.phase_widgets[n]
        if indeterminate:
            pb.config(mode="indeterminate")
            pb.start(12)
        else:
            pb.stop()
            pb.config(mode="determinate")
            pb["value"] = value or 0
        lb.config(text=text)
        self.phase_state[n] = text

    def _finish(self, ok, msg):
        self.running = False
        self._set_task_inputs_locked(False)
        self.btn_stop.config(state="disabled")
        total = time.monotonic() - self.t0 if self.t0 else 0
        if not ok:
            for n in self.phase_t0.keys() - self.phase_dur.keys():
                self._set_phase(n, "已停止" if self.stop_requested else "中断", 0)
        summary = "、".join(f"{PHASE_LABELS[n]} {fmt_dur(d)}" for n, d in sorted(self.phase_dur.items()))
        self.lbl_total.config(text=("完成" if ok else "中断") + f" · 总耗时 {fmt_dur(total)}",
                              foreground="#0F6E56" if ok else "#c0392b")
        self._append(f"\n[{ '完成' if ok else '中断' }] {msg}；总耗时 {fmt_dur(total)}"
                     + (f"（{summary}）" if summary else "") + "\n", "ok" if ok else "err")
        if ok and self.run_auto_open:
            self.open_result(self.run_result_dir)
        if ok:
            if self.workbench_receipt:
                self._notify_workbench()
            messagebox.showinfo("流水线完成", f"{msg}\n总耗时 {fmt_dur(total)}\n{summary}")

    def _record_recent_task(self, task_id):
        if self.workbench_receipt:
            return  # This launch already has an explicit workbench callback.
        path = Path(SETTINGS).parent / ".workbench_tasks" / f"{task_id}.json"
        try:
            write_json(path, {"result": self.run_result_dir, "video": self.run_video})
        except OSError as exc:
            self.q.put(("log", f"无法记录最近任务：{exc}\n"))

    def _notify_workbench(self):
        receipt = self.workbench_receipt
        temp = receipt.with_suffix(".tmp")
        try:
            temp.write_text(json.dumps({"result": self.run_result_dir, "video": self.run_video}), encoding="utf-8")
            temp.replace(receipt)
        except FileNotFoundError:
            pass  # The workbench window may have closed while analysis was running.
        except OSError as error:
            self._append(f"无法通知工作台：{error}\n", "err")

    def _append(self, text, tag=None):
        follow = self.log.yview()[1] >= 0.999
        self.log.config(state="normal")
        self.log.insert("end", text, tag) if tag else self.log.insert("end", text)
        if follow:
            self.log.see("end")
        self.log.config(state="disabled")

    def _clear_log(self):
        self.log.config(state="normal")
        self.log.delete("1.0", "end")
        self.log.config(state="disabled")

    # ------------------------------------------------------------- 其他动作
    def _result_dir(self):
        wd = self._workdir()
        return os.path.join(wd, "result") if wd else None

    def open_result(self, d=None):
        d = d or self._result_dir()
        if d and os.path.isdir(d):
            os.startfile(d) if os.name == "nt" else subprocess.run(["xdg-open", d])
        else:
            messagebox.showinfo("目录不存在", f"结果目录尚未生成：\n{d or '(未设置)'}")

    def make_preview(self):
        try:
            video = self.v["video"].get().strip()
            self._open_timeline_page(self._result_dir(), os.path.abspath(video) if video else "", self._pipeline_py())
        except Exception as e:
            messagebox.showerror("无法打开浏览页", str(e))

    def open_native_timeline(self):
        try:
            result = self._result_dir()
            if not result:
                raise FileNotFoundError("请先选择视频或设置工作目录")
            exe = os.path.join(ROOT, "windows_timeline", "bin", "Release",
                               "net8.0-windows", "WindowsTimeline.exe")
            if not os.path.isfile(exe):
                raise FileNotFoundError("请在项目目录运行 Launch-Windows-Timeline.cmd 完成首次构建")
            args = [exe, "--root", ROOT, "--dir", result, "--python", self._pipeline_py()]
            if self.workbench_receipt:
                args.extend(["--workbench", "1"])
            video = self.v["video"].get().strip()
            if video:
                args.extend(["--video", os.path.abspath(video)])
                if not self._mixed_audio():
                    args.extend(["--game-track", self.v["game_track"].get(), "--voice-track", self.v["voice_track"].get()])
            subprocess.Popen(args, cwd=ROOT)
        except Exception as e:
            messagebox.showerror("无法打开 Windows 时间轴", str(e))

    def open_draft_editor(self):
        try:
            wd = self._workdir() or str(self._workspace_root())
            video = os.path.abspath(self.v["video"].get().strip()) if self.v["video"].get().strip() else ""
            subprocess.Popen([self._pipeline_py(),
                              "-m", "pipeline.jianying_gui", "--workspace", wd,
                              "--video", video], cwd=ROOT, creationflags=NO_CONSOLE,
                             env=os.environ | self._media_tool_env())
        except Exception as e:
            messagebox.showerror("无法打开草稿编辑器", str(e))

    # ------------------------------------------------------------- 设置持久化
    def _settings_values(self):
        data = {k: v.get() for k, v in self.v.items()}
        data["extra"] = self.extra.get("1.0", "end")
        return data

    def _save_settings(self):
        values = self._settings_values()
        previous = getattr(self, "saved_settings", {})
        try:
            if hasattr(self, "draft_defaults"):
                from pipeline.draft_export import save_defaults
                draft_values = self._draft_export_values()
                changed = {key: value for key, value in draft_values.items() if self.saved_draft_defaults.get(key) != value}
                if changed:
                    save_defaults(changed)
                    self.saved_draft_defaults = draft_values
            try:
                with open(SETTINGS, encoding="utf-8") as f:
                    data = json.load(f)
            except (FileNotFoundError, ValueError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            changes = {key: value for key, value in values.items() if previous.get(key) != value}
            if hasattr(self, "btn_save_task"):
                from pipeline.native_pipeline import GLOBAL_MODEL_OPTIONS, NON_TASK_FIELDS, override_key, task_extra
                # Task parameters live in task_settings.json; task changes do
                # not silently become new-task defaults in the global file.
                changes = {key: value for key, value in changes.items() if key in NON_TASK_FIELDS}
                models = [line for line in values["extra"].splitlines() if override_key(line) in GLOBAL_MODEL_OPTIONS]
                old_extra = data.get("extra") if isinstance(data.get("extra"), str) else ""
                previous_models = [line for line in old_extra.splitlines() if override_key(line) in GLOBAL_MODEL_OPTIONS]
                if models != previous_models:
                    changes["extra"] = "\n".join([*models, *task_extra(old_extra).splitlines()])
            if "model_root" in changes or "model_root" not in data:
                # Publish the relative paths translated from pre-model-root settings.
                for key in MODEL_PATHS:
                    if key not in changes and self._legacy_model_value(data.get(key)) == values[key]:
                        changes[key] = values[key]
            if getattr(self, "settings_only", False):
                for key in ("video", "workdir"):
                    changes.pop(key, None)
            if changes:
                data.update(changes)
                write_json(SETTINGS, data)
            self.saved_settings = values
        except (OSError, ValueError) as error:
            messagebox.showerror("保存设置失败", str(error), parent=self.root)
            return False
        return True

    def _load_settings(self):
        if not os.path.exists(SETTINGS):
            return
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                data = json.load(f)
            for k, val in data.items():
                if k == "extra":
                    self.extra.delete("1.0", "end")
                    self.extra.insert("1.0", val)
                elif k in self.v:
                    if k in MODEL_PATHS and "model_root" not in data:
                        val = self._legacy_model_value(val)
                    self.v[k].set(val)
            if "scene_image_count" not in data:
                self.v["scene_image_count"].set("2" if data.get("scene_include_mid") else "1")
            if str(data.get("player_voice_count")) == "0":
                self.v["player_voice_count"].set(str(DEFAULT_PLAYER_COUNT))
        except Exception:
            pass

        interpreter = self.v["py"].get().strip()
        if not interpreter or (os.path.isabs(interpreter) and not os.path.isfile(interpreter)):
            self.v["py"].set(default_pipeline_python())

    @staticmethod
    def _legacy_model_value(value):
        if isinstance(value, str) and value:
            path = Path(value)
            if path.is_absolute():
                return model_setting(path, Path(ROOT) / "models")
        return value

    def _on_close(self):
        if self.running:
            self.task_status.configure(text="流水线仍在运行，请先停止，等待结束后再关闭。")
            return
        if self.saving_task:
            self.task_status.configure(text="正在保存任务配置，请等待完成后再关闭。")
            return
        if self.preview_proc and self.preview_proc.poll() is None:
            self.preview_proc.terminate()
            time.sleep(0.4)
        if ((not self.workbench_receipt or self.v["video"].get().strip())
                and not self._save_settings()):
            return
        self.root.after_cancel(self.poll_after)
        if self.track_probe_after is not None:
            self.root.after_cancel(self.track_probe_after)
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description="高光流水线视频任务")
    parser.add_argument("--video")
    parser.add_argument("--workdir")
    parser.add_argument("--workbench-receipt", type=Path)
    options = parser.parse_args()
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if os.name == "nt" else "clam")
    except Exception:
        pass
    App(root, video=options.video, workdir=options.workdir, workbench_receipt=options.workbench_receipt)
    root.mainloop()


if __name__ == "__main__":
    main()
