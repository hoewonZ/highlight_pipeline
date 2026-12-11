# -*- coding: utf-8 -*-
"""MKV stream-copy concatenation dialog."""
import json
import os
import queue
import subprocess
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

NO_CONSOLE = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
FIELDS = ('codec_type', 'codec_name', 'profile', 'width', 'height', 'pix_fmt',
          'r_frame_rate', 'sample_rate', 'channels', 'channel_layout', 'time_base',
          'extradata_hash')


def probe(path):
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format',
                             '-show_data_hash', 'sha256', '-of', 'json', path],
                            capture_output=True, text=True, encoding='utf-8', errors='replace',
                            creationflags=NO_CONSOLE, check=True)
    return json.loads(result.stdout)


def check_inputs(paths):
    infos = [probe(path) for path in paths]
    base = infos[0]['streams']
    if not base or not any(s.get('codec_type') == 'video' for s in base):
        raise ValueError('第一个文件没有视频轨道。')
    for path, info in zip(paths[1:], infos[1:]):
        streams = info['streams']
        if len(streams) != len(base):
            raise ValueError(f'{os.path.basename(path)} 的轨道数量与第一个文件不同。')
        for i, (a, b) in enumerate(zip(base, streams)):
            different = [key for key in FIELDS if a.get(key) != b.get(key)]
            if different:
                raise ValueError(f'{os.path.basename(path)} 的第 {i + 1} 条轨道参数不同：{", ".join(different)}。')
    duration = sum(float(info['format']['duration']) for info in infos)
    if duration <= 0:
        raise ValueError('无法获取视频时长。')
    return infos, duration


def merge_files(paths, output, emit, cancelled, attach):
    list_path = None
    try:
        infos, duration = check_inputs(paths)
        counts = {}
        for stream in infos[0]['streams']:
            kind = stream.get('codec_type', 'unknown')
            counts[kind] = counts.get(kind, 0) + 1
        detail = '检查通过：' + '，'.join(f'{kind} {count} 条' for kind, count in counts.items()) + f'；总时长约 {duration / 60:.1f} 分钟。\n轨道顺序及编码参数一致，将直接复制所有轨道。'
        emit(('detail', detail))
        if cancelled():
            raise InterruptedError('已取消。')
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n', suffix='.ffconcat', delete=False) as f:
            list_path = f.name
            for path in paths:
                # concat 文件使用单引号；文件名中的单引号需要跳出引号并转义。
                escaped = os.path.abspath(path).replace('\\', '/').replace("'", "'\\''")
                f.write(f"file '{escaped}'\n")
        with tempfile.TemporaryFile(mode='w+', encoding='utf-8', errors='replace') as err:
            process = subprocess.Popen(['ffmpeg', '-hide_banner', '-nostdin', '-n', '-f', 'concat', '-safe', '0', '-i', list_path, '-map', '0', '-c', 'copy', '-progress', 'pipe:1', '-nostats', output], stdout=subprocess.PIPE, stderr=err, text=True, encoding='utf-8', errors='replace', creationflags=NO_CONSOLE)
            attach(process)
            if cancelled() and process.poll() is None:
                process.terminate()
            for line in process.stdout:
                if line.startswith('out_time_us='):
                    try:
                        emit(('progress', min(99.9, int(line.split('=', 1)[1]) / 1000000 / duration * 100)))
                    except ValueError:
                        pass
            code = process.wait()
            err.seek(0)
            log = err.read()
        attach(None)
        if cancelled():
            raise InterruptedError('已取消。未完成的输出文件已保留，请手动删除。')
        if code:
            raise RuntimeError('FFmpeg 合并失败：\n' + log[-3000:])
        emit(('done', output))
    except Exception as exc:
        emit(('error', str(exc)))
    finally:
        attach(None)
        if list_path and os.path.exists(list_path):
            os.unlink(list_path)


