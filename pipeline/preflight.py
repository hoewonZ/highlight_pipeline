# -*- coding: utf-8 -*-
"""执行前产物检查 + 复用/重跑策略。

每个阶段执行前检查是否已有上次产物：
  reuse(复用) —— 产物已存在则跳过该阶段，直接用已有结果
  redo (重跑) —— 清理该阶段结果；阶段3保留可校验复用的音频预处理缓存

策略来源：cfg["pipeline"]["reuse"]（全局），可被
cfg["pipeline"]["reuse_phase"][<阶段号>] 按阶段覆盖。

只清理"该阶段产出"的 result 文件与相关 tmp（阶段3保留 raw/sep/aec 缓存）；阶段2 在 scenes.json 上补列，
重跑即覆盖、无需删除（依赖阶段1 的 scenes.json）。
"""
import os
import shutil

from pipeline.common import read_json
from pipeline.config import AUDIO_ANALYSIS_VERSION


def get_reuse(cfg, phase):
    p = cfg.get("pipeline", {})
    return p.get("reuse_phase", {}).get(str(phase)) or p.get("reuse", "reuse")


def _frames_dir(cfg):
    return os.path.join(cfg["tmp_dir"], "frames")


def _has_frames(cfg):
    d = _frames_dir(cfg)
    return os.path.isdir(d) and any(f.endswith(".jpg") for f in os.listdir(d))


def phase_status(cfg, phase):
    """返回该阶段已有产物情况 {label, done, result:[...], tmp:[...]}。"""
    paths = cfg["paths"]
    if phase == 1:
        scenes = paths["scenes"]
        from pipeline.checkpoints import phase1_key, load_checkpoint, identity
        data = load_checkpoint(scenes, {})
        marker = data.get('phase1_checkpoint', {})
        done = bool(marker.get('complete') and marker.get('key') == phase1_key(cfg)
                    and data.get('scenes'))
        if done:
            done = all(sc.get('frames') and all(
                os.path.isfile(os.path.join(_frames_dir(cfg), name)) and
                os.path.getsize(os.path.join(_frames_dir(cfg), name)) > 0 and
                (not sc.get('frame_files') or sc['frame_files'].get(name) == identity(os.path.join(_frames_dir(cfg), name)))
                for name in sc['frames']) for sc in data.get('phase1_inputs', data['scenes']))
        return {"label": "阶段1 场景检测", "done": done,
                "result": [scenes] if os.path.exists(scenes) else [],
                "tmp": ([os.path.join(cfg['tmp_dir'], 'checkpoints', 'phase1')]
                        if os.path.isdir(os.path.join(cfg['tmp_dir'], 'checkpoints', 'phase1')) else [])
                       + ([_frames_dir(cfg)] if _has_frames(cfg) else [])}
    if phase == 2:
        scenes = paths["scenes"]
        classified = False
        if os.path.exists(scenes):
            try:
                d = read_json(scenes)
                from pipeline.checkpoints import phase2_key, phase2_images, fingerprint
                marker = d.get('phase2_checkpoint', {})
                classified = (marker.get('complete') and marker.get('key') == phase2_key(cfg)
                              and marker.get('scenes') == fingerprint(d.get('scenes', []))
                              and marker.get('images') == phase2_images(cfg, d.get('phase2_inputs', d.get('scenes', [])))
                              and bool(d.get("scenes")) and all("category" in sc for sc in d["scenes"])
                              and not any(c.get("status") in ("pending", "error", "staged")
                                          for c in d.get("death_candidates", [])))
            except Exception:
                classified = False
        return {"label": "阶段2 VLM分类", "done": classified,
                "result": [scenes] if os.path.exists(scenes) else [],
                "tmp": ([os.path.join(cfg['tmp_dir'], 'checkpoints', 'phase2')]
                        if os.path.isdir(os.path.join(cfg['tmp_dir'], 'checkpoints', 'phase2')) else [])}
    if phase == 3:
        sp, gs = paths["speech"], paths["game_sound"]
        done = os.path.exists(sp) and os.path.exists(gs)
        voice_only = False
        if done:
            try:
                speech = read_json(sp)
                from pipeline.echo_cancel import preprocessing_signature
                from pipeline.player_voice import player_voice_count
                from pipeline.checkpoints import phase3_key
                previous = speech.get("speaker_clustering", {})
                voice = speech.get("player_voice", {})
                voice_count = player_voice_count(cfg)
                same_transcript = (not previous.get("enabled", False)
                                   and not read_json(gs).get('incomplete', False)
                                   and speech.get("analysis_version") == AUDIO_ANALYSIS_VERSION
                                   and speech.get('analysis_signature') == phase3_key(cfg)
                                   and speech.get("asr_batch_size") == cfg["phase3"]["asr"].get("batch_size", 4)
                                   and speech.get("reference_aec", {}).get("signature") == preprocessing_signature(cfg))
                same_groups = ((cfg["phase3"]["asr"].get("backend", "whisper") != "paraformer" or not voice_count or voice.get("method") == "independent_vad")
                               and voice.get("count", 0) == voice_count
                               and (not voice_count or voice.get("model") == cfg["phase3"]["player_voice_model"]))
                from pipeline.dialogue_storage import is_voice_group, is_ungrouped_player
                same_levels = all('rms_dbfs' in row and 'peak_dbfs' in row
                                  for row in speech.get('speech', [])
                                  if is_voice_group(row.get('speaker')) or is_ungrouped_player(row.get('speaker')))
                done = same_transcript and same_groups and same_levels
                voice_only = (same_transcript and not (same_groups and same_levels) and bool(speech.get("video")) and
                              os.path.normcase(os.path.abspath(speech["video"])) ==
                              os.path.normcase(os.path.abspath(cfg["video"])))
            except (OSError, ValueError, TypeError, AttributeError):
                done = False
        res = [p for p in (sp, gs) if os.path.exists(p)]
        tmp = [os.path.join(cfg["tmp_dir"], x) for x in ("raw", "sep", "asr_tmp", "aec")
               if os.path.isdir(os.path.join(cfg["tmp_dir"], x))]
        return {"label": "阶段3 音频分析", "done": done, "voice_only": voice_only, "result": res, "tmp": tmp}
    return {"label": f"阶段{phase}", "done": False, "result": [], "tmp": []}


