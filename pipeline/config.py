# -*- coding: utf-8 -*-
"""中央配置：所有可调选项集中于此，便于程序化 / 智能体化覆盖。

三阶段（各阶段只保留必要输出）：
  阶段1 场景检测   -> result/scenes.json    基本统计 + 场景(idx/start/end)
  阶段2 VLM 分类   -> 直接补全 scenes.json   每场景补 category/subtype
  阶段3 音频分析   -> result/speech.json     全量语音(玩家/NPC 合并, 内容+时间)
                     result/game_sound.json 游戏轨场景音区间(FFT+AST)

目录约定：
    workdir/tmp/      处理中间数据（原始 wav、Demucs 分离、ASR 临时、缩略图）
    workdir/result/   各阶段最终结果（唯一真源）

默认模型目录为 {ROOT}/models，可用 HIGHLIGHT_MODEL_ROOT 指向独立位置。

用法：
    from pipeline.config import make_config
    cfg = make_config(video=".../x.mkv")
    cfg = make_config(video=".../x.mkv", override="cfg.json")
    cfg = make_config(video=".../x.mkv", patch={"phase3.audio.mixed": False})
CLI: --config / --set phase3.audio.mixed=false
"""
import json
import os
from typing import Optional

from pipeline.player_voice import DEFAULT_PLAYER_COUNT
from pipeline.runtime_settings import directory

AUDIO_ANALYSIS_VERSION = 6


