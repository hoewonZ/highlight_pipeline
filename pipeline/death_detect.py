# -*- coding: utf-8 -*-
"""死亡检测（可选，阶段1后 / 阶段2前）。

黑屏或大面积暗屏只触发候选检查，不直接判定死亡。在暗屏前后的短窗口独立采样，
用中心红橙块或灰度字形模板识别连续死亡区间，可选将未确定项交给阶段二，每候选区域单帧GPU复核。
回看可跨越短场景，重叠窗口合并采样。只依赖帧颜色；死亡场景由本模块直接定性，
阶段2 跳过不再跑 VLM。这是针对当前游戏死亡印的启发式检测，并非通用击杀识别。

参数见 cfg["death_detect"]；产物写回 result/scenes.json（增补 death 场景，
并备份 scenes.json.pre_death）。中间抽帧落 <workdir>/tmp/death_sniff/。
"""
import os
import glob
import time
import shutil
import subprocess
import cv2
import numpy as np
from pathlib import Path

from pipeline.common import read_json, write_json
from pipeline.checkpoints import fingerprint, identity, load_checkpoint
from pipeline.progress import progress


def _max_red_blob(img, dd):
    h, w = img.shape[:2]
    ch, cw = int(h * dd["center_frac"]), int(w * dd["center_frac"])
    y0, x0 = (h - ch) // 2, (w - cw) // 2
    crop = img[y0:y0 + ch, x0:x0 + cw]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    H = hsv[..., 0].astype(np.int16)
    S = hsv[..., 1] / 255.0
    V = hsv[..., 2] / 255.0
    hh = dd["red_hue_high"] / 2.0
    hl = dd["red_hue_low"] / 2.0
    mask = ((((H <= hh) | (H >= hl))) & (S >= dd["red_sat_min"])
            & (V >= dd["red_val_min"])).astype(np.uint8)
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if n <= 1:
        return 0.0
    return float(stats[1:, cv2.CC_STAT_AREA].max()) / (ch * cw)


def _is_black(img, bm, bs):
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return g.mean() < bm and g.std() < bs


def _is_dark_candidate(img, dd):
    if _is_black(img, dd["black_mean"], dd["black_std"]):
        return True
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return (g.mean() <= dd.get("dark_mean_max", 20.0)
            and np.mean(g < dd.get("dark_pixel_max", 24)) >= dd.get("dark_ratio_min", 0.90))


def _find_black_scenes(cfg, scenes):
    """兼容原名称：返回纯黑或大面积暗屏的候选场景索引。"""
    dd = cfg["death_detect"]
    frames = cfg["tmp"]["frames"]
    blacks = []
    for i, sc in enumerate(scenes):
        if sc.get("category") == "black":
            blacks.append(i)
            continue
        imgp = os.path.join(frames, f"scene_{sc['idx']:03d}.jpg")
        if os.path.exists(imgp):
            img = cv2.imread(imgp)
            if img is not None and _is_dark_candidate(img, dd):
                blacks.append(i)
    return blacks


def _death_scan_windows(cfg, scenes, candidates):
    """按真实时间回看，不被上一场景长度限制；合并重叠窗口，避免重复采样。"""
    dd = cfg["death_detect"]
    raw = []
    for i in candidates:
        sc = scenes[i]
        s = max(0.0, sc["start"] - dd.get("lookback_sec", 8.0))
        e = min(sc["end"], sc["start"] + dd.get("lookahead_sec", 2.0))
        if e > s:
            raw.append({"start": s, "end": e, "candidates": [i]})
    windows = []
    for window in sorted(raw, key=lambda w: w["start"]):
        if windows and window["start"] <= windows[-1]["end"]:
            windows[-1]["end"] = max(windows[-1]["end"], window["end"])
            windows[-1]["candidates"].extend(window["candidates"])
        else:
            windows.append(window)
    return [w for w in windows if w["end"] - w["start"] >= dd["min_prev_dur"]]


def _sample_blob_series(cfg, s, e, tag):
    dd = cfg["death_detect"]
    scratch = os.path.join(cfg["tmp_dir"], "death_sniff")
    os.makedirs(scratch, exist_ok=True)
    # 注意：不在此处逐帧删除（会触发沙箱批量删除保护中断进程）；
    # 嗅探帧留在 tmp/death_sniff，由事后清理步骤(clean_tmp)清除。tag 带 run_id 保证不混淆。
    subprocess.run(["ffmpeg", "-y", "-ss", str(s), "-to", str(e), "-i", cfg["video"],
                    "-vf", f"fps={dd['fps']},scale=160:-1", "-q:v", "5",
                    os.path.join(scratch, f"{tag}_%05d.jpg")], capture_output=True)
    files = sorted(glob.glob(os.path.join(scratch, f"{tag}_*.jpg")))
    blobs = np.array([_max_red_blob(cv2.imread(f), dd) for f in files]) if files else np.array([])
    return blobs


