"""JSON line protocol for the native task and MKV dialogs."""

from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid

from pipeline.common import write_json
from pipeline.task_backend import (NO_CONSOLE, PHASE_LABELS, ROOT, SETTINGS, ProgressParser,
                                   fmt_dur, legacy_model_value, task_defaults, task_jobs,
                                   task_overrides)
from pipeline.mkv_merge import merge_files
from pipeline.player_voice import MAX_PLAYERS
from pipeline.runtime_settings import (MODEL_PATHS, PHASE3_TASK_SETTINGS, TASK_SETTINGS, cache_environment,
                                       directory)


PHASE3_FIELDS = (
    "video_type", "device", "mixed", "source_track", "game_track", "voice_track",
    "voice_sep", "aec_enabled", "asr_lang", "asr_batch",
    "asr_beam", "fa_device", "fa_batch", "player_voice_game", "player_voice_vlog",
    "player_voice_count",
)
GLOBAL_MODEL_FIELDS = {*MODEL_PATHS, "demucs_model", "asr_backend"}
GLOBAL_MODEL_OPTIONS = {option for option, _ in MODEL_PATHS.values()} | {
    "phase3.demucs.model", "phase3.asr.backend"}
NON_TASK_FIELDS = {"video", "workdir", "workspace_root", "model_root", "model_cache", "py",
                   "ffmpeg_dir", "auto_open", "auto_preview", "scene_include_mid", *GLOBAL_MODEL_FIELDS}


def emit(kind, **payload):
    print(json.dumps({"kind": kind, **payload}, ensure_ascii=False), flush=True)


def read_command():
    line = bytearray()
    while (character := os.read(sys.stdin.fileno(), 1)) not in (b"", b"\n"):
        line += character
    return line.decode("utf-8").strip()


def preferences(settings=None):
    values = task_defaults()
    try:
        saved = json.loads(Path(SETTINGS if settings is None else settings).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return values
    if not isinstance(saved, dict):
        raise ValueError("全局设置格式无效。")
    for key, default in values.items():
        if key in saved:
            value = saved[key]
            if key in MODEL_PATHS and "model_root" not in saved:
                value = legacy_model_value(value)
            if isinstance(default, bool):
                values[key] = value.lower() in ("1", "true", "yes", "on") if isinstance(value, str) else bool(value)
            else:
                values[key] = "" if value is None else str(value)
    if "scene_image_count" not in saved:
        values["scene_image_count"] = "2" if saved.get("scene_include_mid") else "1"
    if values["player_voice_count"] == "0":
        values["player_voice_count"] = task_defaults()["player_voice_count"]
    return values


def task_directory(values, video, result_dir):
    if result_dir:
        return Path(result_dir).resolve().parent
    return directory(values["workspace_root"], ROOT) / video.stem


def is_phase3_override(line):
    return override_key(line).startswith("phase3.")


def override_key(line):
    return line.strip().removeprefix("--set").partition("=")[0].strip()


def task_extra(extra):
    return "\n".join(line for line in extra.splitlines() if override_key(line) not in GLOBAL_MODEL_OPTIONS)


def merge_task_extra(global_extra, extra):
    model_lines = [line for line in global_extra.splitlines() if override_key(line) in GLOBAL_MODEL_OPTIONS]
    return "\n".join([*model_lines, *task_extra(extra).splitlines()])


def read_task_settings(path, video):
    try:
        saved = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    if not isinstance(saved, dict) or saved.get("schema_version") != 1 or not isinstance(saved.get("values"), dict):
        raise ValueError(f"任务配置格式无效：{path}")
    if not isinstance(saved.get("video"), str) or Path(saved["video"]).resolve() != video:
        raise ValueError(f"任务配置属于另一份视频：{path}")
    return saved["values"]


def task_preferences(request, *, defaults=None):
    values = preferences() if defaults is None else dict(defaults)
    video_path = request.get("video")
    if not video_path:
        return values, False
    video = Path(video_path).expanduser().resolve()
    workdir = task_directory(values, video, request.get("result"))
    saved = read_task_settings(workdir / TASK_SETTINGS, video)
    if saved is not None:
        for key in values.keys() - NON_TASK_FIELDS - {"extra"}:
            if key in saved and type(saved[key]) is type(values[key]):
                values[key] = saved[key]
        if isinstance(saved.get("extra"), str):
            values["extra"] = merge_task_extra(values["extra"], saved["extra"])
        return values, True

    saved = read_task_settings(workdir / PHASE3_TASK_SETTINGS, video)
    if saved is None:
        return values, False
    for key in PHASE3_FIELDS:
        if key in saved and type(saved[key]) is type(values[key]):
            values[key] = saved[key]
    if isinstance(saved.get("extra"), str):
        unrelated = [line for line in task_extra(values["extra"]).splitlines() if not is_phase3_override(line)]
        phase3 = [line for line in saved["extra"].splitlines() if is_phase3_override(line)]
        values["extra"] = merge_task_extra(values["extra"], "\n".join(unrelated + phase3))
    return values, True


def save_task_settings(values, workdir, video):
    path = workdir / TASK_SETTINGS
    read_task_settings(path, video)
    saved = {key: value for key, value in values.items() if key not in NON_TASK_FIELDS}
    saved["extra"] = task_extra(saved["extra"])
    with redirect_stdout(sys.stderr):
        write_json(path, {"schema_version": 1, "video": str(video), "values": saved})
    return path


def audio_tracks(video):
    if not Path(video).is_file():
        raise ValueError("请先选择有效的视频文件。")
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise RuntimeError("未在 PATH 中找到 ffprobe。")
    result = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a", "-show_entries",
                             "stream=codec_name:stream_tags=language,title", "-of", "json", video],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=60, creationflags=NO_CONSOLE)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "ffprobe 无法读取视频。")
    tracks = []
    for index, stream in enumerate(json.loads(result.stdout).get("streams", [])):
        tags = {key.lower(): value for key, value in (stream.get("tags") or {}).items()}
        detail = tags.get("title") or tags.get("language") or stream.get("codec_name", "")
        tracks.append(f"第 {index + 1} 轨" + (f" · {detail}" if detail else ""))
    return tracks


