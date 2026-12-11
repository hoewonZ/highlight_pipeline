"""Desktop launcher for the native editor and video analysis."""

import json
import os
from pathlib import Path
import subprocess
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

from pipeline.gui import App, NO_CONSOLE, ROOT, SETTINGS, default_pipeline_python
from pipeline.runtime_settings import PHASE3_TASK_SETTINGS, TASK_SETTINGS, directory


PROJECT_FILES = ("scenes.json", "speech.json", "game_sound.json")
RECENT_LIMIT = 8
SIDEBAR = "#202329"
SURFACE = "#282C33"
TEXT = "#EEF0F4"
MUTED = "#ADB5C2"
FONT = "Microsoft YaHei UI"


def project_name(result):
    return result.parent.name if result.name.lower() == "result" else result.name


def project_key(result):
    return os.path.normcase(os.path.normpath(result))


def project_updated(result):
    workdir = result.parent if result.name.lower() == "result" else result
    files = [workdir / "preview_tracks.json", workdir / TASK_SETTINGS, workdir / PHASE3_TASK_SETTINGS,
             *(result / name for name in PROJECT_FILES)]
    return max((path.stat().st_mtime for path in files if path.is_file()), default=0)


class Workbench:
    def __init__(self, window, workspace=Path(ROOT)):
        self.window = window
        self.workspace = workspace
        state_dir = Path(SETTINGS).parent if os.environ.get("HIGHLIGHT_SETTINGS_FILE") else workspace
        self.history_path = state_dir / ".workbench_recent.json"
        self.receipt_dir = state_dir / ".workbench_tasks"
        self.editor_output = workspace / "windows_timeline" / "bin" / "Release" / "net8.0-windows"
        self.editor_exe = self.editor_output / "WindowsTimeline.exe"
        self.status = tk.StringVar(master=window)
        self.builder = None
        self.recent = []
        self._build_window()
        self._load_recent()
        self._watch_receipts()

    def _build_window(self):
        self.window.title("高光流水线 · 启动入口")
        width = min(700, self.window.winfo_screenwidth())
        height = min(430, self.window.winfo_screenheight() - 60)
        left = max(0, (self.window.winfo_screenwidth() - width) // 2)
        top = max(0, (self.window.winfo_screenheight() - height) // 2)
        self.window.geometry(f"{width}x{height}+{left}+{top}")
        self.window.configure(background=SURFACE)

        style = ttk.Style(self.window)
        style.theme_use("clam")
        style.configure("Recent.TButton", background=SIDEBAR, foreground=TEXT, borderwidth=0,
                        anchor="w", padding=(10, 6), font=(FONT, 10))
        style.map("Recent.TButton", background=[("pressed", "#414952"), ("active", "#343A44"), ("focus", "#343A44")])
        style.configure("Remove.Recent.TButton", foreground=MUTED, anchor="center", padding=(5, 6))
        style.configure("Create.TButton", background="#2C374A", foreground="#AEC8FC", bordercolor="#506787",
                        focuscolor="#AEC8FC", lightcolor="#2C374A", darkcolor="#2C374A", borderwidth=1,
                        padding=(22, 12), font=(FONT, 11))
        style.map("Create.TButton", background=[("pressed", "#3C5170"), ("active", "#354660"), ("focus", "#354660")])

        sidebar = tk.Frame(self.window, bg=SIDEBAR, width=272)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        tk.Label(sidebar, text="最近任务", bg=SIDEBAR, fg=MUTED, font=(FONT, 10, "bold"),
                 anchor="w").pack(fill="x", padx=24, pady=(28, 10))
        self.links = tk.Frame(sidebar, bg=SIDEBAR)
        self.links.pack(fill="both", expand=True, padx=14)

        main = tk.Frame(self.window, bg=SURFACE)
        main.pack(side="left", fill="both", expand=True)
        center = tk.Frame(main, bg=SURFACE)
        center.place(relx=.5, rely=.47, anchor="center")
        tk.Label(center, text="高光流水线", bg=SURFACE, fg=TEXT, font=(FONT, 22, "bold")).pack(pady=(0, 22))
        actions = tk.Frame(center, bg=SURFACE)
        actions.pack()
        ttk.Button(actions, text="＋  新建任务", style="Create.TButton", command=self.create_task).pack(
            side="left", padx=(0, 10))
        ttk.Button(actions, text="打开已有任务", style="Create.TButton", command=self.open_task).pack(side="left")
        self.window.update_idletasks()
        self.window.minsize(max(550, sidebar.winfo_reqwidth() + actions.winfo_reqwidth() + 24), 400)
        ttk.Button(main, text="⚙  设置", style="Recent.TButton", command=self.open_settings).place(
            relx=1, rely=1, x=-15, y=-14, anchor="se")
        status = tk.Label(main, textvariable=self.status, bg=SURFACE, fg=MUTED, justify="left", anchor="w",
                          font=(FONT, 9))
        status.pack(side="bottom", fill="x", padx=(16, 126), pady=16)
        status.bind("<Configure>", lambda event: status.configure(wraplength=event.width))

    def _read_history(self):
        try:
            data = json.loads(self.history_path.read_text(encoding="utf-8"))
            entries, removed = (data["recent"], set(data["removed"])) if isinstance(data, dict) else (data, set())
            entries = [(Path(item["result"]), item.get("video")) for item in entries]
        except (OSError, ValueError, TypeError, KeyError):
            return [], set()
        history = []
        for result, video in entries:
            try:
                if project_updated(result):
                    history.append((result, video))
            except OSError:
                continue
        return history, removed

    @staticmethod
    def _recent_entries(entries, removed):
        recent = []
        seen = set()
        for result, video in entries:
            key = project_key(result)
            if key not in removed and key not in seen:
                seen.add(key)
                recent.append((result, video))
            if len(recent) == RECENT_LIMIT:
                break
        return recent

    def _show_recent(self, entries):
        self.recent = entries
        for widget in self.links.winfo_children():
            widget.destroy()
        if not self.recent:
            tk.Label(self.links, text="暂无最近任务", bg=SIDEBAR, fg=MUTED, font=(FONT, 10)).pack(anchor="w", padx=10)
        for result, video in self.recent:
            row = tk.Frame(self.links, bg=SIDEBAR)
            row.pack(fill="x", pady=1)
            ttk.Button(row, text="×", width=2, style="Remove.Recent.TButton",
                       command=lambda r=result: self._remove_recent(r)).pack(side="right", fill="y")
            ttk.Button(row, text=project_name(result), style="Recent.TButton",
                       command=lambda r=result, v=video: self.open_editor(r, v)).pack(side="left", fill="x", expand=True)

    def _load_recent(self):
        history, removed = self._read_history()
        discovered = []
        for root in dict.fromkeys((self._workspace_root(), self.workspace)):
            try:
                for child in root.iterdir():
                    result = child / "result"
                    updated = project_updated(result)
                    if updated:
                        discovered.append((updated, result))
            except FileNotFoundError:
                continue
            except OSError as error:
                self.status.set(f"无法扫描任务目录：{error}")
        entries = [*history, *((result, None) for _, result in sorted(discovered, reverse=True))]
        self._show_recent(self._recent_entries(entries, removed))

    def _workspace_root(self):
        return directory(self._preferences().get("workspace_root") or
                         os.environ.get("HIGHLIGHT_WORKSPACE_ROOT"), self.workspace)

    @staticmethod
    def _preferences():
        try:
            data = json.loads(Path(SETTINGS).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _remember(self, result, video):
        history, removed = self._read_history()
        removed.discard(project_key(result))
        entries = self._recent_entries([(result, video), *history, *self.recent], removed)
        self._write_history(entries, removed)
        self._show_recent(entries)

    def _remove_recent(self, result):
        history, removed = self._read_history()
        removed.add(project_key(result))
        try:
            self._write_history(self._recent_entries(history, removed), removed)
        except OSError as error:
            messagebox.showwarning("无法移除最近任务", str(error), parent=self.window)
            return
        self._load_recent()

    def _write_history(self, entries, removed):
        temp = self.history_path.with_suffix(f".{uuid4().hex}.tmp")
        try:
            self.history_path.parent.mkdir(parents=True, exist_ok=True)
            data = {"recent": [{"result": str(path), "video": source} for path, source in entries],
                    "removed": sorted(removed)}
            temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            temp.replace(self.history_path)
        finally:
            temp.unlink(missing_ok=True)

    def open_editor(self, result, video=None):
        if self.builder:
            return
        if self.editor_exe.is_file():
            self._launch_editor(result, video)
            return
        try:
            self.builder = subprocess.Popen(
                ["dotnet", "build", str(self.workspace / "windows_timeline" / "WindowsTimeline.csproj"),
                 "-c", "Release", "--nologo", "-o", str(self.editor_output)],
                cwd=self.workspace, creationflags=NO_CONSOLE)
        except OSError as error:
            messagebox.showerror("无法构建原生剪辑器", str(error), parent=self.window)
            return
        self.status.set("正在构建原生剪辑器…")
        self.window.after(200, self._finish_build, result, video)

    def _finish_build(self, result, video):
        code = self.builder.poll()
        if code is None:
            self.window.after(200, self._finish_build, result, video)
            return
        self.builder = None
        if code == 0 and self.editor_exe.is_file():
            self._launch_editor(result, video)
        else:
            self.status.set("原生剪辑器构建失败，请检查 .NET 8 SDK。")

    def _launch_editor(self, result, video):
        python = self._preferences().get("py") or default_pipeline_python()
        if os.path.isabs(python) and not Path(python).is_file():
            python = default_pipeline_python()
        args = [self.editor_exe, "--root", self.workspace, "--python", python, "--workbench", "1"]
        if result is not None:
            args.extend(["--dir", result])
        if video:
            args.extend(["--video", video])
        try:
            subprocess.Popen(args, cwd=self.workspace)
        except OSError as error:
            self.status.set(str(error))
            return
        try:
            if result is not None:
                self._remember(result, video)
        except OSError as error:
            messagebox.showwarning("无法保存最近任务", str(error), parent=self.window)
        self.window.destroy()

    def open_settings(self):
        dialog = tk.Toplevel(self.window)
        dialog.transient(self.window)
        App(dialog, settings_only=True)
        dialog.bind("<Destroy>", lambda event: self.window.after_idle(self._load_recent)
                    if event.widget is dialog else None, add="+")
        dialog.grab_set()

    def create_task(self):
        self.open_editor(None)

    def open_task(self):
        if self.builder:
            return
        workspace = self._workspace_root()
        selected = filedialog.askdirectory(parent=self.window, title="选择任务工作目录或 result 目录",
                                           initialdir=str(workspace if workspace.is_dir() else self.workspace),
                                           mustexist=True)
        if not selected:
            return

        result = Path(selected)
        try:
            if result.name.lower() != "result" and not any((result / name).is_file() for name in PROJECT_FILES):
                result /= "result"
            if not project_updated(result):
                messagebox.showwarning("未找到已有任务", "请选择包含任务设置、分析结果或预览轨道的任务目录。",
                                       parent=self.window)
                return
        except OSError as error:
            messagebox.showerror("无法读取任务目录", str(error), parent=self.window)
            return

        video = next((source for path, source in self.recent if path == result and source and Path(source).is_file()), None)
        self.open_editor(result, video)

    def _watch_receipts(self):
        for path in self.receipt_dir.glob("*.json"):
            try:
                task = json.loads(path.read_text(encoding="utf-8"))
                result = Path(task["result"])
                if project_updated(result):
                    self._remember(result, task.get("video"))
                    path.unlink(missing_ok=True)
            except (OSError, ValueError, TypeError, KeyError) as error:
                self.status.set(f"读取任务结果失败：{error}")
        self.window.after(1000, self._watch_receipts)


def main():
    window = tk.Tk()
    Workbench(window)
    window.mainloop()


if __name__ == "__main__":
    main()