# ----------------------------------------------------------------------------
# 默认参数（全部可覆盖，无写死视频/路径）
# ----------------------------------------------------------------------------
DEFAULTS = {
    # 执行前产物检查策略：reuse=复用已有产物(跳过该阶段) / redo=清理旧产物后重跑
    # 可被 reuse_phase 按阶段覆盖，如 {"3": "redo"}
    "pipeline": {
        "reuse": "reuse",
        "reuse_phase": {},
        "parallel": True,
    },

    # 死亡检测(可选, 阶段1后/阶段2前)：CPU 检查中心区持续红橙块(身死印)。
    # 黑屏/大面积暗屏只触发回看；颜色/字形连续命中，可选GPU单帧复核。
    "death_detect": {
        "enabled": False,
        "fps": 2,                     # 短窗口独立采样帧率
        "lookback_sec": 8.0,          # 候选暗屏前回看，可跨越多个短场景
        "lookahead_sec": 2.0,         # 同时检查暗屏场景开头，覆盖红印淡出
        "red_hue_low": 340, "red_hue_high": 25,   # 红橙色相范围(度, 环形)
        "red_sat_min": 0.25, "red_val_min": 0.25,
        "glyph_enabled": True, "glyph_threshold": 0.60,
        "gpu_review": False,  # 未确定候选交给阶段2，每区域一帧
        "center_frac": 0.5,           # 中心区域占比
        "baseline_factor": 2.5,       # 超过基线倍数
        "abs_min": 0.03,              # 单连通红块占中心区面积下限
        "median_k": 3,                # 中值滤波窗(帧)，2fps时覆盖约1秒的首尾跨度
        "min_death_dur": 1.0,         # 死亡区间最短持续(秒)
        "min_prev_dur": 3,            # 合并后的检查窗口短于此不检测
        "black_mean": 8.0, "black_std": 4.0,     # 黑屏判定(同 VLM 预判)
        "dark_pixel_max": 24,        # 灰度低于此值的像素计入暗部（0~255）
        "dark_ratio_min": 0.90,      # 至少90%暗部，也可有少量明亮文字/UI
        "dark_mean_max": 20.0,       # 限制整体亮度，暗屏仅作为死亡检查候选
    },

    # ---------------- 阶段 1：场景边界检测 ----------------
    "phase1": {
        "scene": {
            "scene_threshold": 3.0,      # AdaptiveDetector 自适应阈值（越大越难切）
            "min_scene_len_sec": 0.5,    # 仅阶段一：检测最短场景，短于此值仅取起点1图
            "max_scene_len_sec": 0.0,    # 0关闭；过长区间限长拆分后逐段CPU复查
            "scene_sample_sec": 0.2,     # 边界检测抽样间隔（秒），默认5帧/秒
            "adapt_to_sampling": True,  # 根据实际采样间隔调整最低变化量与参考窗口
            "reference_sample_sec": 0.2,
            "min_content_val": 15.0,    # 参考频率下的最低画面变化量
            "min_content_floor": 3.0,   # 防止高频采样时门槛趋近零
            "adaptive_window_sec": 0.4, # 前、后各覆盖约0.4秒
            "include_midpoint": False,  # 默认取场景起点，可附加中点同次分类
            "thumb_width": 320,          # 阶段2输入图宽度，兼顾批处理速度与显存
            "thumbnail_workers": 2,      # 仅截图提取并行；场景检测顺序不变
            "black_enabled": True,     # 同次采样检测持续黑屏的进入和退出
            "black_mean_max": 8.0,
            "black_pixel_max": 24,
            "black_ratio_min": 0.98,
            "black_min_sec": 0.6,      # 实际下限同时遵守最短场景秒数
            "black_exit_sec": 0.4,     # 连续恢复亮度后确认退出，抑制闪烁
        },
    },

    # ---------------- 阶段 2：VLM 画面分类（补全 scenes.json） ----------------
    "phase2": {
        "vlm": {
            # 模型：本地路径（归位到 models/）或 HuggingFace 名。
            "model": "{MODELS}/Qwen2.5-VL-7B-Instruct",
            "device": "cuda",
            "max_new_tokens": 120,
            "batch_size": 1,  # 同批场景数，每场景可带多张图
            "quant_4bit": True,
            # 黑屏程序预判（免推理）
            "black_mean": 8.0,
            "black_std": 4.0,
            "image_dedup_enabled": True,
            "image_dedup_threshold": 0.98, # CPU场景内相似图去重；越高越保守
            "image_dedup_workers": 4,     # CPU按场景并行，全部完成后组批
            # 主类别（可整体覆盖）
            "categories": ["game_ui", "non_game_ui", "gameplay", "cutscene",
                           "dialogue", "loading", "death", "black", "unknown"],
            "subtypes": {
                "game_ui":     ["settings", "equipment", "inventory", "map",
                                "skillbar", "menu", "store", "general"],
                "non_game_ui": ["steam", "ps", "system", "streaming", "general"],
                "gameplay":    ["general"], "cutscene": ["general"],
                "dialogue":    ["general"], "loading": ["general"],
                "death":       ["general"], "black": ["general"],
                "unknown":     ["general"],
            },
            "category_desc": (
                "- game_ui：游戏内界面（设置/装备栏/物品栏/地图/技能栏/主菜单/商店等）\n"
                "- non_game_ui：非游戏界面（Steam覆盖层/主机系统界面/系统桌面/直播录屏覆盖层）\n"
                "- gameplay：实际游玩画面（战斗/探索/操作，玩家可操控）\n"
                "- cutscene：过场动画或剧情CG（有运镜、角色演出，玩家不可操作）\n"
                "- dialogue：对话/剧情文字画面（以文字框、字幕、旁白为主，镜头基本不动）\n"
                "- loading：加载画面（进度条/读条/加载提示）\n"
                "- death：醒目的红色提示区域/印记、红色死亡相关文字，或大型死亡/失败字样（可为半透明灰黑字）\n"
                "- black：黑屏或接近全黑\n"
                "- unknown：画面主体无法辨认或无法归入以上类别；仅死亡证据不足时仍按画面主体分类"
            ),
            # 分类提示词统一由 phase2.build_prompt 根据类别说明生成。
            # 人工校正表（场景号 -> (category, subtype)），可为空
            "override": {},
            # 中英文别名容错解析表（文本 -> 规范类别）
            "alias_cat": {
                "game_ui": "game_ui", "游戏ui": "game_ui", "游戏界面": "game_ui",
                "界面": "game_ui", "菜单": "game_ui", "设置": "game_ui", "背包": "game_ui",
                "物品栏": "game_ui", "地图": "game_ui", "技能栏": "game_ui",
                "装备": "game_ui", "商店": "game_ui",
                "non_game_ui": "non_game_ui", "非游戏界面": "non_game_ui",
                "steam": "non_game_ui", "平台": "non_game_ui", "系统界面": "non_game_ui",
                "gameplay": "gameplay", "游戏内": "gameplay", "游玩": "gameplay",
                "游戏画面": "gameplay", "战斗": "gameplay", "探索": "gameplay", "操作": "gameplay",
                "cutscene": "cutscene", "过场": "cutscene", "过场动画": "cutscene",
                "cg": "cutscene", "剧情cg": "cutscene", "演出": "cutscene",
                "dialogue": "dialogue", "对话": "dialogue", "剧情对话": "dialogue",
                "文字": "dialogue", "字幕": "dialogue", "旁白": "dialogue", "剧情": "dialogue",
                "loading": "loading", "加载": "loading", "加载画面": "loading",
                "读条": "loading", "进度条": "loading",
                "death": "death", "死亡": "death", "死亡画面": "death",
                "失败": "death", "结算": "death",
                "black": "black", "黑屏": "black", "全黑": "black", "纯黑": "black", "黑画面": "black",
                "unknown": "unknown", "其他": "unknown", "无法确定": "unknown", "未知": "unknown",
            },
        },
    },

    # ---------------- 阶段 3：音频分析 ----------------
    "phase3": {
        "sr": 16000,
        "player_voice_enabled": None,  # None uses the default for the selected video type.
        "player_voice_count": DEFAULT_PLAYER_COUNT,
        "player_voice_model": "{MODELS}/wavlm-base-plus-sv",
        # 音轨参数：是否混合音轨
        #   mixed=True  -> 单条混音轨，需 Demucs 人声分离（vocals=玩家语音 / 其余=游戏音）
        #   mixed=False -> 已分轨，直接指定哪条是游戏音轨、哪条是人声音轨
        "audio": {
            # 默认按「游戏轨 + 人声轨已分开录制」处理（本机录像：轨0=游戏、轨1=人声）。
            # mixed=True 仅适用于"所有声音都在同一条轨"的录像：它会对 source_track
            # 做 Demucs 分离，其余音轨完全不分析，且人声会被从游戏轨剥离。
            "mixed": False,
            "source_track": 0,      # mixed=True：对哪条原始轨分离（0-based）
            "game_track": 0,        # mixed=False：游戏音轨序号或轨名，如 1 / "track2"
            "voice_track": 1,       # mixed=False：人声音轨序号或轨名
        },
        # 人声前置处理：VAD+ASR 之前是否先跑 Demucs 分离出干净干声
        # （即便已分轨，人声轨也常混入背景音/游戏音，先分离更干净、碎段更少）
        "voice": {
            "separate": True,       # True=先 Demucs 提干声再转写；False=直接用原始人声轨
        },
        # 以原始游戏轨为参考，CPU 消除麦克风中的电视游戏回声；仅分轨有效。
        "aec": {
            "enabled": True,
            "library": "{MODELS}/speexdsp/libspeexdsp-1.dll",
            "block_seconds": 30, "probe_seconds": 8, "max_delay_ms": 1000,
            "min_correlation": 0.08, "delay_ms": None,
            "filter_ms": 200, "lead_ms": 20, "warmup_seconds": 2,
            "strength": 0.9,
        },
        # 人声转写（whisper / faster-whisper）
        "asr": {
            "backend": "whisper",  # whisper / paraformer（CPU INT8 ONNX + fa-zh）
            "paraformer_model": "{MODELS}/sherpa-onnx-paraformer-zh-small-2024-03-09",
            "paraformer_threads": 4,  # Paraformer 固定 CPU INT8 ONNX 格式
            "fa_model": "{MODELS}/funasr-fa-zh",
            "fa_device": "cpu",  # cpu / cuda；独立于其他模型设备
            "fa_batch_size": 4,  # fa-zh 真正批处理；1=逐块，1~32
            "fa_threads": 4,
            "model": "{MODELS}/faster-whisper-medium",  # 本地路径；或 HF 名(如 large-v3)
            "device": "cuda", "language": "zh", "beam_size": 5, "pad": 0.3,
            # 转写切块上限(秒)：VAD 长段先按此切块再送 Whisper(原生 30s 窗口)，
            # 避免上百秒的"连续有声"段整段转写导致幻听循环/极慢。
            "max_chunk": 30.0,
            "pack_gap": 5.0,          # 邻近候选可连同最多5秒间隙打包，总块长不超过30秒
            "batch_size": 4,          # 玩家与 NPC 均启用原生批量；1=逐块；OOM 自动减半
            # 邻近重复合并：间隔<=dedup_window 且文本相同/包含/高重合的句子合并，
            # 治 Whisper 循环幻听与区间边界重复转写；更远的重复视为真实重复保留。
            "dedup_window": 2.5,
            "dedup_sim": 0.8,
        },
        # 人声分离（mixed=True 时）
        "demucs": {"model": "htdemucs", "two_stems": "vocals", "device": "cuda"},
        # 人声 VAD（取说话区间 -> ASR）
        "vad": {"sil_db": -38.0, "hop": 0.01, "win": 0.025,
                "merge_gap": 0.60, "min_dur": 0.15},
        # 游戏轨场景音分析（FFT 频段区间）
        "game_sound": {
            "hop": 1.0, "win": 3.0, "f_low": 250.0, "f_mid": 2000.0,
            "sil_energy": 0.002, "smooth": 5, "min_dur": 2.5,
            "mi_thresh": 0.40, "hi_thresh": 0.20,
        },
        # AST 音频事件分类（对场景音区间细判 combat/speech/music）
        "ast": {
            "batch_size": 4,
            "analysis_window_sec": 3.0, # 长段仅作任务；内部短块独立保存标签/置信度
            "segmentation_version": "task_chunks_v1", # 旧整体标签缓存不能作为新分析复用
            "model_dir": "{MODELS}/ast",
            "chunk_sec": 10.24,
            "thresholds": {"combat": 0.15, "speech": 0.30, "music": 0.30, "fft_veto": 0.40},
            # 保留 AST 原始细标签（AudioSet 527 类）到 game_sound.json 每个区：
            # type 仍是 5 粗桶(combat/speech/music/ambience/silence)用于分组，
            # ast_raw/ast_conf/ast_top3 保留细粒度标签与置信度，信息不被折叠丢失。
            "keep_raw": True,
            "top_k": 3,
            "speech_labels": [
                "Speech", "Male speech, man speaking", "Female speech, woman speaking",
                "Child speech, kid speaking", "Conversation", "Narration, monologue",
                "Babbling", "Whispering", "Chatter", "Hubbub, speech noise, speech babble",
            ],
            "combat_labels": [
                "Explosion", "Gunshot, gunfire", "Machine gun", "Artillery fire",
                "Cap gun", "Fireworks", "Boom", "Bang", "Slap, smack",
                "Whack, thwack", "Smash, crash", "Clang", "Shatter", "Breaking",
                "Burst, pop", "Whoosh, swoosh, swish",
            ],
            "music_keys": [
                "music", "singing", "instrument", "drum", "guitar", "piano", "organ",
                "percussion", "orchestra", "banjo", "sitar", "ukulele", "keyboard",
                "harpsichord", "trumpet", "brass instrument", "bowed string", "violin",
                "cello", "woodwind", "flute", "saxophone", "clarinet", "harp",
                "harmonica", "accordion", "singing bowl", "rattle (instrument)",
            ],
        },
    },
}