class StopSignal:
    def __init__(self, tree):
        self.tree = tree
        self.stopped = threading.Event()
        self.process = None
        self.lock = threading.Lock()
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self):
        if read_command() == "stop":
            with self.lock:
                self.stopped.set()
                self._terminate()

    def _terminate(self):
        process = self.process
        if process is None or process.poll() is not None:
            return
        try:
            if self.tree and os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                               capture_output=True, creationflags=NO_CONSOLE)
                if process.poll() is None:
                    process.terminate()
            elif self.tree:
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
        except OSError as error:
            emit("log", text=f"停止失败：{error}\n")

    def attach(self, process):
        with self.lock:
            self.process = process
            if self.stopped.is_set():
                self._terminate()


class Progress(ProgressParser):
    def __init__(self, phases):
        self.phase_t0 = {}
        self.phase_dur = {}
        self.started = time.monotonic()
        for phase in PHASE_LABELS:
            self._set_phase(phase, "等待" if phase in phases else "未选", 0)

    def _set_phase(self, n, text, value, indeterminate=False):
        emit("phase", phase=n, text=text, value=value or 0, indeterminate=indeterminate)

    def _append(self, text, tag=None):
        emit("log", text=text, style=tag or "")

    def finish(self, message, *, success, stopped=False):
        if not success:
            for n in self.phase_t0.keys() - self.phase_dur.keys():
                self._set_phase(n, "已停止" if stopped else "中断", 0)
        duration = fmt_dur(time.monotonic() - self.started)
        summary = "、".join(f"{PHASE_LABELS[n]} {fmt_dur(d)}" for n, d in sorted(self.phase_dur.items()))
        status = "完成" if success else "中断"
        self._append(f"\n[{status}] {message}；总耗时 {duration}" + (f"（{summary}）" if summary else "") + "\n",
                     "ok" if success else "err")
        emit("status", text=f"{status} · 总耗时 {duration}")


def task_inputs(request):
    changes = request["values"]
    values, _ = task_preferences({"video": changes["video"], "result": request.get("result")})
    for key, value in changes.items():
        if key == "extra":
            values[key] = merge_task_extra(values[key], value)
        elif key in values and (key == "video" or key not in NON_TASK_FIELDS):
            values[key] = value
    video = Path(values["video"]).expanduser().resolve()
    if not video.is_file():
        raise ValueError("请先选择有效的视频文件。")
    if values["video_type"] not in ("game", "vlog") or values["reuse"] not in ("reuse", "redo"):
        raise ValueError("请选择有效的视频类型和产物策略。")
    values["video"] = str(video)
    workdir = task_directory(values, video, request.get("result"))
    model_root = directory(values["model_root"], Path(ROOT) / "models")
    return values, video, workdir, model_root


