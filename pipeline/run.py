# -*- coding: utf-8 -*-
"""通用三阶段编排入口。

阶段：
  1 = 场景检测   -> result/scenes.json     （边界 + 统计）
  2 = VLM 分类   -> 补全 scenes.json        （每场景 category/subtype）
  3 = 音频分析   -> result/speech.json（玩家/NPC 语音）+ result/game_sound.json（场景音）

中间数据落 <workdir>/tmp/，各阶段真源落 <workdir>/result/。
（高光切片 / 多轨时间轴展示暂不处理。）

用法：
  python -m pipeline.run --video "D:/x/2026-10-20 20-54-46.mkv"
  python -m pipeline.run --video ... --phase 2            # 只跑阶段2
  python -m pipeline.run --video ... --from 3             # 从阶段3跑到尾
  python -m pipeline.run --video ... --set phase3.audio.mixed=false
  python -m pipeline.run --video ... --config mycfg.json
"""
import argparse
from copy import deepcopy
from datetime import datetime
import json
import os
import subprocess
import sys
import time
import traceback
import uuid
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline.config import make_config
from pipeline.console import section, summary
from pipeline.common import error_guidance

TITLES = {1: '场景检测与截图（CPU）', 2: '图片去重与VLM分类', 3: '音频处理与语音转写'}


def _schedule_logger(cfg):
    directory = Path(cfg["tmp_dir"]) / "logs"
    path = directory / f"schedule-{datetime.now():%Y%m%d-%H%M%S-%f}-{os.getpid()}.jsonl"
    lock = Lock()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        path.touch()
        print(f"[run] 调度日志: {path}", flush=True)
    except OSError as exc:
        print(f"[run] 无法创建调度日志 {path}: {exc}", flush=True)
        return lambda event, **fields: None

    def record(event, **fields):
        with lock:
            entry = {"time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                     "event": event, **fields}
            try:
                with path.open("a", encoding="utf-8") as log:
                    log.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError as exc:
                print(f"[run] 无法写入调度日志 {path}: {exc}", flush=True)

    return record


def run_phase(n, cfg):
    if n == 1:
        from pipeline import phase1
        phase1.main_with_config(cfg)
    elif n == 2:
        from pipeline import phase2
        phase2.main_with_config(cfg)
        from pipeline.gpu import release_torch_cache
        release_torch_cache("阶段2结束")
    elif n == 3:
        from pipeline import phase3
        phase3.main_with_config(cfg)


def _execute_phase(n, cfg, prepared=None):
    from pipeline.resource_locks import resource_lock
    task_id = cfg.get('task_id', '')
    resource = None
    if n == 1:
        resource = 'cpu-scene-detection'
    elif n == 2 and cfg['phase2']['vlm']['device'] != 'cpu':
        resource = 'gpu'
    elif n == 3 and _phase3_uses_gpu(cfg, prepared[0] if prepared is not None else None):
        resource = 'gpu'
    lock = resource_lock(resource, task_id=task_id) if resource else nullcontext()
    with lock:
        return _execute_phase_locked(n, cfg, prepared)


def _execute_phase_locked(n, cfg, prepared=None):
    print(f"\n########## 阶段 {n} | {TITLES[n]} ##########", flush=True)
    started = time.perf_counter()
    try:
        if n == 3 and prepared is not None:
            from pipeline import phase3
            phase3.main_with_config(cfg, prepared=prepared)
        else:
            run_phase(n, cfg)
        if n == 1 and cfg["death_detect"].get("enabled") and cfg["phase2"]["vlm"].get("video_type", "game") == "game":
            from pipeline.death_detect import run_death_detect
            section('p1', '死亡检测补充（CPU；疑似场景交阶段二分类）')
            run_death_detect(cfg)
    except Exception as exc:
        print(f"[run] 阶段 {n}（{TITLES[n]}）失败，用时{time.perf_counter() - started:.2f}s。"
              f"{error_guidance(exc)} 原始错误：{type(exc).__name__}: {exc}", flush=True)
        print(f"[run] 工作目录：{cfg.get('tmp_dir', '')}；已保存产物不会因本次失败自动清除。"
              "修复原因后可保持原配置使用reuse复用有效断点。", flush=True)
        raise
    elapsed = time.perf_counter() - started
    print(f"[run] 阶段 {n} 结束 | 用时 {elapsed:.2f}s", flush=True)
    return elapsed


def _isolated_phase(n, cfg, prepared=None, record=None):
    """An exiting worker releases its CUDA context before the next GPU stage."""
    started = time.perf_counter()
    cmd = [sys.executable, "-u", os.path.abspath(__file__), "--stage-worker", str(n)]
    if record:
        record("worker_launch", phase=n)
    with subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    ) as worker:
        if record:
            record("phase_started", phase=n, pid=worker.pid, process="worker")
        _, stderr = worker.communicate(json.dumps({"cfg": cfg, "prepared": prepared}))
    elapsed = time.perf_counter() - started
    if record:
        record("worker_exited", phase=n, pid=worker.pid, returncode=worker.returncode,
               elapsed_sec=round(elapsed, 3), **({"stderr": stderr} if worker.returncode else {}))
    if stderr:
        print(stderr, end="", file=sys.stderr, flush=True)
    if worker.returncode:
        print(f'[run] 阶段{n}子进程异常退出，退出码{worker.returncode}；'
              + ('详细原因见上方子进程错误及调度日志。' if stderr.strip() else
                 '子进程未输出错误详情，请检查系统事件日志、可用内存和显卡驱动。'), flush=True)
        raise subprocess.CalledProcessError(worker.returncode, cmd, stderr=stderr)
    return elapsed


