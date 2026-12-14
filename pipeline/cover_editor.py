"""Tk editor for a preview track or a custom draft cover."""
from copy import deepcopy
from pathlib import Path
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from PIL import ImageTk

from pipeline.color_swatches import ColorSwatches, OUTLINE_COLORS, TEXT_COLORS
from pipeline.cover_assets import (new_cover, render_cover, portable_path, validate_cover,
                                   save_track_covers)
from pipeline.jianying_cover import extract_cover_frame, parse_cover_time


class CoverEditor(tk.Toplevel):
    def __init__(self, parent, preview_path, track_id, binding, video, default_font,
                 on_saved, on_default_font, *, custom_base=None, custom_cover=None):
        super().__init__(parent)
        self.title('自定义草稿封面' if custom_base is not None else '预览封面 · 原帧 / PNG / 标题')
        self.geometry('1160x850')
        self.minsize(900, 700)
        self.preview_path = Path(preview_path) if custom_base is None else None
        self.base = self.preview_path.parent if self.preview_path is not None else Path(custom_base)
        self.track_id, self.video = track_id, video
        self.expected = deepcopy(binding)
        if self.preview_path is None:
            self.covers = [deepcopy(custom_cover) if custom_cover else new_cover()]
        else:
            self.covers = deepcopy(binding.get('candidates', [])) or [new_cover()]
        self.default_font = default_font
        self.on_saved, self.on_default_font = on_saved, on_default_font
        self.active = next((i for i, c in enumerate(self.covers) if c['id'] == binding.get('selected_id')), 0)
        self.bounds, self.drag = {}, None
        self._loading = False
        self._capturing = False
        self._dirty = False
        self.candidate = tk.StringVar()
        self.layer = tk.StringVar(value='标题')
        self.frame_time = tk.StringVar()
        self.font = tk.StringVar()
        self.font_size = tk.StringVar()
        self.title_color = tk.StringVar()
        self.stroke_color = tk.StringVar()
        self.stroke_width = tk.StringVar()
        self.bg_scale = tk.StringVar()
        self.png_scale = tk.StringVar()
        self.info = tk.StringVar()
        top = ttk.Frame(self, padding=8)
        top.pack(fill='x')
        if self.preview_path is not None:
            ttk.Label(top, text='封面候选').pack(side='left')
            self.choices = ttk.Combobox(top, textvariable=self.candidate, state='readonly', width=46)
            self.choices.pack(side='left', padx=6)
            self.choices.bind('<<ComboboxSelected>>', self.choose)
            ttk.Button(top, text='新增候选', command=self.add_candidate).pack(side='left')
        action = '保存并用于草稿封面' if self.preview_path is None else '保存并用于此预览'
        ttk.Button(top, text=action, command=self.save).pack(side='right')
        ttk.Button(top, text='导出效果 PNG', command=self.export).pack(side='right', padx=6)
        self.canvas = tk.Canvas(self, background='#202024', highlightthickness=0)
        self.canvas.pack(fill='both', expand=True, padx=8)
        self.canvas.bind('<Configure>', lambda _e: self.draw())
        self.canvas.bind('<ButtonPress-1>', self.press)
        self.canvas.bind('<B1-Motion>', self.move)
        self.canvas.bind('<ButtonRelease-1>', lambda _e: setattr(self, 'drag', None))
        controls = ttk.Frame(self, padding=8)
        controls.pack(fill='x')
        controls.columnconfigure(1, weight=1)
        ttk.Label(controls, text='封面文字（支持换行）').grid(row=0, column=0, sticky='w')
        self.title_text = tk.Text(controls, height=2, width=40, undo=True)
        self.title_text.grid(row=0, column=1, columnspan=3, sticky='ew')
        self.title_text.bind('<KeyRelease>', lambda _e: self.changed())
        ttk.Label(controls, text='字体文件').grid(row=1, column=0, sticky='w')
        ttk.Entry(controls, textvariable=self.font).grid(row=1, column=1, sticky='ew')
        ttk.Button(controls, text='选择字体', command=self.pick_font).grid(row=1, column=2, padx=4)
        ttk.Button(controls, text='设为默认字体', command=self.set_default_font).grid(row=1, column=3)
        row = ttk.Frame(controls)
        row.grid(row=2, column=0, columnspan=4, sticky='ew', pady=5)
        for label, variable, low, high in [('字号', self.font_size, 12, 400),
                                          ('背景缩放', self.bg_scale, .1, 5),
                                          ('PNG 缩放', self.png_scale, .05, 5)]:
            ttk.Label(row, text=label).pack(side='left', padx=(0, 4))
            widget = ttk.Spinbox(row, textvariable=variable, from_=low, to=high,
                                 increment=1 if label == '字号' else .05, width=7, command=self.changed)
            widget.pack(side='left', padx=(0, 12))
            widget.bind('<Return>', lambda _e: self.changed())
            widget.bind('<FocusOut>', lambda _e: self.changed())
        self.layers = ttk.Combobox(row, textvariable=self.layer, state='readonly', width=16)
        self.layers.pack(side='right')
        self.layers.bind('<<ComboboxSelected>>', lambda _e: self.load_png_scale())
        ttk.Label(row, text='拖动图层：').pack(side='right')
        colors = ttk.Frame(controls)
        colors.grid(row=3, column=0, columnspan=4, sticky='w', pady=(0, 5))
        ttk.Label(colors, text='标题颜色').pack(side='left', padx=(0, 4))
        ColorSwatches(colors, self.title_color, TEXT_COLORS, self.changed).pack(side='left')
        ttk.Label(colors, text='描边颜色').pack(side='left', padx=(12, 4))
        ColorSwatches(colors, self.stroke_color, OUTLINE_COLORS, self.change_stroke_color).pack(side='left')
        ttk.Label(colors, text='描边宽度').pack(side='left', padx=(12, 4))
        ttk.Spinbox(colors, textvariable=self.stroke_width, from_=0, to=100, width=6).pack(side='left')
        self.stroke_width.trace_add('write', lambda *_: self.changed())
        source = ttk.Frame(controls)
        source.grid(row=4, column=0, columnspan=4, sticky='ew')
        ttk.Label(source, text='原视频时间').pack(side='left')
        ttk.Entry(source, textvariable=self.frame_time, width=14).pack(side='left', padx=6)
        self.capture_button = ttk.Button(source, text='从视频截取', command=self.capture)
        self.capture_button.pack(side='left')
        ttk.Button(source, text='选择原帧图片', command=self.pick_background).pack(side='left', padx=4)
        ttk.Button(source, text='添加透明 PNG', command=self.add_png).pack(side='left')
        ttk.Button(source, text='删除所选 PNG', command=self.remove_png).pack(side='left', padx=4)
        ttk.Label(controls, textvariable=self.info, wraplength=1080).grid(row=5, column=0, columnspan=4, sticky='w', pady=5)
        ttk.Label(controls, text='画布内点击并拖动 PNG / 标题；背景可拖动取景。缩放以图层中心为基准。保存只写配置，原素材保持独立。').grid(row=6, column=0, columnspan=4, sticky='w')
        self.font.trace_add('write', lambda *_: self.changed())
        self.frame_time.trace_add('write', lambda *_: setattr(self, '_dirty', True) if not self._loading else None)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.load()

    @property
    def cover(self):
        return self.covers[self.active]

    def refresh_choices(self):
        if self.preview_path is None:
            return
        self.choices['values'] = tuple(f'{i + 1}. {c["title"].replace(chr(10), " · ") or "未命名"}' for i, c in enumerate(self.covers))
        self.choices.current(self.active)

    def load(self):
        self._loading = True
        self.refresh_choices()
        self.title_text.delete('1.0', 'end')
        self.title_text.insert('1.0', self.cover['title'])
        self.frame_time.set(str(self.cover.get('frame_time', 0)))
        style = self.cover.get('title_style', {})
        self.font.set(style.get('font_path') or self.default_font)
        self.font_size.set(str(style.get('font_size', 112)))
        self.title_color.set(style.get('color', '#FFF3CB'))
        self.stroke_color.set(style.get('stroke_color', '#19120E'))
        self.stroke_width.set(str(style.get('stroke_width', 8)))
        self.bg_scale.set(str(self.cover.get('background', {}).get('scale', 1)))
        self.layers['values'] = ('标题', '背景', *(f'PNG {i + 1}' for i in range(len(self.cover.get('png_layers', [])))))
        if self.layer.get() not in self.layers['values']:
            self.layer.set('标题')
        self.load_png_scale()
        self._loading = False
        self.draw()

    def load_png_scale(self):
        index = self.png_index()
        self.png_scale.set(str(self.cover['png_layers'][index].get('scale', 1)) if index is not None else '1')

    def png_index(self):
        return int(self.layer.get().split()[1]) - 1 if self.layer.get().startswith('PNG ') else None

    def collect(self):
        candidate = deepcopy(self.cover)
        candidate['title'] = self.title_text.get('1.0', 'end-1c')
        if self.preview_path is not None:
            candidate['frame_time'] = parse_cover_time(self.frame_time.get())
        candidate['title_style'].update(font_path=self.font.get(), font_size=float(self.font_size.get()))
        candidate['title_style'].update(color=self.title_color.get(), stroke_color=self.stroke_color.get(),
                                        stroke_width=float(self.stroke_width.get()))
        candidate['background']['scale'] = float(self.bg_scale.get())
        index = self.png_index()
        if index is not None:
            candidate['png_layers'][index]['scale'] = float(self.png_scale.get())
        validate_cover(candidate)
        self.covers[self.active] = candidate

    def changed(self):
        if self._loading:
            return
        self._dirty = True
        try:
            self.collect()
            self.draw()
        except (ValueError, OSError) as exc:
            self.info.set(str(exc))

    def choose(self, _event=None):
        target = self.choices.current()
        try:
            self.collect()
        except ValueError as exc:
            self.choices.current(self.active)
            messagebox.showerror('封面参数无效', str(exc), parent=self)
            return
        self.active = target
        self._dirty = True
        self.load()

    def add_candidate(self):
        try:
            self.collect()
            copy = deepcopy(self.cover)
            copy['id'] = new_cover()['id']
            copy['title'] += '（候选）'
            self.covers.append(copy)
            self.active = len(self.covers) - 1
            self._dirty = True
            self.load()
        except ValueError as exc:
            messagebox.showerror('封面参数无效', str(exc), parent=self)

    def draw(self):
        width, height = max(2, self.canvas.winfo_width()), max(2, self.canvas.winfo_height())
        dw, dh = self.cover.get('canvas_size', [1920, 1080])
        self.ratio = min(width / dw, height / dh)
        size = (max(1, round(dw * self.ratio)), max(1, round(dh * self.ratio)))
        self.offset = ((width - size[0]) / 2, (height - size[1]) / 2)
        try:
            image, self.bounds = render_cover(self.cover, self.base, self.default_font, size, True)
            self.photo = ImageTk.PhotoImage(image, master=self)
            self.canvas.delete('all')
            self.canvas.create_image(*self.offset, image=self.photo, anchor='nw')
            if not self.bounds and width > 40 and height > 40:
                hint = ('当前预览轨没有分层封面。\n可在主窗口切换到已有封面的预览轨，'
                        '或在此选择原帧图片开始编辑。' if self.preview_path is not None else
                        '请选择原帧图片，或从视频截取一帧。')
                self.canvas.create_text(width / 2, height / 2, text=hint,
                                        width=width - 32, fill='#E6E6EA', justify='center')
            paths = ', '.join(layer['path'] for layer in self.cover.get('png_layers', [])) or '未添加'
            self.info.set(f'原视频：{self.video}  |  原帧：{self.cover.get("frame_time", 0):g} 秒\n背景：{self.cover.get("background", {}).get("path", "未选择")}  |  PNG：{paths}')
        except (ValueError, OSError) as exc:
            self.bounds = {}
            self.canvas.delete('all')
            self.canvas.create_text(width / 2, height / 2, text=str(exc), fill='white', width=width - 20)
            self.info.set(str(exc))

    def press(self, event):
        x, y = event.x - self.offset[0], event.y - self.offset[1]
        key = next((key for key, (l, t, r, b) in reversed(list(self.bounds.items()))
                    if l <= x <= r and t <= y <= b), None)
        if key is None:
            return
        self.layer.set('标题' if key == 'title' else '背景' if key == 'background' else f'PNG {int(key.split(":")[1]) + 1}')
        self.load_png_scale()
        target = self.cover['title_style'] if key == 'title' else self.cover['background'] if key == 'background' else self.cover['png_layers'][int(key.split(':')[1])]
        self.drag = (target, event.x, event.y, target.get('x', 960), target.get('y', 540))

    def move(self, event):
        if not self.drag:
            return
        target, x, y, original_x, original_y = self.drag
        target.update(x=round(original_x + (event.x - x) / self.ratio, 2),
                      y=round(original_y + (event.y - y) / self.ratio, 2))
        self._dirty = True
        self.draw()

    def pick_font(self):
        path = filedialog.askopenfilename(parent=self, title='选择标题字体', filetypes=[('字体', '*.ttf *.otf *.ttc')])
        if path:
            self.font.set(path)

    def set_default_font(self):
        from PIL import ImageFont
        try:
            path = Path(self.font.get())
            if not path.is_absolute():
                path = self.base / path
            ImageFont.truetype(str(path), 32)
            self.on_default_font(str(path.resolve()))
            self.default_font = str(path.resolve())
            self.info.set('已保存默认标题字体，新封面将自动使用。')
        except (ValueError, OSError) as exc:
            messagebox.showerror('默认字体保存失败', str(exc), parent=self)

    def change_stroke_color(self):
        if self.stroke_width.get().strip() in ('0', '0.0'):
            self.stroke_width.set('8')
        else:
            self.changed()

    def pick_background(self):
        path = filedialog.askopenfilename(parent=self, title='选择游戏原帧', filetypes=[('图片', '*.png *.jpg *.jpeg *.webp')])
        if path:
            self.cover['background']['path'] = portable_path(self.base, path)
            self.changed()

    def add_png(self):
        path = filedialog.askopenfilename(parent=self, title='添加独立 PNG 图层', filetypes=[('透明 PNG', '*.png')])
        if path:
            from PIL import Image
            try:
                self.collect()
                with Image.open(path) as image:
                    if image.format != 'PNG':
                        raise ValueError('请选择 PNG 图片')
                    image.verify()
                self.cover['png_layers'].append({'id': f'png-{time.time_ns()}', 'path': portable_path(self.base, path),
                                                  'x': 960, 'y': 650, 'width': 1200, 'scale': 1})
                self.layer.set(f'PNG {len(self.cover["png_layers"])}')
                self._dirty = True
                self.load()
            except (ValueError, OSError) as exc:
                messagebox.showerror('PNG 无法读取', str(exc), parent=self)

    def remove_png(self):
        index = self.png_index()
        if index is not None:
            try:
                self.collect()
            except ValueError as exc:
                messagebox.showerror('封面参数无效', str(exc), parent=self)
                return
            del self.cover['png_layers'][index]
            self.layer.set('标题')
            self._dirty = True
            self.load()

    def capture(self):
        if self._capturing:
            return
        try:
            seconds = parse_cover_time(self.frame_time.get())
            self.collect()
            if not Path(self.video).is_file():
                raise ValueError('请先在主窗口选择原视频')
        except ValueError as exc:
            messagebox.showerror('无法截取原帧', str(exc), parent=self)
            return
        self._capturing = True
        self.capture_button.configure(state='disabled')
        target_id = self.cover['id']
        self._capture_result = None
        self._capture_error = None

        def worker():
            try:
                self._capture_result = extract_cover_frame(self.video, seconds)
            except Exception as exc:
                self._capture_error = str(exc)
            self._capturing = False

        def poll():
            if self._capturing:
                self.after(100, poll)
                return
            self.capture_button.configure(state='normal')
            if self._capture_error:
                messagebox.showerror('截帧失败', self._capture_error, parent=self)
                return
            try:
                if self.cover['id'] == target_id:
                    self.collect()
                path = self.base / 'cover_frames' / f'frame-{seconds:g}-{time.time_ns()}.png'
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(self._capture_result)
                target = next(c for c in self.covers if c['id'] == target_id)
                target['background']['path'] = portable_path(self.base, path)
                target['frame_time'] = seconds
                self._dirty = True
                if self.cover['id'] == target_id:
                    self.load()
            except (OSError, ValueError) as exc:
                messagebox.showerror('原帧保存失败', str(exc), parent=self)

        threading.Thread(target=worker, daemon=True).start()
        self.after(100, poll)

    def save(self):
        try:
            self.collect()
            if self.preview_path is None and not self.cover.get('background', {}).get('path'):
                raise ValueError('请先截取原视频画面或选择背景图片')
            render_cover(self.cover, self.base, self.default_font, (480, 270))
            if self.preview_path is None:
                self.on_saved(deepcopy(self.cover))
                self._dirty = False
                self.info.set('自定义封面已应用，点击主窗口的“保存草稿”写入剪映。')
                return
            self.expected = save_track_covers(self.preview_path, self.track_id, self.covers,
                                              self.cover['id'], self.default_font, self.expected)
            if self.cover.get('background', {}).get('path'):
                from pipeline.cover_assets import save_finished_cover
                save_finished_cover(self.cover, self.base, self.default_font)
            self._dirty = False
            self.refresh_choices()
            self.on_saved(self.expected)
            self.info.set('已保存封面配置；有原帧的完整方案同时导出 draft_cover.jpg。')
        except (ValueError, OSError) as exc:
            messagebox.showerror('封面保存失败', str(exc), parent=self)

    def export(self):
        try:
            self.collect()
            image = render_cover(self.cover, self.base, self.default_font)
            path = filedialog.asksaveasfilename(parent=self, title='导出封面效果', initialdir=self.base,
                                               defaultextension='.png', filetypes=[('PNG', '*.png')])
            if path:
                sources = [self.cover['background'].get('path', ''), *(p['path'] for p in self.cover['png_layers'])]
                if Path(path).resolve() in [(self.base / p).resolve() for p in sources if p]:
                    raise ValueError('导出文件不能覆盖原帧或独立 PNG 素材')
                image.save(path)
        except (ValueError, OSError) as exc:
            messagebox.showerror('导出失败', str(exc), parent=self)

    def close(self):
        if self._dirty:
            answer = messagebox.askyesnocancel('封面尚未保存', '是否保存当前封面修改？', parent=self)
            if answer is None:
                return
            if answer:
                self.save()
                if self._dirty:
                    return
        self.destroy()