def validate_phase3_tracks(values, video):
    count = len(audio_tracks(str(video)))
    if not count:
        raise ValueError("这个视频没有音轨，无法执行阶段 3。")
    if values["video_type"] == "vlog" and count != 1:
        raise ValueError(f"Vlog 第三阶段需要一条音轨，当前视频有 {count} 条。")
    mixed = count == 1 or values["video_type"] == "vlog" or values["mixed"]
    keys = ("source_track",) if mixed else ("game_track", "voice_track")
    chosen = [int(values[key]) for key in keys]
    if any(index < 0 or index >= count for index in chosen) or len(set(chosen)) != len(chosen):
        raise ValueError("请选择有效且不同的游戏轨和人声轨，或使用混合音轨。")
    return count


def execute(request):
    values, video, workdir, model_root = task_inputs(request)
    phases = [n for n in PHASE_LABELS if values[f"p{n}"]]
    if not phases:
        raise ValueError("请至少勾选一个执行阶段。")
    count = validate_phase3_tracks(values, video) if values["p3"] else int(request.get("track_count", 0))
    overrides = task_overrides(values, model_root, count)
    jobs = task_jobs(values, str(workdir), sys.executable, overrides)
    path = save_task_settings(values, workdir, video)
    emit("log", text=f"已保存任务配置：{path}\n")
    stop = StopSignal(tree=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    if values["model_cache"].strip():
        env.update(cache_environment(directory(values["model_cache"], ROOT)))
    task_id = uuid.uuid4().hex
    progress = Progress(phases)
    progress._append(f"任务 ID：{task_id}\n")
    try:
        for name, cmd in jobs:
            if stop.stopped.is_set():
                raise InterruptedError("已停止")
            cmd.extend(["--task-id", task_id])
            progress._append(f"\n===== 启动 {name} =====\n{' '.join(cmd)}\n")
            with subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, encoding="utf-8", errors="replace", env=env, bufsize=1,
                                  creationflags=NO_CONSOLE, start_new_session=os.name != "nt") as process:
                stop.attach(process)
                try:
                    for line in process.stdout:
                        progress._append(line)
                        progress._parse_progress(line)
                    code = process.wait()
                finally:
                    stop.attach(None)
            if stop.stopped.is_set():
                raise InterruptedError("已被用户停止")
            if code:
                raise RuntimeError(f"{name} 退出码 {code}（详见日志）")
    except Exception as error:
        progress.finish(str(error), success=False, stopped=stop.stopped.is_set())
        return

    progress.finish("全部完成", success=True)
    result = {"result": str(workdir / "result"), "video": str(video)}
    try:
        with redirect_stdout(sys.stderr):
            write_json(Path(SETTINGS).parent / ".workbench_tasks" / f"{task_id}.json", result)
    except OSError as error:
        progress._append(f"无法保存最近任务：{error}\n", "err")
    emit("done", **result)


def main():
    try:
        request = json.loads(read_command())
        action = request["action"]
        if action == "defaults":
            values, saved = task_preferences(request)
            result = None
            if request.get("video"):
                video = Path(request["video"]).expanduser().resolve()
                result = str(task_directory(values, video, request.get("result")) / "result")
            visible = {key: value for key, value in values.items() if key not in GLOBAL_MODEL_FIELDS}
            visible["extra"] = task_extra(values["extra"])
            emit("defaults", values=visible, task_saved=saved, result=result, max_players=MAX_PLAYERS,
                 asr_backend=values["asr_backend"])
        elif action.startswith("workbench-"):
            from pipeline.workbench_settings import handle
            emit("settings", **handle(action, request, preferences))
        elif action == "save-task":
            values, video, workdir, model_root = task_inputs(request)
            count = validate_phase3_tracks(values, video) if values["p3"] else int(request.get("track_count", 0))
            task_overrides(values, model_root, count)
            path = save_task_settings(values, workdir, video)
            emit("task-saved", path=str(path))
        elif action == "tracks":
            emit("tracks", tracks=audio_tracks(request["video"]))
        elif action == "run":
            execute(request)
        elif action == "merge":
            paths, output = request["paths"], request["output"]
            if len(paths) < 2 or not output:
                raise ValueError("请至少选择两个视频并指定输出文件。")
            output = str(Path(output).resolve())
            if os.path.exists(output):
                raise ValueError("输出文件已存在，请选择其他文件名。")
            stop = StopSignal(tree=False)
            merge_files(paths, output, lambda event: emit(event[0], value=event[1]), stop.stopped.is_set, stop.attach)
        else:
            raise ValueError("未知的操作。")
    except Exception as error:
        emit("error", value=str(error))


if __name__ == "__main__":
    main()