class MergeDialog:
    def __init__(self, parent):
        self.win = tk.Toplevel(parent)
        self.win.title('MKV 合并')
        self.win.geometry('760x520')
        self.paths = []
        self.output = tk.StringVar()
        self.status = tk.StringVar(value='添加至少两个视频，按列表顺序合并。')
        self.progress = tk.DoubleVar()
        self.events = queue.Queue()
        self.busy = False
        self.proc = None
        self.cancelled = False
        self.win.protocol('WM_DELETE_WINDOW', self.close)
        frame = ttk.Frame(self.win, padding=10)
        frame.pack(fill='both', expand=True)
        ttk.Label(frame, text='视频列表（按显示顺序合并）').pack(anchor='w')
        self.listbox = tk.Listbox(frame, selectmode='extended', height=8)
        self.listbox.pack(fill='both', expand=True, pady=5)
        bar = ttk.Frame(frame)
        bar.pack(fill='x')
        self.controls = []
        for label, cmd in [('添加视频', self.add), ('移除', self.remove), ('上移', lambda: self.move(-1)), ('下移', lambda: self.move(1))]:
            button = ttk.Button(bar, text=label, command=cmd)
            button.pack(side='left', padx=(0, 5))
            self.controls.append(button)
        row = ttk.Frame(frame)
        row.pack(fill='x', pady=10)
        ttk.Label(row, text='输出文件').pack(side='left')
        self.entry = ttk.Entry(row, textvariable=self.output)
        self.entry.pack(side='left', fill='x', expand=True, padx=5)
        button = ttk.Button(row, text='选择位置…', command=self.pick_output)
        button.pack(side='left')
        self.controls.append(button)
        self.details = tk.Text(frame, height=4, wrap='word', state='disabled')
        self.details.pack(fill='x')
        ttk.Progressbar(frame, variable=self.progress, maximum=100).pack(fill='x', pady=(10, 3))
        ttk.Label(frame, textvariable=self.status, wraplength=720).pack(anchor='w')
        actions = ttk.Frame(frame)
        actions.pack(fill='x', pady=8)
        self.start_button = ttk.Button(actions, text='检查并合并', command=self.start)
        self.start_button.pack(side='left')
        self.cancel_button = ttk.Button(actions, text='取消合并', command=self.cancel, state='disabled')
        self.cancel_button.pack(side='left', padx=5)
        self.win.after(100, self.poll)

    def refresh(self):
        self.listbox.delete(0, 'end')
        for path in self.paths:
            self.listbox.insert('end', path)

    def add(self):
        paths = filedialog.askopenfilenames(parent=self.win, title='选择要合并的视频', filetypes=[('MKV 视频', '*.mkv'), ('所有文件', '*.*')])
        self.paths.extend(p for p in paths if p not in self.paths)
        self.refresh()

    def remove(self):
        for i in reversed(self.listbox.curselection()):
            del self.paths[i]
        self.refresh()

    def move(self, direction):
        selected = list(self.listbox.curselection())
        if not selected or (direction < 0 and selected[0] == 0) or (direction > 0 and selected[-1] == len(self.paths)-1):
            return
        for i in (selected if direction < 0 else reversed(selected)):
            j = i + direction
            self.paths[i], self.paths[j] = self.paths[j], self.paths[i]
        self.refresh()
        for i in selected:
            self.listbox.selection_set(i + direction)

    def pick_output(self):
        path = filedialog.asksaveasfilename(parent=self.win, title='保存合并视频', defaultextension='.mkv', filetypes=[('MKV 视频', '*.mkv')])
        if path:
            self.output.set(path)

    def start(self):
        paths, output = list(self.paths), self.output.get().strip()
        if len(paths) < 2 or not output:
            messagebox.showerror('无法合并', '请至少选择两个视频并指定输出文件。', parent=self.win)
            return
        if os.path.exists(output):
            messagebox.showerror('无法合并', '输出文件已存在，请选择其他文件名。', parent=self.win)
            return
        self.busy, self.cancelled = True, False
        self.progress.set(0)
        self.status.set('正在检查轨道和编码参数…')
        for widget in self.controls + [self.start_button, self.entry]:
            widget.configure(state='disabled')
        self.cancel_button.configure(state='normal')
        threading.Thread(target=self.worker, args=(paths, output), daemon=True).start()

    def worker(self, paths, output):
        merge_files(paths, output, self.events.put, lambda: self.cancelled,
                    lambda process: setattr(self, 'proc', process))

    def cancel(self):
        self.cancelled = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        self.status.set('正在取消…')

    def close(self):
        if self.busy:
            messagebox.showinfo('正在合并', '请先取消合并，等待任务结束后再关闭。', parent=self.win)
        else:
            self.win.destroy()

    def poll(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == 'detail':
                    self.details.configure(state='normal')
                    self.details.delete('1.0', 'end')
                    self.details.insert('1.0', value)
                    self.details.configure(state='disabled')
                    self.status.set('正在合并…')
                elif kind == 'progress':
                    self.progress.set(value)
                    self.status.set(f'正在合并… {value:.1f}%')
                else:
                    self.busy = False
                    for widget in self.controls + [self.start_button, self.entry]:
                        widget.configure(state='normal')
                    self.cancel_button.configure(state='disabled')
                    if kind == 'done':
                        self.progress.set(100)
                        self.status.set('合并完成。')
                        messagebox.showinfo('合并完成', f'文件已保存：\n{value}', parent=self.win)
                    else:
                        self.status.set('合并未完成。')
                        messagebox.showerror('合并未完成', value, parent=self.win)
        except queue.Empty:
            pass
        self.win.after(100, self.poll)
