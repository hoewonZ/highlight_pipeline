"""Detect near-digital silence in individual audio streams and audition results."""
import json
import os
import re
import shutil
import subprocess
import threading
import tkinter as tk
from tkinter import messagebox, ttk

FLAGS = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0


def scan(video):
    ffmpeg, ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
    if not ffmpeg or not ffprobe:
        raise RuntimeError('请安装 FFmpeg，并确保 ffmpeg 和 ffprobe 在 PATH 中。')
    probe = subprocess.run([ffprobe, '-v', 'error', '-show_entries',
        'format=duration:stream=codec_type:stream_tags=title', '-of', 'json', video],
        capture_output=True, text=True, encoding='utf-8', errors='replace', creationflags=FLAGS, check=True)
    info = json.loads(probe.stdout)
    streams = [s for s in info.get('streams', []) if s.get('codec_type') == 'audio']
    duration = float(info.get('format', {}).get('duration') or 0)
    if not streams:
        raise RuntimeError('视频没有音轨。')
    results = []
    for i in range(len(streams)):
        p = subprocess.run([ffmpeg, '-hide_banner', '-nostats', '-i', video, '-map', f'0:a:{i}',
            '-af', 'silencedetect=n=-150dB:d=0.5', '-f', 'null', os.devnull],
            capture_output=True, text=True, encoding='utf-8', errors='replace', creationflags=FLAGS)
        if p.returncode:
            raise RuntimeError(p.stderr[-1500:])
        start = None
        for line in p.stderr.splitlines():
            m = re.search(r'silence_start:\s*([-\d.]+)', line)
            if m:
                start = float(m.group(1))
            m = re.search(r'silence_end:\s*([-\d.]+)', line)
            if m and start is not None:
                end = float(m.group(1))
                if not (duration and start <= 0.1 and end >= duration - 0.5):
                    results.append((start, end, i))
                start = None
    results.sort()
    merged = []
    for start, end, track in results:
        if merged and start <= merged[-1][1] + 0.1:
            merged[-1][1] = max(end, merged[-1][1])
            merged[-1][2].add(track)
        else:
            merged.append([start, end, {track}])
    return streams, merged


def stamp(t):
    h = int(t // 3600); m = int(t % 3600 // 60); s = t % 60
    return f'{h:02d}:{m:02d}:{s:06.3f}'


class AudioCheckDialog:
    def __init__(self, parent, video):
        self.video = video
        self.win = tk.Toplevel(parent)
        self.win.title('音频异常检查')
        self.win.geometry('760x420')
        self.status = ttk.Label(self.win, text='正在逐轨扫描，请稍候…')
        self.status.pack(anchor='w', padx=12, pady=8)
        self.list = ttk.Treeview(self.win, columns=('start', 'end', 'duration', 'tracks'), show='headings', height=10)
        for key, name, width in [('start','开始',140), ('end','结束',140), ('duration','持续秒数',110), ('tracks','检测到近数字静音的音轨',300)]:
            self.list.heading(key, text=name); self.list.column(key, width=width)
        self.list.pack(fill='both', expand=True, padx=12)
        bar = ttk.Frame(self.win); bar.pack(fill='x', padx=12, pady=8)
        ttk.Label(bar, text='播放音轨（从 0 开始）').pack(side='left')
        self.track = ttk.Combobox(bar, state='readonly', width=32)
        self.track.pack(side='left', padx=8)
        ttk.Button(bar, text='从异常前 5 秒播放', command=self.play).pack(side='left')
        ttk.Label(self.win, text='播放使用 ffplay 直接读取原视频；关闭播放窗口后可切换音轨。', foreground='#666').pack(anchor='w', padx=12, pady=(0,8))
        self.streams, self.results = [], []
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        try:
            result = scan(self.video)
            self.win.after(0, lambda: self._done(result))
        except Exception as exc:
            msg = str(exc)
            try: self.win.after(0, lambda: self._error(msg))
            except RuntimeError: pass

    def _error(self, msg):
        if self.win.winfo_exists():
            self.status.config(text='检查失败：' + msg)

    def _done(self, result):
        if not self.win.winfo_exists(): return
        self.streams, self.results = result
        self.track['values'] = [f"{i}  {(s.get('tags') or {}).get('title', '')}" for i, s in enumerate(self.streams)]
        if self.streams: self.track.current(0)
        for n, (start, end, tracks) in enumerate(self.results):
            self.list.insert('', 'end', iid=str(n), values=(stamp(start), stamp(end), f'{end-start:.3f}', ', '.join(map(str, sorted(tracks)))))
        if self.results:
            self.list.selection_set('0')
            self.status.config(text=f'发现 {len(self.results)} 处近数字静音候选，请试听确认。')
        else:
            self.status.config(text='未发现符合条件的异常（低于 −150 dB 且持续至少 0.5 秒）。')

    def play(self):
        selected = self.list.selection()
        if not selected: return
        ffplay = shutil.which('ffplay')
        if not ffplay:
            messagebox.showerror('缺少 ffplay', '请安装带 ffplay 的 FFmpeg 并加入 PATH。', parent=self.win); return
        start = max(0, self.results[int(selected[0])][0] - 5)
        subprocess.Popen([ffplay, '-autoexit', '-ss', str(start), '-ast', f'a:{self.track.current()}',
                          '-window_title', '音频异常试听', '-x', '800', '-y', '450', self.video], creationflags=FLAGS)