def _med(a, k):
    if len(a) < k:
        return a
    pad = k // 2
    ap = np.pad(a, pad, mode="edge")
    return np.array([np.median(ap[i:i + k]) for i in range(len(a))])


def detect_death_runs(cfg, s, e, tag):
    """在 [s,e] 采样，返回持续颜色/字形命中区间 [(d0,d1),...]。"""
    dd = cfg["death_detect"]
    fps = dd["fps"]
    blobs = _sample_blob_series(cfg, s, e, tag)
    if len(blobs) < 3:
        return []
    blobs = _med(blobs, dd["median_k"])
    base = np.median(blobs[:max(3, len(blobs) // 4)])
    thr = max(base * dd["baseline_factor"], dd["abs_min"])
    hi = blobs > thr
    if dd.get("glyph_enabled", False):
        from pipeline.death_glyph import glyph_score
        scratch = os.path.join(cfg["tmp_dir"], "death_sniff")
        files = sorted(glob.glob(os.path.join(scratch, f"{tag}_*.jpg")))
        scores = np.array([glyph_score(cv2.imread(f)) for f in files[:len(blobs)]])
        if len(scores) == len(blobs):
            hi |= _med(scores, dd["median_k"]) >= dd.get("glyph_threshold", 0.60)
    runs = []
    i = 0
    while i < len(hi):
        if hi[i]:
            j = i
            while j < len(hi) and hi[j]:
                j += 1
            if (j - i) / fps >= dd["min_death_dur"]:
                # j 是首个不命中的样本；结束点不能再多加一帧。
                runs.append((round(float(s + i / fps), 2),
                             round(float(min(e, s + j / fps)), 2)))
            i = j
        else:
            i += 1
    return runs


def _grab_thumb(video, t, out_path, width=320):
    cap = cv2.VideoCapture(video)
    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
    ok, f = cap.read()
    cap.release()
    if not ok or f is None:
        return False
    h, w = f.shape[:2]
    nh = max(1, int(h * width / w))
    from pipeline.phase1 import write_image_unicode
    write_image_unicode(cv2, out_path, cv2.resize(f, (width, nh)))
    return True


def run_death_detect(cfg):
    dd = cfg["death_detect"]
    if not dd.get("enabled"):
        return
    data = read_json(cfg["paths"]["scenes"])
    from pipeline.preflight import get_reuse
    reuse = get_reuse(cfg, 1) == 'reuse'
    key = fingerprint(['death-v1', identity(cfg['video']), dd, data.get('phase1_checkpoint', {}).get('key'),
                       [(s['start'], s['end']) for s in data.get('phase1_inputs', data['scenes'])]])
    if reuse and data.get('death_checkpoint', {}).get('key') == key:
        progress(1, '死亡检测（复用）', 1, 1)
        return
    if data.get('death_checkpoint') and data.get('phase1_inputs'):
        data['scenes'] = data['phase1_inputs']
        for field in ('phase2_inputs', 'phase2_checkpoint', 'death_candidates', 'scene_postprocess_inputs',
                      'scene_postprocess_version', 'scene_postprocess_fingerprint'):
            data.pop(field, None)
    scenes = data["scenes"]
    if any(sc.get("death") for sc in scenes):
        from pipeline.scene_intervals import resolve_death_overlaps
        if resolve_death_overlaps(data):
            write_json(cfg['paths']['scenes'], data)
            print('[death] 已修正已有死亡区间边界及重叠')
        print("[death] scenes.json 已含死亡场景，跳过（如需重检测先重跑阶段1）。")
        return

    blacks = _find_black_scenes(cfg, scenes)
    windows = _death_scan_windows(cfg, scenes, blacks)
    print(f"[death] 黑屏/暗屏候选 {len(blacks)} 个: {[scenes[i]['idx'] for i in blacks]}，"
          f"合并为 {len(windows)} 个检查窗口（候选不代表死亡）")

    max_idx = max((sc["idx"] for sc in scenes), default=0)
    run_id = str(time.time_ns())
    new_scenes = []
    pending = []
    progress(1, '死亡检测', 0, len(windows))
    for k, window in enumerate(windows):
        s, e = window["start"], window["end"]
        triggers = sorted((scenes[i] for i in window["candidates"]), key=lambda sc: sc["start"])
        ids = [sc["idx"] for sc in triggers]
        print(f"[death] 暗屏候选{ids} 检查 {e - s:.2f}s "
              f"[{s:.2f}~{e:.2f}]，{dd['fps']}fps（约 {(e - s) * dd['fps']:.0f} 帧）")
        window_key = fingerprint([key, s, e])
        checkpoint_path = Path(cfg['tmp_dir']) / 'checkpoints' / 'phase1' / 'death' / (window_key + '.json')
        saved = load_checkpoint(checkpoint_path, {}) if reuse else {}
        if (saved and (saved.get('runs') or not dd.get('gpu_review') or saved.get('files'))
                and all(Path(p).is_file() for p in saved.get('files', []))):
            runs, tag = saved['runs'], saved['tag']
        else:
            tag = f'd{k}_{run_id}'
            runs = detect_death_runs(cfg, s, e, tag)
            files = sorted(glob.glob(os.path.join(cfg['tmp_dir'], 'death_sniff', f'{tag}_*.jpg')))
            write_json(checkpoint_path, dict(runs=runs, tag=tag, files=files))
        progress(1, '死亡检测（窗口已存档）', k+1, len(windows))
        if not runs and dd.get('gpu_review'):
            from pipeline.death_glyph import glyph_score
            files = sorted(glob.glob(os.path.join(cfg['tmp_dir'], 'death_sniff', f'{tag}_*.jpg')))
            if not files:
                raise RuntimeError('死亡候选区域抽帧失败')
            best = max(files, key=lambda f: (glyph_score(cv2.imread(f)), _max_red_blob(cv2.imread(f), dd)))
            t_best = min(e, s + files.index(best) / dd['fps'])
            max_idx += 1
            path = os.path.join(cfg['tmp']['frames'], f'scene_{max_idx:03d}.jpg')
            if not _grab_thumb(cfg['video'], t_best, path, width=640):
                shutil.copyfile(best, path)
            new_scenes.append({'idx': max_idx, 'start': t_best,
                               'end': min(e, t_best + 1.0/dd['fps']),
                               'frame_time': t_best, 'death_candidate': True,
                               'candidate_window': [s,e], 'source_scenes': ids})
            pending.append({'start': s, 'end': e, 'frame_time': t_best,
                            'frame_path': os.path.abspath(path), 'status': 'staged',
                            'scene_idx': max_idx, 'sample_duration': 1.0/dd['fps'], 'source_scenes': ids})
            print(f"[death] 暗屏候选{ids} 增补场景#{max_idx}，交给阶段2统一分类")
        if not runs:
            print(f"[death] 暗屏候选{ids} 未检出死亡印，不标记死亡")
            continue
        for d0, d1 in runs:
            src = next((sc for sc in scenes if sc["start"] <= d0 < sc["end"]), None)
            trigger = next((sc for sc in triggers if sc["start"] >= d0), triggers[-1])
            max_idx += 1
            new_scenes.append({"idx": max_idx, "start": d0, "end": min(d1, e),
                               "category": "death", "subtype": "general",
                               "reason": "死亡检测增补(CPU连续颜色/字形确认)",
                               "death_review": {"status": "cpu_confirmed", "needs_review": False},
                               "death": True, "src_scene": src["idx"] if src else trigger["idx"],
                               "before_black": trigger["idx"]})
            print(f"[death] 暗屏候选{ids} => 死亡场景#{max_idx} [{d0}~{min(d1, e)}]")

    if not new_scenes and not pending:
        data['death_checkpoint'] = dict(key=key)
        write_json(cfg['paths']['scenes'], data)
        print("[death] 未增补死亡场景")
        return

    for sc in new_scenes:
        if sc.get('death_candidate'):
            continue
        mid = (sc["start"] + sc["end"]) / 2
        _grab_thumb(cfg["video"], mid,
                    os.path.join(cfg["tmp"]["frames"], f"scene_{sc['idx']:03d}.jpg"))

    allsc = [dict(x) for x in scenes] + new_scenes
    allsc.sort(key=lambda x: (x["start"], x["end"]))
    data["death_candidates"] = pending
    data["scenes"] = allsc
    data['death_checkpoint'] = dict(key=key)
    from pipeline.scene_intervals import resolve_death_overlaps
    resolve_death_overlaps(data)
    allsc = data['scenes']
    data.setdefault("stats", {})["n_scenes"] = len(allsc)
    data.setdefault("stats", {})["death_scenes"] = sum(bool(sc.get("death")) for sc in allsc)
    shutil.copyfile(cfg["paths"]["scenes"], cfg["paths"]["scenes"] + ".pre_death")
    write_json(cfg["paths"]["scenes"], data)
    print(f"[death] 已增补 {len(new_scenes)} 个死亡场景，scenes 总数 {len(allsc)}"
          f"（备份 .pre_death）")
    return new_scenes