def clean_phase(cfg, phase):
    """重跑前清理结果和一次性临时文件，保留音频预处理缓存。返回被删路径。"""
    removed = []
    paths = cfg["paths"]
    if phase in (1, 2):
        from pathlib import Path
        base = Path(cfg['tmp_dir']).resolve()
        checkpoint = base / 'checkpoints' / f'phase{phase}'
        if checkpoint.exists() and checkpoint.resolve().is_relative_to(base):
            shutil.rmtree(checkpoint)
            removed.append(str(checkpoint))
    if phase == 1:
        for p in (paths["scenes"],):
            if os.path.exists(p):
                os.remove(p)
                removed.append(p)
        d = _frames_dir(cfg)
        if os.path.isdir(d):
            shutil.rmtree(d)
            removed.append(d)
    elif phase == 3:
        # Keep provenance for adopting audio from older runs without manifests.
        try:
            cfg["_legacy_audio_video"] = read_json(paths["speech"]).get("video")
        except (OSError, ValueError, AttributeError):
            cfg["_legacy_audio_video"] = None
        for p in (paths["speech"], paths["game_sound"]):
            if os.path.exists(p):
                os.remove(p)
                removed.append(p)
        for sub in ("asr_tmp",):
            d = os.path.join(cfg["tmp_dir"], sub)
            if os.path.isdir(d):
                shutil.rmtree(d)
                removed.append(d)
    # phase2 无需删（scenes.json 上补列，重跑覆盖）
    return removed


def prepare_phase(cfg, phase, verbose=True):
    """执行前处理：按策略返回 (action, status)，action ∈ {"skip", "run"}。
    redo 会先清理旧产物。"""
    st = phase_status(cfg, phase)
    mode = get_reuse(cfg, phase)
    if verbose:
        exist = "、".join(os.path.basename(p) for p in st["result"]) or "无"
        print(f"[preflight] {st['label']}: 已有result[{exist}] "
              f"tmp[{len(st['tmp'])}项] done={st['done']} 策略={mode}")
    if mode == "redo":
        removed = clean_phase(cfg, phase)
        if removed and verbose:
            print(f"[preflight] 重跑：已清理 {len(removed)} 项旧产物/tmp")
        return "run", st
    if st["done"]:
        if verbose:
            print(f"[preflight] 复用已有产物，跳过{st['label']}")
        return "skip", st
    return "run", st
