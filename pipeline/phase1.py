# -*- coding: utf-8 -*-
"""阶段 1 · 场景检测（只做画面边界，输出最小化 scenes.json）。

输出 result/scenes.json：
  {
    "video": "...",
    "stats": {"n_scenes":134, "duration_sec":3600.0, "fps":30.0,
              "scene_len_mean":26.9, "scene_len_min":1.0, "scene_len_max":120.3},
    "scenes": [ {"idx":1,"start":0.0,"end":12.4}, ... ]     # 只含编号+起止
  }

场景起点帧及可选中点帧落在 <workdir>/tmp/frames/（纯存档，供阶段2 VLM 分类）。
VLM 语义分类是阶段2，读本结果直接补全，不在此重复产文件。

所有可调项来自 cfg["phase1"]["scene"]，不写死。
"""
import os
import time
import argparse
import math
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from pathlib import Path

from pipeline.common import write_json, read_json
from pipeline.config import make_config
from pipeline.console import section, summary
from pipeline.progress import progress


# ---------------------------------------------------------------------------
# 场景边界检测（PySceneDetect adaptive）
# ---------------------------------------------------------------------------
def refine_long_scenes(scene_list, fps, max_seconds, rescan):
    """Keep hard chunk boundaries and rescan each overlong scene's chunks once."""
    from scenedetect import FrameTimecode
    if max_seconds == 0:
        return scene_list
    if not math.isfinite(max_seconds) or max_seconds < 0:
        raise ValueError('最长场景必须是非负秒数，0表示关闭')
    limit = int(math.floor(max_seconds * fps + 1e-8))
    if limit < 1:
        raise ValueError('最长场景不能短于视频的一帧')
    result, long_count, chunk_count = [], 0, 0
    for start, end in scene_list:
        a, b = start.get_frames(), end.get_frames()
        if b - a <= limit:
            result.append((start, end))
            continue
        long_count += 1
        count = (b - a + limit - 1) // limit
        # Balanced chunks avoid creating an unnecessarily tiny final interval.
        boundaries = [a + (b - a) * i // count for i in range(count + 1)]
        for left, right in zip(boundaries, boundaries[1:]):
            chunk_count += 1
            st, et = FrameTimecode(left, fps), FrameTimecode(right, fps)
            points = {left, right}
            for s, e in rescan(st, et):
                points.update(t.get_frames() for t in (s, e)
                              if left < t.get_frames() < right)
            points = sorted(points)
            result.extend((FrameTimecode(s, fps), FrameTimecode(e, fps))
                          for s, e in zip(points, points[1:]))
    print(f'[p1] 最长区间={max_seconds:g}s：{long_count}个长区间，'
          f'拆为{chunk_count}段并完成CPU复查，最终{len(result)}个场景')
    return result


def replay_scene_samples(samples, start, end, fps, step, scene_cfg, adaptive_args):
    """Recheck cached measurements with fresh detector state; no video decoding."""
    from scenedetect import FrameTimecode
    from scenedetect.detectors import AdaptiveDetector
    from pipeline.black_frames import BlackFrameDetector, merge_black_intervals

    class ReplayAdaptive(AdaptiveDetector):
        def _calculate_frame_score(self, frame_num, frame_img):
            return self.replay_score

    detector = ReplayAdaptive(**adaptive_args)
    black = BlackFrameDetector(fps, step, scene_cfg) if scene_cfg.get('black_enabled', True) else None
    points = {start.get_frames(), end.get_frames()}
    for i, (frame, score, dark) in enumerate(samples):
        # A fresh scan's first image has no predecessor inside this chunk.
        detector.replay_score = 0.0 if i == 0 else score
        points.update(t for t in detector.process_frame(frame, None)
                      if start.get_frames() < t < end.get_frames())
        if black is not None:
            black.process_sample(frame, dark)
    points = sorted(points)
    found = [(FrameTimecode(a, fps), FrameTimecode(b, fps)) for a, b in zip(points, points[1:])]
    if black is not None:
        found = merge_black_intervals(found, black, fps)
    return found, black.intervals if black is not None else []


def read_sample_frame(cap, sample_time, fps):
    """Read nearby targets forwards; avoid repeated keyframe seeks in short scenes."""
    import cv2
    target = int(round(sample_time * fps))
    current = int(round(cap.get(cv2.CAP_PROP_POS_FRAMES)))
    if current > target or target - current > max(1, int(fps)):
        cap.set(cv2.CAP_PROP_POS_MSEC, sample_time * 1000.0)
    else:
        for _ in range(target - current):
            if not cap.grab():
                return False, None
    return cap.read()


def write_image_unicode(cv2, path, image):
    """Encode with OpenCV, then write through Python's Unicode-aware file API."""
    extension = os.path.splitext(path)[1] or '.jpg'
    try:
        ok, encoded = cv2.imencode(extension, image)
        if not ok or encoded is None:
            raise OSError('OpenCV图片编码失败')
        temporary = path + '.tmp'
        with open(temporary, 'wb') as output:
            output.write(encoded.tobytes())
        os.replace(temporary, path)
    except Exception as exc:
        raise OSError(f'无法保存场景缩略图 {path}: {exc}') from exc


def extract_scene_thumbnails(video, tmp_frames, jobs, fps, width, workers=2,
                             cached_rows=None, on_row=None, progress_phase=1):
    """Extract contiguous groups of scene jobs with an independent decoder each."""
    import cv2
    if not 1 <= workers <= 16:
        raise ValueError('截图提取线程数必须在1~16之间')
    if not jobs:
        return []
    count = min(workers, len(jobs))
    groups = [jobs[len(jobs)*i//count:len(jobs)*(i+1)//count] for i in range(count)]
    cached_rows = cached_rows or {}
    lock = Lock()
    completed = 0
    if progress_phase is not None:
        progress(progress_phase, '截图提取', 0, len(jobs))

    def publish(row, done=False):
        nonlocal completed
        with lock:
            if on_row:
                on_row(row)
            if done and progress_phase is not None:
                completed += 1
                progress(progress_phase, '截图提取（逐帧存档）', completed, len(jobs))

    def extract(group):
        cap = cv2.VideoCapture(video)
        result = []
        try:
            if not cap.isOpened():
                raise RuntimeError(f'截图线程无法打开视频: {video}')
            for idx, start, end, targets in group:
                row = dict(idx=idx, frames=[], frame_times=[], frame_roles=[], frame_files={})
                cached = cached_rows.get(idx, {})
                old = {name: (stamp, role) for name, stamp, role in zip(
                    cached.get('frames', []), cached.get('frame_times', []), cached.get('frame_roles', []))}
                for role, target, name in targets:
                    if name in old:
                        try:
                            from pipeline.checkpoints import identity
                            if cached.get('frame_files', {}).get(name) != identity(os.path.join(tmp_frames, name)):
                                raise ValueError('截图已变更')
                            from PIL import Image
                            with Image.open(os.path.join(tmp_frames, name)) as image:
                                image.verify()
                            row['frames'].append(name)
                            row['frame_times'].append(old[name][0])
                            row['frame_roles'].append(role)
                            row['frame_files'][name] = cached['frame_files'][name]
                            continue
                        except (OSError, ValueError):
                            pass
                    frame = None
                    for off in (0.0, 1.0/fps, 2.0/fps):
                        sample_time = target + off
                        if not start <= sample_time < end:
                            continue
                        ret, f = read_sample_frame(cap, sample_time, fps)
                        if ret and f is not None and f.size > 0:
                            frame = f
                            break
                    if frame is None:
                        continue
                    h, w = frame.shape[:2]
                    height = max(1, int(h*width/w))
                    image_path = os.path.join(tmp_frames, name)
                    resized = cv2.resize(frame, (width, height))
                    write_image_unicode(cv2, image_path, resized)
                    row['frames'].append(name)
                    row['frame_times'].append(round(sample_time,3))
                    row['frame_roles'].append(role)
                    from pipeline.checkpoints import identity
                    row['frame_files'][name] = identity(image_path)
                    publish(row)
                result.append({k: v for k, v in row.items() if k != 'frame_files'})
                publish(row, done=True)
        finally:
            cap.release()
        return result

    if count == 1:
        return extract(groups[0])
    result = []
    with ThreadPoolExecutor(max_workers=count, thread_name_prefix='scene-thumbnails') as pool:
        for group_result in pool.map(extract, groups):
            result.extend(group_result)
    return result


def detect_scenes(video, tmp_frames, scene_cfg, *, checkpoint_dir=None, on_update=None):
    import cv2
    from scenedetect import open_video, SceneManager
    from scenedetect.detectors import AdaptiveDetector

    os.makedirs(tmp_frames, exist_ok=True)
    t0 = time.time()
    section('p1', '1/2 场景检测与长区间复查（CPU）')
    print(f"[p1] 打开视频: {video}")
    video_obj = open_video(video)
    fps = video_obj.frame_rate
    total = video_obj.duration.get_seconds()
    print(f"[p1] 时长={total:.1f}s 帧率={fps:.2f}")
    max_seconds = float(scene_cfg.get('max_scene_len_sec', 0))
    min_seconds = float(scene_cfg['min_scene_len_sec'])
    thumbnail_workers = int(scene_cfg.get('thumbnail_workers', 2))
    if not 1 <= thumbnail_workers <= 16:
        raise ValueError('截图提取线程数必须在1~16之间')
    if not math.isfinite(min_seconds) or min_seconds <= 0:
        raise ValueError('阶段一最短场景必须大于0秒')
    if (not math.isfinite(max_seconds) or max_seconds < 0 or
            (max_seconds and max_seconds < min_seconds)):
        raise ValueError('最长场景设为0关闭，开启时不能小于最短场景')

    frame_skip = max(0, int(round(fps * scene_cfg["scene_sample_sec"])) - 1)
    # 检测器接收的是原视频帧号，最短场景不能再除以采样步长。
    min_scene_frames = max(1, int(round(min_seconds * fps)))
    sample_interval = (frame_skip + 1) / fps
    content_threshold = float(scene_cfg.get("min_content_val", 15.0))
    window_width = 2
    adapt = scene_cfg.get("adapt_to_sampling", True)
    if adapt:
        reference = float(scene_cfg.get("reference_sample_sec", 0.2))
        window_sec = float(scene_cfg.get("adaptive_window_sec", 0.4))
        floor = float(scene_cfg.get("min_content_floor", 3.0))
        if reference <= 0 or window_sec <= 0 or content_threshold <= 0 or floor < 0:
            raise ValueError("采样适配的参考间隔、窗口与变化量必须为正，变化量下限不能为负")
        # 高频时相邻帧变化较小。以实际间隔缩放绝对变化量，低频不抬高原门槛。
        content_threshold = max(min(floor, content_threshold),
                                content_threshold * min(1.0, sample_interval / reference))
        window_width = max(1, int(round(window_sec / sample_interval)))
    print(f"[p1] 请求采样={1.0 / scene_cfg['scene_sample_sec']:.2f}帧/秒，"
          f"实际采样≈{fps / (frame_skip + 1):.2f}帧/秒，"
          f"最短场景={scene_cfg['min_scene_len_sec']:.2f}s（CPU）")
    print(f"[p1] 采样适配={'开启' if adapt else '关闭'}，最低变化量={content_threshold:.2f}，"
          f"前后窗口各{window_width}帧（约{window_width*sample_interval:.2f}s），"
          f"自适应比例阈值={scene_cfg['scene_threshold']:.2f}")
    scores = {}
    adaptive_args = dict(adaptive_threshold=scene_cfg["scene_threshold"],
                         min_scene_len=min_scene_frames,
                         min_content_val=content_threshold, window_width=window_width)

    class RecordingAdaptive(AdaptiveDetector):
        def process_frame(self, frame_num, frame_img):
            cuts = super().process_frame(frame_num, frame_img)
            scores[frame_num] = self._frame_score
            return cuts

    def new_detectors():
        manager = SceneManager()
        detector_type = RecordingAdaptive if max_seconds else AdaptiveDetector
        manager.add_detector(detector_type(**adaptive_args))
        black = None
        if scene_cfg.get('black_enabled', True):
            from pipeline.black_frames import BlackFrameDetector
            black = BlackFrameDetector(fps, frame_skip+1, scene_cfg, record_samples=bool(max_seconds))
            manager.add_detector(black)
        return manager, black

    black_spans = []
    black_flags = {}
    if checkpoint_dir:
        from pipeline.checkpoints import scene_scan_key, scene_images_key
        from pipeline.scene_checkpoint import scan_samples
        from scenedetect import FrameTimecode
        scan_key = scene_scan_key(video, scene_cfg)
        scan_dir = Path(checkpoint_dir) / scan_key
        try:
            samples, end = scan_samples(video_obj, scan_dir, adaptive_args, scene_cfg, frame_skip+1)
        finally:
            video_obj.capture.release()
        scores = {frame: score for frame, score, _ in samples}
        black_flags = {frame: dark for frame, _, dark in samples}
        scene_list, black_spans = replay_scene_samples(samples, FrameTimecode(0, fps),
            FrameTimecode(end, fps), fps, frame_skip+1, scene_cfg, adaptive_args)
        black_detector = None
    else:
        sm, black_detector = new_detectors()
        try:
            progress(1, '场景扫描', 0, video_obj.duration.get_frames())
            sm.detect_scenes(video_obj, show_progress=False, frame_skip=frame_skip)
            scene_list = sm.get_scene_list(start_in_scene=True)
        finally:
            video_obj.capture.release()
        if black_detector is not None:
            from pipeline.black_frames import merge_black_intervals
            scene_list = merge_black_intervals(scene_list, black_detector, fps)
            black_spans.extend(black_detector.intervals)
            black_flags = black_detector.samples or {}

    sample_frames = list(scores)
    def rescan(start, end):
        left = bisect_left(sample_frames, start.get_frames())
        right = bisect_left(sample_frames, end.get_frames())
        samples = ((frame, scores[frame], black_flags.get(frame, False))
                   for frame in sample_frames[left:right])
        found, spans = replay_scene_samples(samples, start, end, fps, frame_skip + 1,
                                           scene_cfg, adaptive_args)
        black_spans.extend(spans)
        return found

    progress(1, '长区间复查', 0, len(scene_list))
    scene_list = refine_long_scenes(scene_list, fps, max_seconds, rescan)
    progress(1, '长区间复查', len(scene_list), len(scene_list))
    if max_seconds:
        print('[p1] 长区间复查复用首次扫描的变化量和黑屏标记，无需再次解码视频')
    print(f"[p1] 切出 {len(scene_list)} 个场景（耗时 {time.time()-t0:.1f}s）")

    extraction_started = time.time()
    section('p1', '2/2 截图提取、缩放与保存（CPU）')
    short_count = 0
    rows = []
    jobs = []
    for i, (st, et) in enumerate(scene_list, start=1):
        s, e = float(st.get_seconds()), float(et.get_seconds())
        rows.append({"idx": i, "start": round(s, 3), "end": round(e, 3)})
        if any(st.get_frames() >= a and et.get_frames() <= b for a,b in black_spans):
            rows[-1].update(black_screen=True, category='black', subtype='general', reason='CPU持续黑屏检测')

        # 主帧取场景起点；可选中点作为同一次VLM分类的上下文。
        targets = [('start', s, f'scene_{i:03d}.jpg')]
        count = int(scene_cfg.get('images_per_scene', 2 if scene_cfg.get('include_midpoint') else 1))
        if count not in (1,2,4):
            raise ValueError('每场景图片数必须为1、2或4')
        if count > 1 and e - s < min_seconds - 1e-6:
            count = 1
            short_count += 1
            rows[-1]['short_scene_single_frame'] = True
        if count == 2:
            targets.append(('midpoint', (s+e)/2, f'scene_{i:03d}_mid.jpg'))
        elif count == 4:
            for role, fraction, suffix in [('quarter',.25,'q1'),('midpoint',.5,'mid'),('three_quarter',.75,'q3')]:
                targets.append((role,s+(e-s)*fraction,f'scene_{i:03d}_{suffix}.jpg'))
        jobs.append((i, s, e, targets))
        rows[-1]['planned_frames'] = len(targets)
    print(f'[p1] 截图提取：{len(jobs)}个场景，CPU线程上限{thumbnail_workers}，每线程独立解码')
    cached_rows = {}
    if checkpoint_dir:
        from pipeline.checkpoints import load_checkpoint
        image_key = scene_images_key(video, scene_cfg)
        image_dir = Path(checkpoint_dir) / ('images-' + image_key)
        for row in rows:
            cached = load_checkpoint(image_dir / f"{row['idx']}.json", {})
            if cached:
                cached_rows[row['idx']] = cached
    by_idx = {row['idx']: row for row in rows}

    def publish(images):
        if checkpoint_dir:
            write_json(image_dir / f"{images['idx']}.json", images)
        by_idx[images['idx']].update(images)
        if on_update:
            on_update(rows, fps, total)

    if on_update:
        on_update(rows, fps, total)  # Scene boundaries survive even if the first image fails.
    extracted = extract_scene_thumbnails(video, tmp_frames, jobs, fps, scene_cfg['thumb_width'], thumbnail_workers,
                                         cached_rows=cached_rows, on_row=publish)
    for row, images in zip(rows, extracted):
        row.update(images)
    n_thumbs = sum(len(row['frames']) for row in rows)
    configured_count = int(scene_cfg.get('images_per_scene', 2 if scene_cfg.get('include_midpoint') else 1))
    baseline = len(rows) * configured_count
    planned = sum(len(job[3]) for job in jobs)
    summary('p1', '阶段一取帧汇总', [
        ('场景区间', f'{len(rows)} 个'), ('每场景配置', f'{configured_count} 张'),
        ('按配置原计划图片', f'{baseline} 张（尚未应用短区间单帧）'),
        ('短区间改取1帧', f'{short_count} 个（短于 {min_seconds:g} 秒）'),
        ('短区间减少图片', f'{baseline-planned} 张'),
        ('优化后计划取图', f'{planned} 张'), ('实际保存图片', f'{n_thumbs} 张'),
        ('未成功保存', f'{planned-n_thumbs} 张'),
        ('截图线程上限', thumbnail_workers),
        ('截图提取耗时', f'{time.time()-extraction_started:.2f}s'),
        ('阶段一累计耗时', f'{time.time()-t0:.2f}s（不含后续死亡补充）'),
        ('图片目录', tmp_frames)])
    return rows, fps, total


def build_stats(rows, total, fps):
    lens = [r["end"] - r["start"] for r in rows] or [0.0]
    return {
        "n_scenes": len(rows),
        "duration_sec": round(float(total), 2),
        "fps": round(float(fps), 3),
        "scene_len_mean": round(sum(lens) / len(lens), 2),
        "scene_len_min": round(min(lens), 2),
        "scene_len_max": round(max(lens), 2),
    }


# ---------------------------------------------------------------------------
def run_phase1(cfg):
    from pipeline.preflight import prepare_phase
    from pipeline.checkpoints import ResultPublisher, phase1_key
    action, _ = prepare_phase(cfg, 1)
    if action == "skip":
        progress(1, '阶段一（复用）', 1, 1, state='complete')
        data = read_json(cfg["paths"]["scenes"])
        summary('p1', '阶段一完成（复用已有结果）', [
            ('当前场景文件区间', f"{len(data.get('scenes', []))} 个"),
            ('本次场景检测 / 取帧', '未执行，使用已有结果'),
            ('输出文件', cfg['paths']['scenes'])])
        return data
    key = phase1_key(cfg)
    with ResultPublisher(cfg['paths']['scenes']) as publisher:
        latest = None
        published_at = 0.0
        def publish(rows, fps, total, force=False):
            nonlocal latest, published_at
            latest = rows, fps, total
            now = time.monotonic()
            if not force and now - published_at < 1:
                return
            published_at = now
            publisher.submit(dict(video=cfg['video'], stats=build_stats(rows, total, fps), scenes=rows,
                                  phase1_checkpoint=dict(key=key, complete=False)))
        try:
            rows, fps, total = detect_scenes(cfg["video"], cfg["tmp"]["frames"], cfg["phase1"]["scene"],
                checkpoint_dir=os.path.join(cfg['tmp_dir'], 'checkpoints', 'phase1'), on_update=publish)
        finally:
            if latest is not None:
                publish(*latest, force=True)
    result = {"video": cfg["video"], "stats": build_stats(rows, total, fps),
              "scenes": rows, "detection_config": dict(cfg["phase1"]["scene"])}
    result['phase1_checkpoint'] = dict(key=key, complete=all(
        len(row.get('frames', [])) == row['planned_frames'] for row in rows))
    result['phase1_inputs'] = rows
    write_json(cfg["paths"]["scenes"], result)
    if not result['phase1_checkpoint']['complete']:
        progress(1, '阶段一（缺失图片，reuse将重试）', 1, 1, state='partial')
        raise RuntimeError('阶段一仍有截图未成功保存；已有场景及图片已存档，下次使用 reuse 继续。')
    progress(1, '阶段一', 1, 1, state='complete')
    print(f"[p1] 已写 {cfg['paths']['scenes']}"
          f"（{len(rows)} 场景 / 时长 {total:.0f}s）")
    return result


def main_with_config(cfg):
    """供 run.py 调用。"""
    run_phase1(cfg)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--config", default=None)
    ap.add_argument("--limit", type=int, default=0, help="只保留前 N 个场景(冒烟)")
    args = ap.parse_args()

    cfg = make_config(args.video, override=args.config)
    run_phase1(cfg)
    if args.limit:
        d = __import__("json").load(open(cfg["paths"]["scenes"], encoding="utf-8"))
        d["scenes"] = d["scenes"][:args.limit]
        write_json(cfg["paths"]["scenes"], d)
        print(f"[p1] --limit：仅保留前 {args.limit} 个场景")


if __name__ == "__main__":
    main()