def _phase3_uses_gpu(cfg, action=None):
    from pipeline.player_voice import player_voice_count
    from pipeline.preflight import get_reuse, phase_status

    p3 = cfg["phase3"]
    asr_device = p3["asr"].get("device", cfg.get("device", "cuda"))
    if action is None and get_reuse(cfg, 3) == "reuse":
        status = phase_status(cfg, 3)
        if status["done"]:
            action = "skip"
        elif status["voice_only"]:
            action = "voice_only"
    if action == "skip":
        return False

    ast_device = p3["ast"].get("device", asr_device)
    vlog = cfg["phase2"]["vlm"].get("video_type") == "vlog"
    uses_demucs = vlog or p3["audio"]["mixed"] or p3["voice"].get("separate", True)
    gpu_demucs = uses_demucs and p3["demucs"]["device"] != "cpu"
    if action == "voice_only":
        return bool(player_voice_count(cfg) and (asr_device != "cpu" or gpu_demucs))
    return (p3["asr"].get("fa_device", "cpu") != "cpu" if p3["asr"].get("backend", "whisper") == "paraformer" else asr_device != "cpu") or ast_device != "cpu" or gpu_demucs


def run_selected(start, end, cfg, record=None):
    if record is None:
        record = lambda event, **fields: None

    def execute(n):
        record("phase_started", phase=n, pid=os.getpid(), process="main")
        try:
            uses_gpu = ((n == 2 and cfg['phase2']['vlm']['device'] != 'cpu') or
                        (n == 3 and _phase3_uses_gpu(cfg)))
            # GPU work runs in a disposable process so its CUDA context exits
            # before another task can use the device.
            elapsed = _isolated_phase(n, cfg, record=record) if uses_gpu else _execute_phase(n, cfg)
        except Exception:
            record("phase_failed", phase=n, error=traceback.format_exc())
            raise
        record("phase_finished", phase=n, elapsed_sec=round(elapsed, 3))
        return elapsed

    if not cfg.get("pipeline", {}).get("parallel", True):
        record("schedule", mode="sequential", reason="parallel_disabled")
        print("[run] 并行已关闭，按阶段顺序运行", flush=True)
        durations = {}
        for n in range(start, end + 1):
            if n == 2 and end == 3 and cfg["phase2"]["vlm"]["device"] != "cpu" and _phase3_uses_gpu(cfg):
                durations[n] = _isolated_phase(n, cfg, record=record)
                record("gpu_handoff", finished_phase=2, next_phase=3)
            else:
                durations[n] = execute(n)
        return durations

    if end != 3 or start == 3:
        record("schedule", mode="sequential")
        return {n: execute(n) for n in range(start, end + 1)}

    gpu2 = cfg["phase2"]["vlm"]["device"] != "cpu"
    gpu3 = _phase3_uses_gpu(cfg)
    shared_gpu = gpu2 and gpu3
    record("gpu_policy", phase2_gpu=gpu2, phase3_gpu=gpu3, serialize=shared_gpu)
    if start == 2 and shared_gpu:
        record("schedule", mode="gpu_serial", order=[2, 3])
        print("[run] 阶段 2、3 均配置 GPU，依次运行", flush=True)
        elapsed = _isolated_phase(2, cfg, record=record)
        record("gpu_handoff", finished_phase=2, next_phase=3)
        return {2: elapsed, 3: execute(3)}

    record("schedule", mode="prepare_then_overlap" if start == 1 else "parallel")
    prepared = None
    prep_elapsed = 0.0
    if start == 1:
        from pipeline.phase3 import prepare_phase3_inputs
        print("[run] 阶段 3 准备音轨", flush=True)
        record("audio_prepare_started", phase=3)
        try:
            prepared = prepare_phase3_inputs(cfg)
        except Exception:
            print("[run] 阶段 3 失败", flush=True)
            record("audio_prepare_failed", phase=3, error=traceback.format_exc())
            raise
        prep_elapsed = prepared[2]
        shared_gpu = gpu2 and _phase3_uses_gpu(cfg, prepared[0])
        record("audio_prepare_finished", phase=3, action=prepared[0],
               elapsed_sec=round(prep_elapsed, 3), phase2_waits_for_phase3=shared_gpu)

    durations = {}
    with ThreadPoolExecutor(max_workers=1) as executor:
        audio = executor.submit(_isolated_phase, 3, deepcopy(cfg), prepared, record=record)
        if start == 1:
            print("[run] 阶段 1 与阶段 3 并行运行", flush=True)
            durations[1] = execute(1)
        if shared_gpu:
            print("[run] 等待阶段 3 退出并释放 GPU，再启动阶段 2", flush=True)
            wait_started = time.perf_counter()
            record("gpu_wait_started", waiting_phase=2, running_phase=3, worker_done=audio.done())
            audio.result()
            record("gpu_handoff", finished_phase=3, next_phase=2,
                   wait_sec=round(time.perf_counter() - wait_started, 3))
        else:
            print("[run] 阶段 2 可与阶段 3 并行运行", flush=True)
            record("phase2_allowed", phase3_worker_done=audio.done())
        durations[2] = execute(2)
        durations[3] = prep_elapsed + audio.result()
    return durations


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--task-id", default=None, help="任务标识；不指定时自动生成")
    ap.add_argument("--workdir", default=None,
                    help="工作目录(存 tmp/ 与 result/)；缺省 <root>/<视频主名>")
    ap.add_argument("--config", default=None, help="覆盖参数的 JSON 文件（深合并）")
    ap.add_argument("--set", action="append", default=[],
                    help="局部覆盖，如 --set phase3.audio.mixed=false")
    ap.add_argument("--phase", type=int, default=None, help="只跑这一阶段(1/2/3)")
    ap.add_argument("--from", type=int, default=None, dest="from_phase",
                    help="从这一阶段跑到 3")
    ap.add_argument("--to", type=int, choices=[1, 2, 3], default=None, dest="to_phase",
                    help="执行到这一阶段（可与 --from 配合）")
    ap.add_argument("--reuse", choices=["reuse", "redo"], default="reuse",
                    help="执行前产物策略: reuse=复用已有跳过 / redo=清理后重跑")
    ap.add_argument("--death-detect", action="store_true",
                    help="阶段1后/阶段2前启用死亡检测(黑屏前红印)，增补死亡场景")
    ap.add_argument("--check", action="store_true",
                    help="只做各阶段产物检查并退出，不执行")
    args = ap.parse_args()

    patch = {}
    for s in args.set:
        if "=" not in s:
            continue
        k, v = s.split("=", 1)
        try:
            v = json.loads(v)
        except Exception:
            pass
        patch[k] = v

    cfg = make_config(args.video, workdir=args.workdir,
                      override=args.config, patch=patch)
    cfg["task_id"] = args.task_id or uuid.uuid4().hex
    cfg.setdefault("pipeline", {})["reuse"] = args.reuse
    if args.death_detect:
        cfg["death_detect"]["enabled"] = True

    if args.check:
        from pipeline.preflight import phase_status
        print("[run] 产物检查（不执行）：")
        for n in (1, 2, 3):
            st = phase_status(cfg, n)
            res = "、".join(os.path.basename(p) for p in st["result"]) or "无"
            pol = cfg["pipeline"]["reuse_phase"].get(str(n)) or cfg["pipeline"]["reuse"]
            print(f"  {st['label']}: done={st['done']}  result[{res}]  "
                  f"tmp[{len(st['tmp'])}项]  策略={pol}")
        return

    audio = cfg['phase3']['audio']
    summary('run', '任务配置', [('任务 ID', cfg['task_id']), ('视频', cfg['video']), ('工作目录', cfg['workdir']),
        ('临时目录', cfg['tmp_dir']), ('结果目录', cfg['result_dir']),
        ('音轨模式', f"mixed={audio['mixed']} / game={audio['game_track']} / voice={audio['voice_track']}")])

    start = args.from_phase or args.phase or 1
    end = args.phase or 3
    if args.from_phase:
        start, end = args.from_phase, 3
    if args.to_phase is not None:
        end = args.to_phase
    if not 1 <= start <= end <= 3:
        ap.error("执行阶段范围必须满足 1 <= from <= to <= 3")

    total_started = time.perf_counter()
    from pipeline.preflight import get_reuse
    phases = list(range(start, end + 1))
    p3 = cfg["phase3"]
    asr_device = p3["asr"].get("device", cfg.get("device", "cuda"))
    record = _schedule_logger(cfg)
    record("run_started", task_id=cfg["task_id"], pid=os.getpid(), video=cfg["video"], phases=phases,
           reuse={n: get_reuse(cfg, n) for n in phases},
           vlm_device=cfg["phase2"]["vlm"]["device"], asr_device=asr_device,
           ast_device=p3["ast"].get("device", asr_device), demucs_device=p3["demucs"]["device"],
           audio_tracks=audio, separate_voice=p3["voice"].get("separate", True),
           death_detection=cfg["death_detect"].get("enabled", False))
    try:
        from pipeline.resource_locks import resource_lock
        workdir_key = os.path.normcase(os.path.realpath(cfg['workdir']))
        with resource_lock('workdir:' + workdir_key, wait=False, task_id=cfg['task_id']):
            durations = run_selected(start, end, cfg, record)
    except (Exception, KeyboardInterrupt):
        record("run_failed", elapsed_sec=round(time.perf_counter() - total_started, 3),
               error=traceback.format_exc())
        raise
    record("run_finished", elapsed_sec=round(time.perf_counter() - total_started, 3),
           phase_seconds={n: round(elapsed, 3) for n, elapsed in durations.items()})
    stage_times = [(f'阶段{n} {TITLES[n]}', f'{elapsed:.2f}s')
                   for n, elapsed in sorted(durations.items())]

    summary('run', '本次执行汇总', stage_times + [
        ('总耗时', f'{time.perf_counter()-total_started:.2f}s'), ('结果目录', cfg['result_dir'])])
    print("\n[run] 全部完成。结果在", cfg["result_dir"])
    print("[run] 需要多轨时间轴 HTML 预览时，用独立预览工具（不属于流水线步骤）：")
    print(f'      python -m pipeline.preview --dir "{cfg["result_dir"]}" '
          f'--video "{cfg["video"]}" --serve')


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--stage-worker":
        payload = json.load(sys.stdin)
        _execute_phase(int(sys.argv[2]), payload["cfg"], payload["prepared"])
    else:
        main()