# ----------------------------------------------------------------------------
def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _set_path(d: dict, dotted: str, val):
    keys = dotted.split(".")
    cur = d
    for k in keys[:-1]:
        cur = cur.setdefault(k, {})
    cur[keys[-1]] = val


def make_config(video: str, workdir: Optional[str] = None,
                override: Optional[str] = None,
                patch: Optional[dict] = None,
                root: Optional[str] = None) -> dict:
    """构造完整配置。

    video:    视频文件路径（mkv/mp4）
    workdir:  工作目录；缺省为 HIGHLIGHT_WORKSPACE_ROOT 或程序根目录下的视频主名
    override: JSON 文件路径，整体覆盖默认（深合并）
    patch:    {dotted_key: value} 局部覆盖，如 {"phase3.audio.mixed": False}
    root:     pipeline 根目录（解析 {ROOT} 占位符用）；缺省自动推导
    """
    cfg = json.loads(json.dumps(DEFAULTS))  # 深拷贝

    if override and os.path.exists(override):
        with open(override, encoding="utf-8") as f:
            cfg = _deep_merge(cfg, json.load(f))

    video = os.path.abspath(video)
    if root is None:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    root = os.fspath(root)
    models = directory(os.environ.get("HIGHLIGHT_MODEL_ROOT"), os.path.join(root, "models"))
    vname = os.path.splitext(os.path.basename(video))[0]
    if workdir is None:
        workdir = str(directory(os.environ.get("HIGHLIGHT_WORKSPACE_ROOT"), root) / vname)

    def _resolve(o):
        if isinstance(o, str):
            return o.replace("{ROOT}", root).replace("{MODELS}", str(models))
        if isinstance(o, dict):
            return {k: _resolve(v) for k, v in o.items()}
        if isinstance(o, list):
            return [_resolve(x) for x in o]
        return o
    cfg = _resolve(cfg)

    cfg["video"] = video
    cfg["vname"] = vname
    cfg["workdir"] = workdir
    cfg["root"] = root
    cfg["device"] = "cuda"   # 模型默认 GPU；场景检测、抽轨、VAD、FFT 等仍使用 CPU
    cfg["tmp_dir"] = os.path.join(workdir, "tmp")
    cfg["result_dir"] = os.path.join(workdir, "result")
    # 阶段结果路径（唯一真源）
    r = cfg["result_dir"]
    cfg["paths"] = {
        "scenes":      os.path.join(r, "scenes.json"),
        "speech":      os.path.join(r, "speech.json"),
        "game_sound":  os.path.join(r, "game_sound.json"),
    }
    # 中间数据（tmp）
    t = cfg["tmp_dir"]
    cfg["tmp"] = {
        "raw":     os.path.join(t, "raw"),       # 各轨 16k 单声道 wav
        "sep":     os.path.join(t, "sep"),       # Demucs 分离结果
        "asr_tmp": os.path.join(t, "asr_tmp"),   # 转写临时 wav
        "aec":     os.path.join(t, "aec"),       # 参考游戏轨回声消除 WAV + 诊断
        "frames":  os.path.join(t, "frames"),    # 场景中点帧缩略图（阶段2 VLM 用）
    }

    if patch:
        for k, v in patch.items():
            _set_path(cfg, k, _resolve(v))
    return cfg


def load_config_file(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


if __name__ == "__main__":
    import sys
    v = sys.argv[1] if len(sys.argv) > 1 else "demo.mkv"
    c = make_config(v)
    print(json.dumps(c, ensure_ascii=False, indent=2)[:1600])
