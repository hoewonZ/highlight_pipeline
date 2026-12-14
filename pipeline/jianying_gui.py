"""独立剪映草稿生成器 GUI。运行：python -m pipeline.jianying_gui"""
from __future__ import annotations

import hashlib
import json
import math
import os
import argparse
import time
import subprocess
import shutil
import threading
from copy import deepcopy
from queue import Empty, Queue
from pathlib import Path, PureWindowsPath
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from pipeline.build_jianying import (
    DEFAULT_FONT_PATH, DEFAULT_LAYOUT_POSITIONS, DEFAULT_SUBTITLE_STYLE, SUBTITLE_LINE_WIDTH,
    apply_local_version, detect_local_draft_version,
    list_effect_details, list_fonts, merge_subtitle_style,
    CLASSIC_SUBTITLE_STYLE, classic_layout_positions, classic_speaker_layouts, resolve_edge_placement,
)
from pipeline.color_swatches import ColorSwatches, OUTLINE_COLORS, TEXT_COLORS
from pipeline.emotion_mapping import emotion_preview_image_names, resolve_expression_directory
from pipeline.player_settings import expression_directory, load_player_settings
from pipeline.player_settings_gui import edit_player_settings

try:
    from PIL import Image, ImageDraw, ImageFont, ImageTk, ImageFilter
except ImportError:  # Pillow is optional; the lists fall back to plain text.
    Image = ImageDraw = ImageFont = ImageTk = ImageFilter = None

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / '.jianying_gui_settings.json'
JY_DIR = Path(r'D:\Program Files\Jianying_Pro\6.0.1.11779')
USER_DRAFTS = Path(r'D:\C盘瘦身搬家目录(勿删改)\软件\剪映\草稿数据\10019\Projects\com.lveditor.draft')


FONT_SIZES = ('6', '8', '9', '10', '11', '12', '14', '15', '16', '18', '20',
              '22', '24', '26', '28', '32', '36', '40', '48', '56', '64', '72')

# Jianying's system fonts that actually contain CJK glyphs. Other fonts show
# tofu boxes in the Chinese sample; that is the real font behaviour.
CJK_FONT_STEMS = {'zh-hans', 'zh-hant', 'ja', 'ko'}

PREVIEW_TEXT = '你好世界 Aa 123'
INLINE_PREVIEW_SIZE = (236, 34)
EFFECT_SWATCH_SIZE = (72, 36)


def generation_error_guidance(error):
    """Turn exporter/library failures into a diagnosis followed by concrete actions."""
    detail = str(error)
    known = {
        'Select exactly one preview track': '尚未选定一条有效的预览轨。\n请在“草稿使用预览”中选择轨道，再点击“生成预览”。',
        'Preview must contain scenes and player dialogue': '所选预览缺少场景或玩家对白。\n请回到网页，为这条预览轨加入场景和玩家对白，保存后重新生成。',
        'Clip outside draft timeline': '有片段超出了主视频的时长。\n请确认“主视频素材”和预览文件属于同一份录像，再到网页把越界片段移回视频范围，保存后重新生成。',
        'Invalid frame-aligned clip': '有片段的起止时间无法对齐视频帧。\n请在网页稍微扩大该片段的范围，保存预览轨后重新生成。',
        'Invalid timestamp': '片段时间无效。\n请在网页检查起止时间，确保开始时间不小于 0、结束时间晚于开始时间，保存后重新生成。',
        'Invalid draft fps or duration': '无法读取视频的有效帧率或时长。\n请重新选择可正常播放的主视频，再点击“生成预览”。',
        'Expected one main video track': '草稿模板的轨道结构不符合要求。\n请使用生成器新建的项目重新生成；导入的模板需要一条主视频轨、两条头像轨和一条字幕轨。',
        'Each template track must contain exactly one segment': '草稿模板的轨道里有多个片段。\n请使用生成器新建的项目重新生成，或为每条模板轨只保留一个片段。',
        'Main template must span': '主视频模板包含变速、倒放、关键帧，或没有覆盖完整视频。\n请使用生成器新建的项目重新生成，或将模板主视频恢复为完整时长、正常速度。',
        'This exporter requires one uniform template text style': '模板字幕中混用了多套文字样式。\n请将模板字幕统一为一种字体和字号，或使用生成器新建的项目重新生成。',
        'Animated template keyframes': '模板的头像或字幕带有尚不支持的关键帧动画。\n请移除这些动画，或使用生成器新建的项目重新生成。',
        'Missing dialogue text': '预览里有一条对白没有文字。\n请在网页补全该对白文字，或删除空白对白；保存预览轨后重新生成。',
    }
    for prefix, instructions in known.items():
        if detail.startswith(prefix):
            return instructions
    if isinstance(error, FileNotFoundError):
        path = error.filename or detail
        return f'找不到生成所需的文件：\n{path}\n\n请检查主视频、预览文件和表情文件夹是否被移动或删除，重新选择有效路径后再生成。'
    if any('\u4e00' <= char <= '\u9fff' for char in detail):
        return detail
    return ('生成过程中遇到无法自动判断的错误。\n请确认主视频可以播放、预览轨已保存、表情文件夹可以访问，再重新生成。'
            '\n如果仍然失败，请复制下方技术信息反馈。\n\n技术信息：\n' + detail)


def _pil_font(path, px):
    """Load a real TTF so the preview shows the exact Jianying glyph shapes."""
    if ImageFont is None:
        return None
    try:
        return ImageFont.truetype(str(path), max(1, int(px)))
    except (OSError, TypeError, ValueError):
        return ImageFont.load_default()


def _wrap_preview_text(text, font, width):
    """Wrap by measured glyph width, preserving existing line breaks."""
    lines = []
    for paragraph in text.split('\n'):
        line = ''
        for char in paragraph:
            if line and font.getlength(line + char) > width:
                lines.append(line)
                line = char
            else:
                line += char
        lines.append(line)
    return '\n'.join(lines)


def make_font_swatch(path, size=(240, 44), px=20):
    """Render Chinese + Latin sample glyphs with the actual font file."""
    img = Image.new('RGB', size, '#1b2029')
    ImageDraw.Draw(img).text((8, max(2, (size[1] - px) // 2 - 2)), PREVIEW_TEXT,
                             font=_pil_font(path, px), fill='#f1f5f9')
    return img


def make_inline_preview(font_path, size, color, has_effect=False,
                        box=INLINE_PREVIEW_SIZE, *, stroke_color='', stroke_width=''):
    """Compact live swatch: real font, real size, real colour, one sample line."""
    if Image is None or ImageDraw is None:
        return None
    w, h = box
    img = Image.new('RGB', (w, h), '#1b2029')
    draw = ImageDraw.Draw(img)
    try:
        px = max(10, min(30, round(9 + float(size) * 0.38)))
    except (TypeError, ValueError):
        px = 15

    def bbox(pixel):
        font = _pil_font(font_path, pixel)
        try:
            bounds = draw.textbbox((0, 0), PREVIEW_TEXT, font=font)
        except (AttributeError, TypeError):
            width, height = draw.textsize(PREVIEW_TEXT, font=font)
            bounds = (0, 0, width, height)
        return font, bounds

    font, bounds = bbox(px)
    while px > 9 and bounds[2] - bounds[0] > w - 24:
        px -= 1
        font, bounds = bbox(px)
    tw, th = bounds[2] - bounds[0], bounds[3] - bounds[1]
    x, y = (w - tw) // 2 - bounds[0], (h - th) // 2 - bounds[1]
    raw = str(color or '').strip()
    fill = '#FFFFFF'
    if len(raw) == 7 and raw.startswith('#'):
        try:
            int(raw[1:], 16)
            fill = raw.upper()
        except ValueError:
            pass
    if stroke_color or stroke_width != '':
        width = float(stroke_width or 40)
        draw.text((x, y), PREVIEW_TEXT, font=font, fill=fill,
                  stroke_width=max(1, round(px * width / 1000)) if width else 0,
                  stroke_fill=stroke_color or '#19120E')
    elif has_effect:  # Jianying renders the real effect; outline is only a hint.
        draw.text((x + 1, y + 1), PREVIEW_TEXT, font=font, fill='#0b0f16')
        draw.text((x, y), PREVIEW_TEXT, font=font, fill=fill,
                  stroke_width=1, stroke_fill='#0b0f16')
    else:
        draw.text((x, y), PREVIEW_TEXT, font=font, fill=fill)
    return img


def _bind_preview_tooltip(label):
    """One-line hint, only on hover; keeps the control row compact."""
    state = {'win': None}

    def show(_e):
        if state['win'] is not None:
            return
        win = tk.Toplevel(label)
        win.wm_overrideredirect(True)
        win.wm_attributes('-topmost', True)
        tk.Label(win, text='预览显示基础字体、字号和颜色；花字由剪映渲染，可能覆盖基础填色或描边。',
                 bg='#f8fafc', fg='#475569', relief='solid', bd=1,
                 font=('Microsoft YaHei', 9)).pack(padx=6, pady=4)
        win.update_idletasks()
        win.wm_geometry(f'+{label.winfo_rootx()}+'
                        f'{label.winfo_rooty() + label.winfo_height() + 4}')
        state['win'] = win

    def hide(_e):
        if state['win'] is not None:
            state['win'].destroy()
            state['win'] = None

    label.bind('<Enter>', show)
    label.bind('<Leave>', hide)


def effect_preview_kind(detail):
    """Honest provenance label for each effect thumbnail."""
    if not detail or not detail.get('id'):
        return '纯文字'
    cover = detail.get('cover')
    if not cover:
        return '特征示意'
    return '官方封面' if Path(cover).name == 'cover_icon.png' else '贴图素材'


def make_effect_swatch(detail, font_path=None, color='#FFFFFF',
                       box=EFFECT_SWATCH_SIZE):
    """Official cover when available, otherwise a feature-based sketch."""
    if Image is None or ImageDraw is None:
        return None
    w, h = box
    cover = (detail or {}).get('cover')
    if cover:
        try:
            src = Image.open(cover).convert('RGBA')
            src.thumbnail((w - 4, h - 4))
            bg = Image.new('RGBA', (w, h), '#1b2029')
            bg.alpha_composite(src, ((w - src.width) // 2, (h - src.height) // 2))
            return bg.convert('RGB')
        except (OSError, ValueError):
            pass
    img = Image.new('RGB', (w, h), '#1b2029')
    draw = ImageDraw.Draw(img)
    features = set((detail or {}).get('features') or [])
    text = '花字'
    font = _pil_font(font_path or DEFAULT_FONT_PATH, 22)
    try:
        bounds = draw.textbbox((0, 0), text, font=font)
    except (AttributeError, TypeError):
        tw, th = draw.textsize(text, font=font)
        bounds = (0, 0, tw, th)
    tw, th = bounds[2] - bounds[0], bounds[3] - bounds[1]
    x, y = (w - tw) // 2 - bounds[0], (h - th) // 2 - bounds[1]
    raw = str(color or '').strip()
    fill = '#FFFFFF'
    if len(raw) == 7 and raw.startswith('#'):
        try:
            int(raw[1:], 16)
            fill = raw.upper()
        except ValueError:
            pass
    if '发光' in features and ImageFilter is not None:
        glow = Image.new('RGB', (w, h), '#1b2029')
        ImageDraw.Draw(glow).text((x, y), text, font=font, fill='#ffd76a')
        img = Image.blend(img, glow.filter(ImageFilter.GaussianBlur(3)), 0.55)
        draw = ImageDraw.Draw(img)
    if '序列帧' in features:
        for dx, shade in ((-4, '#7c3aed'), (4, '#22d3ee')):
            draw.text((x + dx, y), text, font=font, fill=shade)
    if '阴影' in features:
        draw.text((x + 2, y + 2), text, font=font, fill='#0b0f16')
    if '渐变' in features:
        mask = Image.new('L', (w, h), 0)
        ImageDraw.Draw(mask).text((x, y), text, font=font, fill=255,
                                  stroke_width=1 if '描边' in features else 0,
                                  stroke_fill=255)
        grad = Image.new('RGB', (w, h))
        gd = ImageDraw.Draw(grad)
        for col in range(w):
            t = col / max(1, w - 1)
            gd.line((col, 0, col, h),
                    fill=(int(250 - 20 * t), int(110 + 145 * t), int(40 + 215 * t)))
        img.paste(grad, (0, 0), mask)
    else:
        draw.text((x, y), text, font=font, fill=fill,
                  stroke_width=1 if '描边' in features else 0,
                  stroke_fill='#0b0f16')
    if '贴图' in features:
        draw.ellipse((w - 15, 4, w - 5, 14), fill='#f472b6')
    return img




def ensure_jianying_closed():
    """The editor caches its project index and overwrites external updates."""
    if os.name != 'nt':
        return
    result = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq JianyingPro.exe', '/FO', 'CSV', '/NH'],
                            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode != 0:
        raise RuntimeError('无法检查剪映运行状态，请稍后重试。')
    if b'jianyingpro.exe' in result.stdout.lower():
        raise RuntimeError('请先完全退出剪映，再新建或保存草稿。剪映运行时会缓存草稿登记，可能覆盖修改并产生重复项目。')


def same_draft_folder(entry, folder):
    """Match Windows junction aliases as the same physical project."""
    if not isinstance(entry, dict):
        return False
    raw = entry.get('draft_fold_path')
    if not raw:
        return False
    try:
        return os.path.normcase(str(Path(raw).resolve())) == os.path.normcase(str(Path(folder).resolve()))
    except (OSError, ValueError):
        return False


class _DropDown:
    """Small override-redirect panel anchored beneath a button."""

    def __init__(self, app, button):
        self.app, self.button = app, button
        self.win = None
        self._click_id = None

    def toggle(self):
        if self.win is not None and self.win.winfo_exists():
            self.close()
        else:
            self.open()

    def _place(self, win):
        win.update_idletasks()
        b = self.button
        x, y = b.winfo_rootx(), b.winfo_rooty() + b.winfo_height() + 2
        w, h = win.winfo_width(), win.winfo_height()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        if x + w > sw:
            x = max(0, sw - w - 8)
        if y + h > sh:
            y = max(0, b.winfo_rooty() - h - 2)
        win.wm_geometry(f'+{x}+{y}')
        win.bind('<Escape>', lambda _e: self.close())
        self._click_id = self.app.root.bind('<Button-1>', self._global_click, add='+')

    def _global_click(self, event):
        widget, button = str(event.widget), str(self.button)
        if widget == button or widget.startswith(button + '.'):
            return
        self.close()

    def close(self):
        win = self.win
        if win is not None and win.winfo_exists():
            win.destroy()
        self.win = None
        if self._click_id:
            try:
                self.app.root.unbind('<Button-1>', self._click_id)
            except tk.TclError:
                pass
            self._click_id = None


class FontDropDown(_DropDown):
    """Font list where every row is rendered with that font's own glyphs."""
    ITEM_H, VISIBLE, WIDTH = 46, 8, 380

    def open(self):
        win = tk.Toplevel(self.app.root)
        self.win = win
        win.wm_overrideredirect(True)
        win.wm_attributes('-topmost', True)
        outer = ttk.Frame(win, padding=4, relief='solid', borderwidth=1)
        outer.pack(fill='both', expand=True)
        ttk.Label(outer, text='每款字体按自身字形渲染「你好世界 Aa 123」',
                  foreground='#64748b').pack(anchor='w', pady=(0, 4))
        body = ttk.Frame(outer)
        body.pack(fill='both', expand=True)
        canvas = tk.Canvas(body, width=self.WIDTH, height=self.VISIBLE * self.ITEM_H,
                           bg='#171b22', highlightthickness=0)
        canvas.pack(side='left')
        self.canvas = canvas
        scroll = ttk.Scrollbar(body, orient='vertical', command=canvas.yview)
        scroll.pack(side='right', fill='y')
        canvas.configure(yscrollcommand=scroll.set)
        items = self.app.font_options
        selected = self.app.style_font.get()
        self._photos = []
        for i, (label, path) in enumerate(items):
            y = i * self.ITEM_H
            bg = '#25344d' if label == selected else '#171b22'
            canvas.create_rectangle(2, y + 2, self.WIDTH - 2, y + self.ITEM_H - 2,
                                    fill=bg, outline='#334155')
            if Image is not None and ImageTk is not None:
                photo = ImageTk.PhotoImage(make_font_swatch(path, size=(210, 34), px=17))
                self._photos.append(photo)
                canvas.create_image(8, y + 6, anchor='nw', image=photo)
            else:
                canvas.create_text(10, y + 14, text='你好世界 Aa 123', anchor='nw',
                                   fill='#e2e8f0', font=('Microsoft YaHei', 9))
            canvas.create_text(226, y + 7, text=label, anchor='nw', fill='#e2e8f0',
                               font=('Microsoft YaHei', 9, 'bold'))
            filename = Path(path).name
            if len(filename) > 24:
                filename = filename[:22] + '…'
            sub = filename + ('' if Path(path).stem in CJK_FONT_STEMS
                              else '  · 不含中文字形')
            if len(sub) > 30:
                sub = sub[:29] + '…'
            canvas.create_text(226, y + 25, text=sub, anchor='nw', fill='#94a3b8',
                               font=('Microsoft YaHei', 8))
        canvas.configure(scrollregion=(0, 0, self.WIDTH, len(items) * self.ITEM_H + 4))
        canvas.bind('<Button-1>', self._pick)
        canvas.bind('<MouseWheel>',
                    lambda e: canvas.yview_scroll(-1 if e.delta > 0 else 1, 'units'))
        idx = next((i for i, (label, _) in enumerate(items) if label == selected), 0)
        canvas.yview_moveto(max(0, (idx - 1) * self.ITEM_H)
                            / max(1, len(items) * self.ITEM_H))
        self._place(win)

    def _pick(self, event):
        canvas = event.widget
        idx = int(canvas.canvasy(event.y) // self.ITEM_H)
        items = self.app.font_options
        if 0 <= idx < len(items):
            self.app.style_font.set(items[idx][0])
            self.app._on_style_changed('字体')
            self.close()


class EffectDropDown(_DropDown):
    """Effect list with a thumbnail on every row."""
    ITEM_H, VISIBLE, WIDTH = 46, 8, 420

    def _item_list(self):
        plain = {'id': '', 'label': '无（纯文字）', 'features': [],
                 'cover': None, 'path': ''}
        return [plain] + list(self.app.effect_options)

    def open(self):
        win = tk.Toplevel(self.app.root)
        self.win = win
        win.wm_overrideredirect(True)
        win.wm_attributes('-topmost', True)
        outer = ttk.Frame(win, padding=4, relief='solid', borderwidth=1)
        outer.pack(fill='both', expand=True)
        ttk.Label(outer, text='官方封面为剪映原图；其余为特征示意（花字由剪映引擎渲染）',
                  foreground='#64748b').pack(anchor='w', pady=(0, 4))
        body = ttk.Frame(outer)
        body.pack(fill='both', expand=True)
        canvas = tk.Canvas(body, width=self.WIDTH, height=self.VISIBLE * self.ITEM_H,
                           bg='#171b22', highlightthickness=0)
        canvas.pack(side='left')
        self.canvas = canvas
        scroll = ttk.Scrollbar(body, orient='vertical', command=canvas.yview)
        scroll.pack(side='right', fill='y')
        canvas.configure(yscrollcommand=scroll.set)
        self.items = self._item_list()
        selected = self.app.style_effect.get()
        self._photos = []
        font_path = self.app.font_by_label.get(self.app.style_font.get(),
                                               DEFAULT_FONT_PATH)
        color = self.app.style_color.get()
        for i, detail in enumerate(self.items):
            y = i * self.ITEM_H
            label = detail['label']
            bg = '#25344d' if label == selected else '#171b22'
            canvas.create_rectangle(2, y + 2, self.WIDTH - 2, y + self.ITEM_H - 2,
                                    fill=bg, outline='#334155')
            swatch = make_effect_swatch(detail if detail.get('id') else None,
                                        font_path, color)
            if swatch is not None and ImageTk is not None:
                photo = ImageTk.PhotoImage(swatch)
                self._photos.append(photo)
                canvas.create_image(8, y + 5, anchor='nw', image=photo)
            else:
                canvas.create_text(12, y + 14, text='花字', anchor='nw',
                                   fill='#e2e8f0', font=('Microsoft YaHei', 9))
            short = label if len(label) <= 30 else label[:29] + '…'
            canvas.create_text(90, y + 7, text=short, anchor='nw', fill='#e2e8f0',
                               font=('Microsoft YaHei', 9, 'bold'))
            sub = effect_preview_kind(detail if detail.get('id') else None)
            if detail.get('id'):
                sub += f"  ·  id {detail['id'][-8:]}"
            if detail.get('features'):
                sub += '  ·  ' + '/'.join(detail['features'])
            canvas.create_text(90, y + 25, text=sub, anchor='nw', fill='#94a3b8',
                               font=('Microsoft YaHei', 8))
        canvas.configure(scrollregion=(0, 0, self.WIDTH,
                                       len(self.items) * self.ITEM_H + 4))
        canvas.bind('<Button-1>', self._pick)
        canvas.bind('<MouseWheel>',
                    lambda e: canvas.yview_scroll(-1 if e.delta > 0 else 1, 'units'))
        idx = next((i for i, d in enumerate(self.items) if d['label'] == selected), 0)
        canvas.yview_moveto(max(0, (idx - 1) * self.ITEM_H)
                            / max(1, len(self.items) * self.ITEM_H))
        self._place(win)

    def _pick(self, event):
        canvas = event.widget
        idx = int(canvas.canvasy(event.y) // self.ITEM_H)
        if 0 <= idx < len(self.items):
            self.app.style_effect.set(self.items[idx]['label'])
            self.app._on_style_changed('样式')
            self.close()


class DraftGenerator:
    def __init__(self, root, workspace=None, video=None):
        self.root = root
        root.title('导出剪映草稿')
        width = min(1180, root.winfo_screenwidth() - 48)
        height = min(940, root.winfo_screenheight() - 100)
        root.geometry(f'{width}x{height}')
        root.minsize(760, 520)
        self.workspace = Path(workspace).resolve() if workspace else ROOT
        self.workspace_config = self.workspace / 'jianying_config.json'
        try:
            local_settings = json.loads(self.workspace_config.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            local_settings = {}
        self.local_settings = local_settings
        try:
            settings = json.loads(SETTINGS.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            settings = {}
        from pipeline.draft_export import default_settings
        defaults = default_settings(settings)
        self.draft = tk.StringVar(value=local_settings.get('draft_root', defaults['draft_root']))
        self.install = tk.StringVar(value=local_settings.get('install', defaults['install']))
        self.fps = tk.StringVar(value=str(local_settings.get('fps', defaults['fps'])))
        self.player_profile_id = tk.StringVar(value=str(local_settings.get('player_profile_id', '')))
        self.player_profile_label = tk.StringVar()
        self.profile_options = {}
        self.saving = False
        self.saved_output = None
        self.pending_snapshot = None
        self.target_path_text = tk.StringVar()
        self._applying_defaults = False
        saved_covers = local_settings.get('track_cover_options')
        self.track_cover_options = saved_covers if isinstance(saved_covers, dict) else {}
        candidate = self.workspace / 'preview_tracks.json'
        self.preview = tk.StringVar(value=str(candidate) if candidate.is_file() else '')
        self.preview_track_id = str(local_settings.get('preview_track_id', ''))
        self.preview_track_options = {}
        self.preview_track_var = tk.StringVar()
        self.preview_track_box = None
        self.video = tk.StringVar(value=str(Path(video).resolve()) if video else local_settings.get('video', ''))
        self.game_volume = tk.StringVar(value=str(local_settings.get('game_volume', 50)))
        self.mic_volume = tk.StringVar(value=str(local_settings.get('mic_volume', 130)))
        self.use_default_audio = tk.BooleanVar(value=local_settings.get('use_default_audio', False))
        self.cut_dialogue_audio = tk.BooleanVar(value=local_settings.get('cut_dialogue_audio', True))
        self.audio_pre_ms = tk.StringVar(value=str(local_settings.get('audio_pre_ms', 100)))
        self.audio_post_ms = tk.StringVar(value=str(local_settings.get('audio_post_ms', 100)))
        self.classic_layout = tk.BooleanVar(value=local_settings.get('classic_layout', True))
        self.classic_swap_avatars = tk.BooleanVar(value=local_settings.get('classic_swap_avatars', False))
        self.hide_low_volume = tk.BooleanVar(value=local_settings.get('hide_low_volume', False))
        self.low_volume_threshold = tk.StringVar(value=str(local_settings.get('low_volume_threshold', -45)))
        self.cover_image = tk.StringVar(value=local_settings.get('cover_image', ''))
        self.cover_time = tk.StringVar(value=local_settings.get('cover_time', '0'))
        self.cover_mode = tk.StringVar(value=local_settings.get('cover_mode', 'auto'))
        saved_custom_cover = local_settings.get('custom_cover')
        self.custom_cover = saved_custom_cover if isinstance(saved_custom_cover, dict) else None
        self.cover_default_font = settings.get('cover_default_font', DEFAULT_FONT_PATH)
        self._cover_editors = {}
        self._capturing_cover = False
        self._cover_request_id = 0
        self._cover_photo = None
        self.audio_streams = []
        self.audio_stream_options = {}
        self.audio_stream_error = ''
        saved_audio_sources = local_settings.get('audio_sources')
        self.audio_sources = dict(saved_audio_sources) if isinstance(saved_audio_sources, dict) else {}
        saved_manual_sources = local_settings.get('manual_audio_sources')
        self.manual_audio_sources = {path for path in saved_manual_sources if isinstance(path, str)} if isinstance(
            saved_manual_sources, list) else set()
        self.phase3_audio_streams = ()
        self.follow_phase3_audio = tk.BooleanVar(value=True)
        self.audio_source_status = tk.StringVar()
        self.generating = False
        self._generation_settings_changed = False
        self.generate_button = None
        initial_project_name = local_settings.get('project_name', Path(video).stem if video else '')
        self.project_name_base = local_settings.get('project_name_base', initial_project_name)
        self.project_track_suffix = local_settings.get('project_track_suffix', '')
        self._updating_project_name = False
        self.name = tk.StringVar(value=initial_project_name)
        self.name.trace_add('write', self._project_name_edited)
        self.cut = tk.BooleanVar(value=local_settings.get('cut_outside', True))
        self.status = tk.StringVar(value='选择草稿文件夹和预览 JSON，然后验证并解析。')
        self.people = []
        self.person_dirs = {}
        self.inherited_person_dirs = {}
        self.inherited_companion_dirs = {}
        self.companion_dirs = {}
        self.person_selected = {}
        self.person_positions = {}
        self.person_layout_vars = {}
        self.person_side_boxes = {}
        self.avatar_position_checks = {}
        self.classic_side_vars = {}
        self.text_slot_boxes = []
        self.layout_positions = json.loads(json.dumps(DEFAULT_LAYOUT_POSITIONS))
        self.layout_fields = {}
        self.active_layout = tk.StringVar(value='gif_left')
        self.drag_item = None
        self.preview_person = tk.StringVar()
        self.person_labels = {}
        version = str(local_settings.get('target_version', defaults['target_version']))
        self.target_version = tk.StringVar(value='auto' if version == '6.0.1' else version)
        self.style_scope = tk.StringVar(value='通用字幕')
        self.person_styles = local_settings.get('person_styles', {})
        self._gif_cache = {}
        self._gif_frame = 0
        self._animation_job = None
        self._layout_photos = []
        self._layout_bounds = {}
        self.custom_text_index = 0
        self.font_options = list_fonts(Path(self.install.get()).expanduser())
        self.effect_options = list_effect_details()
        self.subtitle_style = json.loads(json.dumps(DEFAULT_SUBTITLE_STYLE))
        self.subtitle_style.update(local_settings.get('subtitle_style', {}))
        self.font_dropdown = None
        self.template = self.preview_data = self.pending = None
        self.pending_report = None
        self._ui()
        self._reload_profile_options()
        self._update_target_path()
        for field in (self.name, self.draft):
            field.trace_add('write', self._update_target_path)
        self.cover_default_font = defaults['cover_default_font']
        self._refresh_cover_preview()
        self.layout_positions.update(local_settings.get('layout_positions', {}))
        self._refresh_layout_choices()
        if self.active_layout.get() not in self.layout_positions:
            self.active_layout.set(next(iter(self.layout_positions)))
        self.custom_text_index = max((int(k.rsplit('_', 1)[-1]) for k in self.layout_positions
                                      if k.startswith('text_custom_')), default=0)
        self._load_layout_fields()
        self._load_style_fields()
        self.video.trace_add('write', self._refresh_audio_streams)
        if self.video.get():
            self.video_box['values'] = [self.video.get()]
            self._refresh_audio_streams()
        if self.preview.get():
            try: self.parse_preview()
            except Exception as exc: self.status.set(f'已回填预览路径，但自动解析失败：{exc}')
        if video and self.workspace.is_dir() and not self.workspace_config.exists():
            try: self.save_workspace_config()
            except OSError as exc: self.status.set(f'无法创建工作区配置：{exc}')
        self.root.protocol('WM_DELETE_WINDOW', self.close)

    def _path_row(self, parent, row, label, variable, choose, command, button='浏览…'):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky='w', padx=6, pady=5)
        ttk.Entry(parent, textvariable=variable).grid(row=row, column=1, sticky='ew', padx=6, pady=5)
        ttk.Button(parent, text=button, command=command).grid(row=row, column=2, padx=6, pady=5)

    def _pick_cover(self):
        path = filedialog.askopenfilename(title='选择封面图片', filetypes=[
            ('图片', '*.png *.jpg *.jpeg *.webp *.bmp'), ('所有文件', '*.*')])
        if not path:
            return
        try:
            from pipeline.jianying_cover import prepare_cover
            prepare_cover(path, (self.template or {}).get('canvas_config', {}))
        except Exception as exc:
            messagebox.showerror('封面读取失败', str(exc))
            return
        self.cover_image.set(str(Path(path).resolve()))
        self.cover_mode.set('image')
        self._cover_request_id += 1
        self.save_workspace_config()
        self._refresh_cover_preview()

    def _keep_cover(self):
        self._cover_request_id += 1
        self.cover_image.set('')
        self.cover_mode.set('original')
        self.save_workspace_config()
        self._refresh_cover_preview()

    def _capture_cover(self):
        if self._capturing_cover:
            return
        from pipeline.jianying_cover import parse_cover_time
        try:
            video = Path(self.video.get().strip()).resolve()
            if not video.is_file():
                raise FileNotFoundError('请先选择存在的主视频素材')
            seconds = parse_cover_time(self.cover_time.get())
        except (OSError, ValueError) as exc:
            messagebox.showerror('无法截取封面', str(exc))
            return
        self._capturing_cover = True
        self._cover_request_id += 1
        request_id = self._cover_request_id
        self.capture_cover_button.configure(state='disabled')
        self.status.set(f'正在截取原视频 {seconds:g} 秒处的封面…')

        def worker():
            from pipeline.jianying_cover import extract_cover_frame
            try:
                frame, error = extract_cover_frame(video, seconds), None
            except Exception as exc:
                frame, error = None, exc
            try:
                self.root.after(0, lambda: self._finish_cover_capture(video, seconds, frame, error, request_id))
            except (tk.TclError, RuntimeError):
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _finish_cover_capture(self, video, seconds, frame, error, request_id):
        self._capturing_cover = False
        self.capture_cover_button.configure(state='normal')
        if request_id != self._cover_request_id:
            return
        if error is not None:
            self.status.set('封面截帧失败，原封面选择已保留。')
            messagebox.showerror('封面截帧失败', str(error))
            return
        if Path(self.video.get().strip()).resolve() != video:
            self.status.set('主视频已切换，请从当前视频重新截取封面。')
            return
        try:
            cache = self.workspace / 'tmp' / 'covers'
            cache.mkdir(parents=True, exist_ok=True)
            path = cache / f'frame-{time.time_ns()}.png'
            path.write_bytes(frame)
            self.cover_image.set(str(path.resolve()))
            self.cover_mode.set('image')
            self.cover_time.set(f'{seconds:g}')
            self.save_workspace_config()
            self._refresh_cover_preview()
            self.status.set(f'已截取原视频 {seconds:g} 秒处的画面，可编辑自定义封面的 PNG 和文字。')
        except OSError as exc:
            messagebox.showerror('封面缓存失败', str(exc))

    def _selected_cover(self):
        if self.cover_mode.get() == 'custom':
            return self.custom_cover
        if self.cover_mode.get() not in ('auto', 'layered') or not self.preview.get() or not self.preview_track_id:
            return None
        from pipeline.cover_assets import load_track_covers
        binding, covers = load_track_covers(self.preview.get(), self.preview_track_id)
        return next((c for c in covers if c['id'] == binding.get('selected_id')
                     and c.get('background', {}).get('path')), None)

    def _cover_asset_base(self):
        if self.cover_mode.get() == 'custom':
            return self.workspace
        return Path(self.preview.get()).parent

    def _use_preview_cover(self):
        self._cover_request_id += 1
        self.cover_mode.set('layered')
        self.cover_image.set('')
        self.save_workspace_config()
        self._refresh_cover_preview()

    def _save_cover_default_font(self, path):
        settings = json.loads(SETTINGS.read_text(encoding='utf-8')) if SETTINGS.exists() else {}
        settings['cover_default_font'] = path
        SETTINGS.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        self.cover_default_font = path
        self._refresh_cover_preview()

    def _edit_preview_cover(self):
        try:
            from pipeline.cover_assets import load_track_covers
            from pipeline.cover_editor import CoverEditor
            path = Path(self.preview.get()).resolve()
            track_id = self.preview_track_id
            key = (str(path), track_id)
            existing = self._cover_editors.get(key)
            if existing is not None and existing.winfo_exists():
                existing.lift()
                return
            binding, _ = load_track_covers(path, track_id)

            def saved(_binding):
                if str(Path(self.preview.get()).resolve()) == str(path) and self.preview_track_id == track_id:
                    self._use_preview_cover()
                    self.preview_data = json.loads(path.read_text(encoding='utf-8-sig'))
                    self.status.set('此预览的分层封面已保存；保存草稿时将应用当前叠加效果。')

            self._cover_editors[key] = CoverEditor(self.root, path, track_id, binding,
                                                  self.video.get(), self.cover_default_font,
                                                  saved, self._save_cover_default_font)
        except (OSError, ValueError) as exc:
            messagebox.showerror('封面配置无法打开', f'请先选择并解析预览 JSON。\n{exc}')

    def _edit_custom_cover(self):
        from copy import deepcopy

        key = ('custom',)
        existing = self._cover_editors.get(key)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        try:
            from pipeline.cover_assets import new_cover, portable_path
            from pipeline.cover_editor import CoverEditor
            from pipeline.jianying_cover import parse_cover_time

            cover = deepcopy(self.custom_cover) if self.custom_cover else new_cover()
            path = self.cover_image.get().strip() if self.cover_mode.get() == 'image' else ''
            if path:
                cover['background']['path'] = portable_path(self.workspace, path)
            if path or self.custom_cover is None:
                cover['frame_time'] = parse_cover_time(self.cover_time.get())

            request_id = self._cover_request_id
            video = self.video.get().strip()

            def apply_custom_cover(edited):
                nonlocal request_id
                if self._capturing_cover or self._cover_request_id != request_id or self.video.get().strip() != video:
                    raise ValueError('主窗口的封面或主视频已切换，请关闭后重新打开自定义封面。')
                original = self.custom_cover, self.cover_image.get(), self.cover_mode.get(), self.cover_time.get()
                self.custom_cover = edited
                self.cover_image.set('')
                self.cover_mode.set('custom')
                self.cover_time.set(f'{edited["frame_time"]:g}')
                try:
                    self.save_workspace_config()
                except OSError:
                    self.custom_cover, image, mode, time_value = original
                    self.cover_image.set(image)
                    self.cover_mode.set(mode)
                    self.cover_time.set(time_value)
                    raise
                self._cover_request_id += 1
                request_id = self._cover_request_id
                self._refresh_cover_preview()
                self.status.set('自定义封面已应用，保存草稿时会写入当前 PNG 和文字。')

            self._cover_editors[key] = CoverEditor(self.root, None, None, {}, video, self.cover_default_font,
                                                 apply_custom_cover, self._save_cover_default_font,
                                                 custom_base=self.workspace, custom_cover=cover)
        except (ImportError, OSError, ValueError) as exc:
            messagebox.showerror('自定义封面无法打开', str(exc))

    def _refresh_cover_preview(self):
        from io import BytesIO
        from pipeline.jianying_cover import prepare_cover
        mode = self.cover_mode.get()
        try:
            cover = self._selected_cover()
            if cover is not None:
                from pipeline.cover_assets import render_cover
                image = render_cover(cover, self._cover_asset_base(), self.cover_default_font, (200, 113))
                self._cover_photo = ImageTk.PhotoImage(image)
                self.cover_preview.configure(image=self._cover_photo, text='')
                heading = (cover['title'] or '自定义封面' if self.cover_mode.get() == 'custom'
                           else cover['title'])
                self.cover_caption.set(f'{heading}\n原帧：{cover.get("frame_time", 0):g} 秒 · '
                                       f'{len(cover.get("png_layers", []))} 个 PNG 图层')
                return
        except (OSError, ValueError) as exc:
            self._cover_photo = None
            self.cover_preview.configure(image='', text='分层封面读取失败')
            self.cover_caption.set(str(exc))
            return
        if mode in ('auto', 'layered'):
            self._cover_photo = None
            self.cover_preview.configure(image='', text='此预览暂无专属封面')
            self.cover_caption.set('保存草稿时使用当前剪辑的首帧。可编辑预览封面或导入图片。')
            return
        path = self.cover_image.get().strip() if mode == 'image' else ''
        if not path:
            try:
                folder = self.project_path()
                path = (self.template or {}).get('static_cover_image_path') or str(folder / 'draft_cover.jpg')
                if not Path(path).is_absolute():
                    path = str(folder / path)
            except (OSError, ValueError):
                path = ''
        self._cover_photo = None
        self.cover_preview.configure(image='', text='沿用草稿原封面')
        self.cover_caption.set('自定义图片（完整保留，空白补黑）' if mode == 'image' else '沿用草稿原封面')
        if Image is None or ImageTk is None:
            self.cover_preview.configure(text='安装 Pillow 后可预览封面')
            return
        try:
            data = prepare_cover(path, (self.template or {}).get('canvas_config', {}))
            with Image.open(BytesIO(data)) as image:
                image.thumbnail((200, 130))
                self._cover_photo = ImageTk.PhotoImage(image)
            self.cover_preview.configure(image=self._cover_photo, text='')
        except (OSError, ValueError):
            self.cover_preview.configure(text='封面图片不可用' if path else '草稿暂无封面图片')

    # --- global subtitle style -------------------------------------------
    def _style_person(self):
        return self.person_labels.get(self.style_scope.get())

    def _edited_style(self):
        if self.classic_layout.get():
            return CLASSIC_SUBTITLE_STYLE
        return self.person_styles.get(self._style_person(), self.subtitle_style)

    def _effective_speaker_layouts(self):
        layouts = {p: {k: v.get() for k, v in cfg.items()}
                   for p, cfg in self.person_layout_vars.items()}
        if self.classic_layout.get():
            selected = {p for p, flag in self.person_selected.items() if flag.get()}
            return classic_speaker_layouts(layouts, selected, swap=self.classic_swap_avatars.get())
        return layouts

    def _effective_layout_positions(self):
        if not self.classic_layout.get():
            return self.layout_positions
        return classic_layout_positions(self.layout_positions, self._effective_speaker_layouts())

    def _sync_classic_side_controls(self):
        classic = self.classic_layout.get()
        layouts = self._effective_speaker_layouts()
        players = [p for p, flag in self.person_selected.items() if flag.get()
                   and (p.startswith('player:') or p.startswith('unassigned:player'))]
        self.classic_swap_check.configure(state='normal' if classic and len(players)>1 else 'disabled')
        for check in self.avatar_position_checks.values():
            if classic:
                check.pack(side='left', padx=(6, 0))
            else:
                check.pack_forget()
        for person, box in self.person_side_boxes.items():
            if classic:
                self.classic_side_vars[person].set(layouts[person]['gif_slot'])
                box.configure(textvariable=self.classic_side_vars[person], state='disabled')
            else:
                box.configure(textvariable=self.person_layout_vars[person]['gif_slot'], state='readonly')

    def _classic_layout_changed(self):
        self.drag_item = None
        self._load_style_fields()
        self._load_layout_fields()
        self.save_workspace_config()
        self.status.set('已启用经典布局。字幕使用统一样式，头像沿用预设或各自的自定义位置。'
                        if self.classic_layout.get() else '已恢复自定义布局和字幕设置。')

    def _default_effect(self):
        effect = str(DEFAULT_SUBTITLE_STYLE['effect_style_id'])
        self.style_effect.set(self.effect_label_by_id.get(effect, effect))
        self._on_style_changed('默认花字')

    def _style_labels(self):
        self.font_by_label = {label: path for label, path in self.font_options}
        path = str(self._edited_style().get('font_path') or '')
        if path and path not in self.font_by_label.values():
            self.font_by_label[Path(path).stem] = path
        self.font_by_path = {p: label for label, p in self.font_by_label.items()}
        self.effect_by_label = {'无（纯文字）': ('', '')}
        self.effect_label_by_id = {}
        self.effect_detail_by_id = {}
        for detail in self.effect_options:
            self.effect_by_label[detail['label']] = (detail['id'], detail['path'])
            self.effect_label_by_id[detail['id']] = detail['label']
            self.effect_detail_by_id[detail['id']] = detail
        effect_id = str(self._edited_style().get('effect_style_id') or '')
        if effect_id and effect_id not in self.effect_label_by_id:
            self.effect_by_label[effect_id] = (
                effect_id, self._edited_style().get('effect_style_path') or '')
            self.effect_label_by_id[effect_id] = effect_id
            self.effect_detail_by_id[effect_id] = {
                'id': effect_id, 'label': effect_id, 'features': [], 'cover': None}

    def _load_style_fields(self):
        """Restore the saved global style into the four selectors."""
        self._style_labels()
        style = self._edited_style()
        font_path = str(style.get('font_path') or '')
        font_label = self.font_by_path.get(font_path)
        if font_label is None and font_path:
            font_label = Path(font_path).stem
            self.font_by_label[font_label] = font_path
        self.style_font.set(font_label or '')
        effect_id = str(style.get('effect_style_id') or '')
        self.style_effect.set(self.effect_label_by_id.get(effect_id, '无（纯文字）'))
        size = str(style.get('size', 15.0))
        try:
            size = str(int(float(size))) if float(size).is_integer() else size
        except (TypeError, ValueError):
            size = '15'
        values = list(FONT_SIZES)
        if size not in values:
            values.insert(0, size)
        self.style_size_box['values'] = tuple(values)
        self.style_size.set(size)
        color = style.get('color') or [1.0, 1.0, 1.0]
        try:
            self.style_color.set('#' + ''.join(f'{round(float(c) * 255):02X}' for c in color))
        except (TypeError, ValueError):
            self.style_color.set('#FFFFFF')
        self.style_stroke_color.set(style.get('stroke_color', ''))
        self.style_stroke_width.set(str(style.get('stroke_width', '')))
        self.effect_labels = tuple(self.effect_by_label)
        self._sync_font_button()
        self._sync_effect_button()
        self._update_inline_preview()

    def _collect_style(self):
        if self.classic_layout.get():
            return
        style = {
            'mode': 'custom',
            'font_path': self.font_by_label.get(self.style_font.get(), self.style_font.get()),
            'effect_style_id': '',
            'effect_style_path': '',
            'size': self.style_size.get().strip(),
            'color': self.style_color.get().strip(),
        }
        if self.style_stroke_color.get():
            style['stroke_color'] = self.style_stroke_color.get()
        if self.style_stroke_width.get().strip():
            style['stroke_width'] = self.style_stroke_width.get().strip()
        key = self.style_effect.get()
        if key in self.effect_by_label:
            effect_id, effect_path = self.effect_by_label[key]
        elif key in self.effect_label_by_id:
            # Legacy configs stored a bare effect id instead of a display label.
            effect_id, effect_path = key, self.effect_by_label.get(
                self.effect_label_by_id[key], ('', ''))[1]
        elif key and key != '无（纯文字）':
            effect_id, effect_path = key, ''
        else:
            effect_id, effect_path = '', ''
        style['effect_style_id'], style['effect_style_path'] = effect_id, effect_path
        result = merge_subtitle_style(style)
        person = self._style_person()
        if person:
            self.person_styles[person] = result
        else:
            self.subtitle_style = result
        return result

    def _on_style_changed(self, kind):
        """Every selector applies immediately and is persisted."""
        try:
            self._collect_style()
            self.save_workspace_config()
            self._sync_font_button()
            self._sync_effect_button()
            self._update_inline_preview()
            self._draw_layout_canvas()
            for key in list(getattr(self, '_layout_bounds', {})):
                if key.startswith('text_'):
                    self._constrain_text_layout(key)
            self.save_workspace_config()
            self.status.set(f'字幕样式已更新（{kind}）：{self.style_font.get()} / '
                            f'{self.style_size.get()} 号 / {self.style_color.get()}')
        except (ValueError, TypeError) as exc:
            messagebox.showerror('字幕样式无效', str(exc))

    def _sync_font_button(self):
        self.font_btn.configure(text=f'{self.style_font.get()}  ▼')

    def _sync_effect_button(self):
        label = self.style_effect.get()
        short = label if len(label) <= 20 else label[:19] + '…'
        self.style_effect_btn.configure(text=f'{short}  ▼')

    def _update_inline_preview(self):
        """Refresh the compact swatch shown right beside the colour selector."""
        label = getattr(self, 'inline_preview', None)
        if label is None:
            return
        font_path = self.font_by_label.get(self.style_font.get(), self.style_font.get())
        effect_id = self.effect_by_label.get(self.style_effect.get(), ('', ''))[0]
        img = make_inline_preview(font_path, self.style_size.get(),
                                  self.style_color.get(), bool(effect_id),
                                  stroke_color=self.style_stroke_color.get(),
                                  stroke_width=self.style_stroke_width.get().strip())
        if img is None or ImageTk is None:
            label.configure(image='', text=PREVIEW_TEXT, fg=self.style_color.get(),
                            bg='#1b2029', width=22, height=2,
                            font=('Microsoft YaHei', 10))
            self._inline_photo = None
            return
        self._inline_photo = ImageTk.PhotoImage(img)
        label.configure(image=self._inline_photo, text='')

    def _current_person(self):
        return self.person_labels.get(self.preview_person.get())

    def _layout_person(self, key):
        for person, cfg in self.person_layout_vars.items():
            if key in (cfg['gif_layout'].get(), 'text_' + cfg['text_slot'].get()):
                return person
        return self._current_person()

    def _visible_layouts(self):
        if not any(var.get() for var in self.person_selected.values()):
            return ['text_center']
        if self.preview_person.get() == '所有勾选玩家':
            return [key for person, cfg in self.person_layout_vars.items()
                    if self.person_selected[person].get()
                    for key in (cfg['gif_layout'].get(), 'text_' + cfg['text_slot'].get())]
        person = self._current_person()
        if person in self.person_layout_vars:
            cfg = self.person_layout_vars[person]
            return [cfg['gif_layout'].get(), 'text_' + cfg['text_slot'].get()]
        return ['gif_left', 'gif_right', 'text_left', 'text_right', 'text_center'] + [
            k for k in self.layout_positions if k.startswith('text_custom_')]

    def _layout_title(self, key):
        names = {'gif_left': '左侧表情', 'gif_right': '右侧表情',
                 'text_left': '左侧字幕', 'text_right': '右侧字幕', 'text_center': '居中字幕'}
        if key.startswith(('gif_person_', 'text_person_')):
            person = self._layout_person(key)
            label = next((label for label, value in self.person_labels.items() if value == person), '玩家')
            return label + (' · 表情' if key.startswith('gif_') else ' · 字幕')
        return names.get(key, '字幕位置 ' + key.removeprefix('text_custom_'))

    def _refresh_layout_choices(self):
        self._layout_keys = self._visible_layouts()
        self.layout_box['values'] = [self._layout_title(k) for k in self._layout_keys]

    def _choose_layout(self, _event=None):
        index = self.layout_box.current()
        if index >= 0:
            self.active_layout.set(self._layout_keys[index])
            self._load_layout_fields()

    def _choose_person(self, _event=None):
        self._refresh_layout_choices()
        self.active_layout.set(self._layout_keys[0] if self._layout_keys else '')
        self._load_layout_fields()

    def _layout_is_editable(self, key):
        if not self.classic_layout.get():
            return True
        if not key.startswith('gif_'):
            return False
        cfg = self.person_layout_vars.get(self._layout_person(key), {})
        override = cfg.get('custom_avatar_position')
        return bool(override and override.get() and cfg['gif_layout'].get() == key)

    def _load_layout_fields(self):
        self._sync_classic_side_controls()
        self._refresh_layout_choices()
        key = self.active_layout.get()
        if not self._layout_keys:
            self.active_layout.set('')
            self.layout_box.set('请先勾选玩家')
            self.scale_label.set('未选中素材')
            self._draw_layout_canvas()
            return
        if key not in self._layout_keys:
            key = self._layout_keys[0]
            self.active_layout.set(key)
        self.layout_box.current(self._layout_keys.index(key))
        placement = self._effective_layout_positions()[key]
        scale = placement['scale']['x']
        self.scale_value.set(scale * 100)
        self.scale_label.set(f'{scale * 100:.2f}%')
        is_text = key.startswith('text_')
        manual = not self.classic_layout.get()
        self.scale_slider.configure(state='normal' if self._layout_is_editable(key) else 'disabled')
        can_recenter = any(k.startswith('gif_') and self._layout_is_editable(k) for k in self._layout_keys)
        self.recenter_avatar_button.configure(state='normal' if can_recenter else 'disabled')
        self.text_align_box.configure(state='readonly' if is_text and manual else 'disabled')
        for control in self.classic_manual_controls:
            control.configure(state='normal' if manual else 'disabled')
        self.style_size_box.configure(state='readonly' if manual else 'disabled')
        self.text_align.set({'left': '左对齐', 'center': '居中', 'right': '右对齐'}.get(
            placement.get('text_align'), '居中'))
        self._draw_layout_canvas()

    def _set_text_alignment(self, _event=None):
        key = self.active_layout.get()
        if key.startswith('text_') and key in self.layout_positions:
            self.layout_positions[key]['text_align'] = {
                '左对齐': 'left', '居中': 'center', '右对齐': 'right'}[self.text_align.get()]
            self._draw_layout_canvas()
            self._save_layout()

    def _set_selected_scale(self, value):
        key = self.active_layout.get()
        if key not in self.layout_positions or not self._layout_is_editable(key):
            return
        scale = max(.02, min(5., float(value) / 100))
        self.layout_positions[key]['scale'] = {'x': scale, 'y': scale}
        self.scale_label.set(f'{scale * 100:.0f}%')
        self._draw_layout_canvas()
        if key.startswith('text_'):
            self._constrain_text_layout(key)

    def _constrain_text_layout(self, key):
        """Keep the entire subtitle box inside the video frame after resizing."""
        if key not in self._layout_bounds:
            return
        left, top, w, h = self._canvas_rect()
        x1, y1, x2, y2 = self._layout_bounds[key]
        bw, bh = x2-x1, y2-y1
        pos = self.layout_positions[key]
        factor = min(1., w/max(1, bw), h/max(1, bh))
        if factor < 1:
            pos['text_box'] = {'width': min(w, bw) / w, 'height': min(h, bh) / h}
            self._draw_layout_canvas()
            x1, y1, x2, y2 = self._layout_bounds[key]
            bw, bh = x2-x1, y2-y1
        cx = min(left+w-bw/2, max(left+bw/2, (x1+x2)/2))
        cy = min(top+h-bh/2, max(top+bh/2, (y1+y2)/2))
        pos['transform'] = {'x': 2*(cx-left)/w-1, 'y': 1-2*(cy-top)/h}
        self.scale_label.set(f"{pos['scale']['x'] * 100:.0f}%")
        self._draw_layout_canvas()

    def _canvas_rect(self):
        c = self.layout_canvas
        width, height = max(1, c.winfo_width()), max(1, c.winfo_height())
        config = (self.template or {}).get('canvas_config', {})
        vw, vh = config.get('width', 1920), config.get('height', 1080)
        factor = min(width / max(1, vw), height / max(1, vh))
        w, h = vw * factor, vh * factor
        return (width - w) / 2, (height - h) / 2, w, h

    def _canvas_xy(self, key):
        left, top, w, h = self._canvas_rect()
        tr = self._effective_layout_positions()[key]['transform']
        return left + w * (.5 + tr['x'] / 2), top + h * (.5 - tr['y'] / 2)

    def _is_companion(self, person):
        flag = self.person_layout_vars.get(person, {}).get('companion')
        return flag is not None and flag.get()

    def _person_directory(self, person):
        directories = self.companion_dirs if self._is_companion(person) else self.person_dirs
        return directories.get(person)

    def _expression_frames(self, person=None):
        person = person or self._current_person()
        directory = self._person_directory(person)
        if not directory or not directory.get().strip() or Image is None:
            return None
        folder = resolve_expression_directory(directory.get().strip())
        if folder is None:
            return None
        try:
            names = emotion_preview_image_names(companion=self._is_companion(person))
            candidates = {p.name.casefold(): p for p in folder.iterdir()
                          if p.is_file() and p.suffix.casefold() == '.png'}
            path = next((candidates[name.casefold()] for name in names
                         if name.casefold() in candidates), None)
            if path is None:
                return None
            stamp = (str(path), path.stat().st_mtime_ns)
            if stamp not in self._gif_cache:
                with Image.open(path) as source:
                    frames = [(source.convert('RGBA').copy(), 100)]
                self._gif_cache[stamp] = frames
            return self._gif_cache[stamp]
        except (OSError, ValueError):
            return None

    def _animate_layout(self):
        if self._animation_job is not None:
            self.root.after_cancel(self._animation_job)
        self._animation_job = None
        self._gif_frame += 1
        self._draw_layout_canvas()

    def _draw_layout_canvas(self):
        if not hasattr(self, 'layout_canvas'):
            return
        if self._animation_job is not None:
            self.root.after_cancel(self._animation_job)
            self._animation_job = None
        c = self.layout_canvas
        c.delete('all')
        self._layout_photos = []
        self._layout_bounds = {}
        left, top, w, h = self._canvas_rect()
        c.create_rectangle(left, top, left+w, top+h, fill='#0b1018', outline='#526071')
        animated = False
        positions = self._effective_layout_positions()
        for key in self._visible_layouts():
            if key not in positions:
                continue
            x, y = self._canvas_xy(key)
            scale = positions[key]['scale']['x']
            tags = ('layout_box', key)
            if key.startswith('gif'):
                frames = self._expression_frames(self._layout_person(key))
                if frames:
                    animated = animated or len(frames) > 1
                    elapsed = (time.monotonic() * 1000) % sum(delay for _, delay in frames)
                    frame = frames[-1][0]
                    for candidate, delay in frames:
                        if elapsed < delay:
                            frame = candidate
                            break
                        elapsed -= delay
                    # Jianying fits the source in its canvas before clip scale.
                    fit = min(w / frame.width, h / frame.height) * scale
                    bw, bh = max(1, round(frame.width*fit)), max(1, round(frame.height*fit))
                    placement = resolve_edge_placement(positions[key],
                        (self.template or {}).get('canvas_config') or {}, frame.width, frame.height)
                    tr = placement['transform']
                    x, y = left + w * (.5 + tr['x']/2), top + h * (.5 - tr['y']/2)
                    person = self._layout_person(key)
                    person_layout = self.person_layout_vars.get(person, {})
                    if person_layout.get('flip_horizontal') and person_layout['flip_horizontal'].get():
                        frame = frame.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                    photo = ImageTk.PhotoImage(frame.resize((bw, bh), Image.Resampling.LANCZOS))
                    self._layout_photos.append(photo)
                    c.create_image(x, y, image=photo, tags=tags)
                else:
                    bw, bh = w * .18, h * .24
                    c.create_rectangle(x-bw/2, y-bh/2, x+bw/2, y+bh/2,
                                       outline='#64748b', dash=(3, 3), tags=tags)
                    c.create_text(x, y, text='请选择含配置内 PNG\n文件的表情文件夹',
                                  fill='#94a3b8', font=('Microsoft YaHei', 9), tags=tags)
            else:
                text = '这是我的字幕示例'
                style = (self.subtitle_style if key == 'text_center' else
                         self.person_styles.get(self._layout_person(key), self.subtitle_style))
                if self.classic_layout.get():
                    style = CLASSIC_SUBTITLE_STYLE
                person = self._layout_person(key)
                if self.preview_data and person:
                    from pipeline.build_jianying import speaker_key
                    text = next((clip['label'] for track in self.preview_data.get('tracks', [])
                                 for clip in track.get('clips', []) if clip.get('track') == 'voice'
                                 and speaker_key(clip) == person and clip.get('label')), text)
                if Image is not None:
                    config = (self.template or {}).get('canvas_config', {})
                    px = max(1, round(float(style.get('size', 15)) * 6 *
                                     h / config.get('height', 1080) * scale))
                    font = _pil_font(style.get('font_path') or DEFAULT_FONT_PATH, px)
                    box = positions[key].get('text_box', {})
                    alignment = positions[key].get('text_align', 'center')
                    bw = max(1, int(w * box.get('width', SUBTITLE_LINE_WIDTH * scale)))
                    samples = [text]
                    if self.preview_data:
                        from pipeline.build_jianying import speaker_key
                        samples += [clip['label'] for track in self.preview_data.get('tracks', [])
                                    for clip in track.get('clips', [])
                                    if clip.get('track') == 'voice' and clip.get('label')
                                    and (not person or speaker_key(clip) == person)]
                    wrapped = [_wrap_preview_text(sample, font, max(1, bw-4)) for sample in samples]
                    # Reserve enough vertical space for the longest dialogue, not just
                    # the first example, so moving the box protects all its lines.
                    text = max(wrapped, key=lambda sample: sample.count('\n'))
                    bounds = ImageDraw.Draw(Image.new('RGBA', (1, 1))).multiline_textbbox(
                        (0, 0), text, font=font, align=alignment, spacing=2)
                    text_height = bounds[3]-bounds[1]
                    bh = max(1, int(h * box['height'])) if 'height' in box else max(1, text_height+4)
                    image = Image.new('RGBA', (bw, bh))
                    color = tuple(round(float(v)*255) for v in style.get('color', [1, 1, 1]))
                    tx = {'left': 2, 'center': bw/2, 'right': bw-2}[alignment]
                    anchor = {'left': 'la', 'center': 'ma', 'right': 'ra'}[alignment]
                    outline = style.get('stroke_color', '#19120E')
                    width = float(style.get('stroke_width', 40 if 'stroke_color' in style else 0))
                    ImageDraw.Draw(image).multiline_text((tx, (bh-text_height)/2-bounds[1]), text, font=font,
                        fill=color, stroke_width=max(1, round(px * width / 1000)) if width else 0,
                        stroke_fill=outline, anchor=anchor, align=alignment, spacing=2)
                    photo = ImageTk.PhotoImage(image)
                    self._layout_photos.append(photo)
                    c.create_image(x, y, image=photo, tags=tags)
                else:
                    item = c.create_text(x, y, text=text, fill='white', tags=tags)
                    bounds = c.bbox(item)
                    bw, bh = bounds[2]-bounds[0], bounds[3]-bounds[1]
            bounds = (x-bw/2, y-bh/2, x+bw/2, y+bh/2)
            self._layout_bounds[key] = bounds
            selected = self.active_layout.get() == key
            c.create_rectangle(*bounds, outline='#60a5fa' if selected else '#64748b',
                               width=2 if selected else 1, tags=tags)
        key = self.active_layout.get()
        if key in self._layout_bounds and self._layout_is_editable(key):
            x1, y1, x2, y2 = self._layout_bounds[key]
            handles = [('nw', x1, y1), ('ne', x2, y1), ('sw', x1, y2), ('se', x2, y2)]
            if key.startswith('text_'):
                handles += [('n', (x1+x2)/2, y1), ('s', (x1+x2)/2, y2),
                            ('w', x1, (y1+y2)/2), ('e', x2, (y1+y2)/2)]
            for corner, hx, hy in handles:
                c.create_rectangle(hx-5, hy-5, hx+5, hy+5, fill='white', outline='#60a5fa',
                                   tags=('resize', key, corner))
        if animated:
            self._animation_job = self.root.after(40, self._animate_layout)

    def _canvas_press(self, event):
        hit = self.layout_canvas.find_withtag('current')
        tags = self.layout_canvas.gettags(hit[0]) if hit else ()
        self.drag_item = next((tag for tag in tags
                               if tag in self.layout_positions and self._layout_is_editable(tag)), None)
        if self.drag_item:
            key = self.drag_item
            self.active_layout.set(key)
            x, y = self._canvas_xy(key)
            self._drag_start = (event.x, event.y, x, y,
                                self.layout_positions[key]['scale']['x'],
                                self._layout_bounds[key], 'resize' in tags,
                                next((tag for tag in tags if tag in ('nw', 'ne', 'sw', 'se', 'n', 's', 'w', 'e')), ''))
            self._load_layout_fields()
            person = self._layout_person(key)
            label = next((label for label, value in self.person_labels.items() if value == person), None)
            if label:
                self.style_scope.set(label)
                self._load_style_fields()

    def _canvas_drag(self, event):
        if not self.drag_item:
            return
        sx, sy, x, y, scale, bounds, resize, corner = self._drag_start
        pos = self.layout_positions[self.drag_item]
        if resize and self.drag_item.startswith('text_'):
            left, top, w, h = self._canvas_rect()
            x1, y1, x2, y2 = bounds
            if 'w' in corner:
                x1 = max(left, min(event.x, x2-12))
            if 'e' in corner:
                x2 = min(left+w, max(event.x, x1+12))
            if 'n' in corner:
                y1 = max(top, min(event.y, y2-12))
            if 's' in corner:
                y2 = min(top+h, max(event.y, y1+12))
            pos['text_box'] = {'width': (x2-x1)/w, 'height': (y2-y1)/h}
            cx, cy = (x1+x2)/2, (y1+y2)/2
        elif resize:
            # Keep the opposite corner fixed and project onto the original diagonal.
            x1, y1, x2, y2 = bounds
            ax = x2 if corner in ('nw', 'sw') else x1
            ay = y2 if corner in ('nw', 'ne') else y1
            dx, dy = sx-ax, sy-ay
            ratio = max(.02/scale, min(5/scale,
                        ((event.x-ax)*dx + (event.y-ay)*dy) / max(1, dx*dx+dy*dy)))
            pos['scale'] = {'x': scale*ratio, 'y': scale*ratio}
            cx, cy = ax+(x-ax)*ratio, ay+(y-ay)*ratio
        else:
            cx, cy = x+event.x-sx, y+event.y-sy
        left, top, w, h = self._canvas_rect()
        pos['transform'] = {'x': max(-1.8, min(1.8, 2*(cx-left)/w-1)),
                            'y': max(-1.8, min(1.8, 1-2*(cy-top)/h))}
        self._load_layout_fields()
        if self.drag_item.startswith('text_'):
            self._constrain_text_layout(self.drag_item)

    def _canvas_release(self, _event):
        if self.drag_item:
            self._save_layout()
        self.drag_item = None

    def _recenter_gif(self):
        available = [key for key in self._visible_layouts()
                     if key.startswith('gif_') and self._layout_is_editable(key)]
        selected = self.active_layout.get()
        key = selected if selected in available else next(iter(available), None)
        if key:
            self.layout_positions[key]['transform'] = {'x': 0.0, 'y': 0.0}
            self.active_layout.set(key)
            self._load_layout_fields()
            self._save_layout()
            self.status.set('表情已移到画布中央，位置已保存。')

    def _save_layout(self):
        self.save_workspace_config()
        self.status.set('已保存当前玩家的表情和字幕布局。')

    def _new_text_layout(self):
        self.custom_text_index += 1
        key = f'text_custom_{self.custom_text_index}'
        while key in self.layout_positions:
            self.custom_text_index += 1
            key = f'text_custom_{self.custom_text_index}'
        self.layout_positions[key] = json.loads(json.dumps(self.layout_positions['text_center']))
        text_slots = tuple(k.removeprefix('text_') for k in self.layout_positions if k.startswith('text_'))
        for box in self.text_slot_boxes:
            box['values'] = text_slots
        self.active_layout.set(key)
        self._load_layout_fields()
        self.save_workspace_config()

    def _ui(self):
        split = ttk.Panedwindow(self.root, orient='vertical')
        split.pack(fill='both', expand=True)
        settings = ttk.Frame(split)
        settings.columnconfigure(0, weight=1)
        settings.rowconfigure(0, weight=1)
        split.add(settings, weight=1)

        canvas = tk.Canvas(settings, highlightthickness=0,
                           background=ttk.Style().lookup('TFrame', 'background') or '#f0f0f0')
        canvas.grid(row=0, column=0, sticky='nsew')
        vertical = ttk.Scrollbar(settings, orient='vertical', command=canvas.yview)
        horizontal = ttk.Scrollbar(settings, orient='horizontal', command=canvas.xview)
        vertical.grid(row=0, column=1, sticky='ns')
        horizontal.grid(row=1, column=0, sticky='ew')
        canvas.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set,
                         xscrollincrement=16, yscrollincrement=16)
        outer = ttk.Frame(canvas, padding=12)
        outer.columnconfigure(1, weight=3)
        outer.columnconfigure(5, weight=1)
        window = canvas.create_window(0, 0, anchor='nw', window=outer)

        def resize_settings(_event=None):
            canvas.itemconfigure(window, width=max(canvas.winfo_width(), outer.winfo_reqwidth()))
            canvas.configure(scrollregion=canvas.bbox(window))

        canvas.bind('<Configure>', resize_settings)
        outer.bind('<Configure>', resize_settings)

        def scroll_settings(event):
            steps = -int(event.delta / 120) or (-1 if event.delta > 0 else 1)
            if event.state & 0x0001:
                canvas.xview_scroll(steps, 'units')
            else:
                canvas.yview_scroll(steps, 'units')
            return 'break'

        canvas.bind('<MouseWheel>', scroll_settings)
        self._draft_settings_wheel = scroll_settings
        self._path_row(outer, 0, '剪映项目配置目录', self.draft, None, self._pick_draft)
        ttk.Button(outer, text='保存配置', command=self.save_config).grid(row=0, column=3, padx=5)
        self._path_row(outer, 1, '预览轨道 JSON', self.preview, None, self._pick_preview)
        ttk.Button(outer, text='解析说话人', command=self.parse_preview).grid(row=1, column=3, padx=5)
        ttk.Label(outer, text='预览轨').grid(row=1, column=4, sticky='e', padx=(8, 2))
        self.preview_track_box = ttk.Combobox(outer, textvariable=self.preview_track_var,
                                              state='readonly', width=18)
        self.preview_track_box.grid(row=1, column=5, sticky='ew', padx=4)
        self.preview_track_box.bind('<<ComboboxSelected>>', self._preview_track_changed)
        version_box = ttk.Combobox(outer, state='readonly', width=10, textvariable=self.target_version,
                                   values=('auto', '9.0.1'))
        version_box.grid(row=2, column=2, padx=6)
        ttk.Label(outer, text='目标剪映版本').grid(row=2, column=3, padx=4)
        version_box.bind('<<ComboboxSelected>>', lambda _e: self.save_workspace_config())
        ttk.Label(outer, text='主视频素材').grid(row=2, column=0, sticky='w', padx=6, pady=5)
        self.video_box = ttk.Combobox(outer, textvariable=self.video, state='readonly')
        self.video_box.grid(row=2, column=1, sticky='ew', padx=6)
        ttk.Label(outer, text='草稿名称').grid(row=3, column=0, sticky='w', padx=6, pady=5)
        ttk.Entry(outer, textvariable=self.name).grid(row=3, column=1, sticky='ew', padx=6)
        ttk.Button(outer, text='新建', command=self.create_project).grid(row=3, column=2, padx=5)
        ttk.Button(outer, text='解析', command=self.validate).grid(row=3, column=3, padx=5)
        ttk.Label(outer, text='游戏音量 %').grid(row=3, column=4, sticky='e', padx=(8, 2))
        self.game_volume_box = ttk.Spinbox(outer, from_=0, to=200, increment=5, textvariable=self.game_volume,
                                          width=6, command=self.save_workspace_config)
        self.game_volume_box.grid(row=3, column=5, sticky='w', padx=4)
        ttk.Label(outer, text='麦克风音量 %').grid(row=4, column=4, sticky='e', padx=(8, 2))
        self.mic_volume_box = ttk.Spinbox(outer, from_=0, to=200, increment=5, textvariable=self.mic_volume,
                                         width=6, command=self.save_workspace_config)
        self.mic_volume_box.grid(row=4, column=5, sticky='w', padx=4)
        for variable in (self.game_volume, self.mic_volume):
            variable.trace_add('write', lambda *_args: self.save_workspace_config())
        ttk.Label(outer, text='经典布局使用预设位置。勾选某人的「自定义头像位置」可单独拖动头像。').grid(
            row=4, column=0, columnspan=4, sticky='w', padx=6, pady=4)
        layout = ttk.Frame(outer)
        layout.grid(row=6, column=0, columnspan=4, sticky='ew', padx=5, pady=4)
        self.layout_canvas = tk.Canvas(layout, width=360, height=292, bg='#171b22', highlightthickness=1,
                                       highlightbackground='#687080')
        self.layout_canvas.pack(side='left', fill='x', expand=True, padx=(0, 12))
        self.layout_canvas.bind('<Button-1>', self._canvas_press)
        self.layout_canvas.bind('<B1-Motion>', self._canvas_drag)
        self.layout_canvas.bind('<ButtonRelease-1>', self._canvas_release)
        controls = ttk.Frame(layout)
        controls.pack(side='left', fill='y', anchor='n')
        ttk.Label(controls, text='预览玩家').pack(anchor='w')
        self.person_preview_box = ttk.Combobox(controls, state='readonly', width=28,
                                             textvariable=self.preview_person)
        self.person_preview_box.pack(fill='x', pady=4)
        self.person_preview_box.bind('<<ComboboxSelected>>', self._choose_person)
        ttk.Label(controls, text='当前选中').pack(anchor='w', pady=(8, 0))
        self.layout_box = ttk.Combobox(controls, state='readonly', width=28)
        self.layout_box.pack(fill='x', pady=4)
        self.layout_box.bind('<<ComboboxSelected>>', self._choose_layout)
        self.scale_label = tk.StringVar(value='100%')
        self.scale_value = tk.DoubleVar(value=100)
        ttk.Label(controls, text='选中素材的大小').pack(anchor='w', pady=(8, 0))
        ttk.Label(controls, textvariable=self.scale_label).pack(anchor='w')
        slider = ttk.Scale(controls, from_=2, to=500, variable=self.scale_value,
                           command=self._set_selected_scale)
        self.scale_slider = slider
        slider.pack(fill='x', pady=4)
        slider.bind('<ButtonRelease-1>', lambda _e: self._save_layout())
        ttk.Label(controls, text='当前文字框对齐').pack(anchor='w')
        self.text_align = tk.StringVar(value='居中')
        self.text_align_box = ttk.Combobox(controls, state='readonly', width=12,
            textvariable=self.text_align, values=('左对齐', '居中', '右对齐'))
        self.text_align_box.pack(fill='x', pady=4)
        self.text_align_box.bind('<<ComboboxSelected>>', self._set_text_alignment)
        ttk.Button(controls, text='保存布局', command=self._save_layout).pack(anchor='w', pady=6)
        self.recenter_avatar_button = ttk.Button(controls, text='表情回到画布中央', command=self._recenter_gif)
        self.recenter_avatar_button.pack(anchor='w', pady=4)
        ttk.Label(controls, text='经典布局统一字幕样式\n头像启用自定义位置后可单独拖动和缩放\n表情预览使用配置中可用的 PNG',
                  foreground='#64748b').pack(anchor='w', pady=8)
        self.layout_canvas.bind('<Configure>', lambda _e: self._draw_layout_canvas())
        cover = ttk.LabelFrame(outer, text='草稿封面', padding=6)
        cover.grid(row=6, column=4, columnspan=2, rowspan=4, sticky='new', padx=6, pady=4)
        self.cover_preview = ttk.Label(cover, text='沿用草稿原封面', anchor='center')
        self.cover_preview.pack(fill='x', pady=4)
        self.cover_caption = tk.StringVar(value='沿用草稿原封面')
        ttk.Label(cover, textvariable=self.cover_caption, wraplength=210).pack(fill='x', pady=4)
        ttk.Button(cover, text='编辑封面候选…', command=self._edit_preview_cover).pack(fill='x', pady=3)
        ttk.Button(cover, text='使用此预览的分层封面', command=self._use_preview_cover).pack(fill='x', pady=3)
        ttk.Label(cover, text='原视频时间（秒 / 时:分:秒）').pack(anchor='w', pady=(6, 2))
        ttk.Entry(cover, textvariable=self.cover_time, width=20).pack(fill='x', pady=3)
        self.capture_cover_button = ttk.Button(cover, text='截取此时画面作为封面', command=self._capture_cover)
        self.capture_cover_button.pack(fill='x', pady=3)
        ttk.Button(cover, text='编辑自定义封面 / PNG / 文字…', command=self._edit_custom_cover).pack(fill='x', pady=3)
        ttk.Button(cover, text='导入封面图片…', command=self._pick_cover).pack(fill='x', pady=3)
        ttk.Label(cover, text='自动使用当前预览轨所选的封面，也可导入其他图片。',
                  wraplength=210).pack(fill='x', pady=3)
        ttk.Button(cover, text='沿用原封面', command=self._keep_cover).pack(fill='x', pady=3)
        ttk.Label(cover, text='生成预览核对后，点击“导出草稿”生效', wraplength=210).pack(fill='x', pady=4)
        style = ttk.LabelFrame(outer, text='字幕和人物布局', padding=6)
        style.grid(row=7, column=0, columnspan=4, sticky='ew', padx=5, pady=(8, 4))
        scope_row = ttk.Frame(style)
        scope_row.pack(fill='x', pady=(0, 4))
        ttk.Label(scope_row, text='编辑对象').pack(side='left')
        self.style_scope_box = ttk.Combobox(scope_row, state='readonly', width=26,
                                            textvariable=self.style_scope, values=('通用字幕',))
        self.style_scope_box.pack(side='left', padx=4)
        self.style_scope_box.bind('<<ComboboxSelected>>', lambda _e: self._load_style_fields())
        default_effect_button = ttk.Button(scope_row, text='恢复默认花字', command=self._default_effect)
        default_effect_button.pack(side='left', padx=4)
        row = ttk.Frame(style)
        row.pack(fill='x')
        self.style_font = tk.StringVar()
        self.style_size = tk.StringVar(value='15')
        self.style_effect = tk.StringVar()
        self.style_color = tk.StringVar(value='#FFFFFF')
        self.style_stroke_color = tk.StringVar()
        self.style_stroke_width = tk.StringVar()
        ttk.Label(row, text='字体').pack(side='left')
        self.font_btn = ttk.Button(row, width=26)
        self.font_btn.pack(side='left', padx=4)
        ttk.Label(row, text='字号').pack(side='left', padx=(10, 0))
        self.style_size_box = ttk.Combobox(row, state='readonly', width=5,
                                           textvariable=self.style_size, values=FONT_SIZES)
        self.style_size_box.pack(side='left', padx=4)
        self.style_size_box.bind('<<ComboboxSelected>>',
                                 lambda _e: self._on_style_changed('字号'))
        ttk.Label(row, text='样式').pack(side='left', padx=(10, 0))
        self.style_effect_btn = ttk.Button(row, width=30)
        self.style_effect_btn.pack(side='left', padx=4)
        appearance = ttk.Frame(style)
        appearance.pack(fill='x', pady=(4, 0))
        ttk.Label(appearance, text='颜色').pack(side='left')
        color_choices = ColorSwatches(appearance, self.style_color, TEXT_COLORS,
                                      lambda: self._on_style_changed('颜色'))
        color_choices.pack(side='left', padx=4)
        ttk.Label(appearance, text='预览').pack(side='left', padx=(10, 0))
        self.inline_preview = tk.Label(appearance, bg='#1b2029', relief='solid', bd=1)
        self.inline_preview.pack(side='left', padx=4)
        _bind_preview_tooltip(self.inline_preview)
        outline_row = ttk.Frame(style)
        outline_row.pack(fill='x', pady=(4, 0))
        ttk.Label(outline_row, text='描边颜色').pack(side='left')

        def choose_outline():
            if self.style_stroke_width.get().strip() in ('0', '0.0'):
                self.style_stroke_width.set('40')
            self._on_style_changed('描边颜色')

        outline_choices = ColorSwatches(outline_row, self.style_stroke_color, OUTLINE_COLORS, choose_outline)
        outline_choices.pack(side='left', padx=4)
        ttk.Label(outline_row, text='描边宽度').pack(side='left', padx=(6, 4))

        def change_outline_width(_event=None):
            value = self.style_stroke_width.get().strip()
            try:
                if not value or 0 <= float(value) <= 100:
                    self._on_style_changed('描边宽度')
            except ValueError:
                return

        outline_width = ttk.Spinbox(outline_row, from_=0, to=100, width=6,
                                    textvariable=self.style_stroke_width, command=change_outline_width)
        outline_width.pack(side='left')
        outline_width.bind('<KeyRelease>', change_outline_width)

        def reset_outline():
            self.style_stroke_color.set('')
            self.style_stroke_width.set('')
            self._on_style_changed('描边')

        clear_outline = ttk.Button(outline_row, text='恢复默认', command=reset_outline)
        clear_outline.pack(side='left', padx=4)
        self.font_dropdown = FontDropDown(self, self.font_btn)
        self.effect_dropdown = EffectDropDown(self, self.style_effect_btn)
        self.font_btn.configure(command=self.font_dropdown.toggle)
        self.style_effect_btn.configure(command=self.effect_dropdown.toggle)
        self.classic_manual_controls = (self.font_btn, self.style_effect_btn, *color_choices.buttons,
                                        *outline_choices.buttons, outline_width, clear_outline, default_effect_button)
        player_options = ttk.Frame(outer)
        player_options.grid(row=8, column=0, columnspan=4, sticky='ew', padx=6, pady=5)
        ttk.Label(player_options, text='玩家分配').pack(side='left')
        ttk.Button(player_options, text='配置全局玩家与表情…',
                   command=self._edit_global_players).pack(side='left', padx=8)
        self.people_frame = ttk.Frame(outer)
        self.people_frame.grid(row=9, column=0, columnspan=4, sticky='ew')
        self.people_frame.columnconfigure(3, weight=1)
        opts = ttk.Frame(outer)
        opts.grid(row=10, column=0, columnspan=4, sticky='ew', pady=6)
        classic_options = ttk.Frame(opts)
        classic_options.pack(side='top', anchor='w', pady=4)
        self.classic_layout_check = ttk.Checkbutton(classic_options, text='经典布局',
            variable=self.classic_layout, command=self._classic_layout_changed)
        self.classic_layout_check.pack(side='left', padx=5)
        self.classic_swap_check = ttk.Checkbutton(classic_options, text='头像左右对调',
            variable=self.classic_swap_avatars, command=self._classic_layout_changed)
        self.classic_swap_check.pack(side='left', padx=5)
        ttk.Label(classic_options, text='预设头像：单人左侧 / 双人左右，缩放 45.21% · 字幕：10 号，缩放 55.64%').pack(side='left')
        filter_opts = ttk.Frame(opts)
        filter_opts.pack(side='bottom', anchor='w', pady=4)
        ttk.Checkbutton(filter_opts, text='低音量对话会显示', variable=self.hide_low_volume,
                        onvalue=False, offvalue=True,
                        command=self.save_workspace_config).pack(side='left', padx=5)
        ttk.Label(filter_opts, text='取消勾选时隐藏 RMS 低于').pack(side='left')
        threshold_box = ttk.Spinbox(filter_opts, from_=-120, to=0, increment=1,
                                   width=6, textvariable=self.low_volume_threshold,
                                   command=self.save_workspace_config)
        threshold_box.pack(side='left', padx=4)
        threshold_box.bind('<FocusOut>', lambda _event: self.save_workspace_config())
        threshold_box.bind('<Return>', lambda _event: self.save_workspace_config())
        ttk.Label(filter_opts, text='dBFS：禁用字幕、表情；按对白裁音时也禁用对应麦克风片段。').pack(side='left')
        audio_opts = ttk.Frame(opts)
        audio_opts.pack(side='bottom', anchor='w', pady=4)
        self.cut_dialogue_audio_check = ttk.Checkbutton(audio_opts, text='按对话事件裁剪麦克风音频',
            variable=self.cut_dialogue_audio, command=self._default_audio_changed)
        self.cut_dialogue_audio_check.pack(side='left', padx=5)
        self.audio_padding_boxes = []
        for label, variable in [('前扩展', self.audio_pre_ms), ('后扩展', self.audio_post_ms)]:
            ttk.Label(audio_opts, text=label).pack(side='left')
            box = ttk.Spinbox(audio_opts, from_=0, to=10000, increment=50, width=6,
                              textvariable=variable, command=self.save_workspace_config)
            box.pack(side='left', padx=4)
            box.bind('<FocusOut>', lambda _event: self.save_workspace_config())
            box.bind('<Return>', lambda _event: self.save_workspace_config())
            self.audio_padding_boxes.append(box)
            ttk.Label(audio_opts, text='毫秒').pack(side='left')
        ttk.Label(audio_opts, text='不勾选：麦克风完整随场景保留；字幕时间不变。',
                  wraplength=200).pack(side='left', padx=5)
        sources = ttk.LabelFrame(opts, text='草稿音轨来源', padding=(5, 3))
        sources.pack(side='bottom', anchor='w', pady=4)
        mode = ttk.Frame(sources)
        mode.pack(fill='x', pady=(0, 3))
        self.follow_phase3_audio_check = ttk.Checkbutton(mode, text='跟随阶段 3',
            variable=self.follow_phase3_audio, command=self._phase3_audio_changed)
        self.follow_phase3_audio_check.pack(side='left')
        self.mixed_source_box = ttk.Combobox(mode, width=24, state='disabled')
        self.mixed_source_box.pack(side='right', padx=(4, 0))
        self.mixed_source_box.bind('<<ComboboxSelected>>', self._manual_mix_selected)
        ttk.Label(mode, text='手选混合轨').pack(side='right')
        ttk.Label(mode, textvariable=self.audio_source_status).pack(side='left', padx=6)
        roles = ttk.Frame(sources)
        roles.pack(fill='x')
        self.audio_source_boxes = []
        for position, label in enumerate(('游戏轨', '麦克风轨')):
            ttk.Label(roles, text=label).pack(side='left', padx=(0, 4))
            box = ttk.Combobox(roles, width=24, state='disabled')
            box.pack(side='left', padx=(0, 8))
            box.bind('<<ComboboxSelected>>', lambda _event, i=position: self._audio_source_selected(i))
            self.audio_source_boxes.append(box)
        ttk.Checkbutton(opts, text='使用默认音轨', variable=self.use_default_audio,
                        command=self._default_audio_changed).pack(side='left', padx=5)
        self._set_audio_controls()
        ttk.Checkbutton(opts, text='只保留场景区间（剔除其他部分）',
                        variable=self.cut, command=self.save_workspace_config).pack(side='left', padx=5)
        ttk.Label(opts, text='未勾选：保留完整视频，按场景起止位置切分。').pack(side='left', padx=5)
        export_options = ttk.LabelFrame(outer, text='音轨和导出设置', padding=(6, 3))
        export_options.grid(row=5, column=0, columnspan=6, sticky='ew', padx=5, pady=5)
        ttk.Label(export_options, text='剪映安装目录').grid(row=0, column=0, sticky='w')
        export_options.columnconfigure(1, weight=1)
        install_field = ttk.Entry(export_options, textvariable=self.install)
        install_field.grid(row=0, column=1, sticky='ew', padx=5)
        install_field.bind('<FocusOut>', lambda _e: self.save_workspace_config())
        ttk.Button(export_options, text='浏览…', command=self._pick_install).grid(row=0, column=2, padx=3)
        ttk.Label(export_options, text='草稿帧率').grid(row=1, column=0, sticky='w')
        fps_box = ttk.Combobox(export_options, textvariable=self.fps, state='readonly', width=10,
                               values=('24', '25', '30', '50', '60'))
        fps_box.grid(row=1, column=1, sticky='w', padx=5, pady=3)
        fps_box.bind('<<ComboboxSelected>>', lambda _e: self.save_workspace_config())
        ttk.Button(export_options, text='应用全局导出默认值', command=self._apply_export_defaults).grid(row=1, column=2, padx=3)
        ttk.Label(export_options, text='玩家配置').grid(row=2, column=0, sticky='w')
        self.player_profile_box = ttk.Combobox(export_options, textvariable=self.player_profile_label, state='readonly')
        self.player_profile_box.grid(row=2, column=1, sticky='ew', padx=5, pady=3)
        self.player_profile_box.bind('<<ComboboxSelected>>', self._export_profile_changed)
        self._bind_draft_settings_wheel(outer)
        output = ttk.Frame(split, padding=(6, 4))
        split.add(output, weight=0)
        actions = ttk.Frame(output)
        actions.pack(fill='x')
        self.generate_button = ttk.Button(actions, text='生成预览', command=self.generate)
        self.generate_button.pack(side='left', padx=5)
        self.save_button = ttk.Button(actions, text='导出草稿', command=self.save)
        self.save_button.pack(side='left', padx=5)
        self.open_output_button = ttk.Button(actions, text='打开草稿文件夹', command=self._open_saved_output,
                                              state='disabled')
        self.open_output_button.pack(side='left', padx=5)
        self.audio_progress = ttk.Progressbar(actions, mode='determinate', maximum=100, length=180)
        self.audio_progress.pack(side='left', padx=8)
        ttk.Label(output, textvariable=self.target_path_text, wraplength=720).pack(fill='x', padx=6, pady=(4, 0))
        status = ttk.Label(output, textvariable=self.status, wraplength=720)
        status.pack(fill='x', padx=6, pady=4)
        self.log = scrolledtext.ScrolledText(output, height=8, wrap='word')
        self.log.pack(fill='both', expand=True)

    def _bind_draft_settings_wheel(self, widget):
        if not isinstance(widget, (tk.Text, tk.Listbox, ttk.Scrollbar)):
            widget.bind('<MouseWheel>', self._draft_settings_wheel)
        for child in widget.winfo_children():
            self._bind_draft_settings_wheel(child)

    def _set_audio_controls(self):
        use_default = self.use_default_audio.get()
        state = 'disabled' if use_default or self._using_mixed_audio() else 'normal'
        self.game_volume_box.configure(state=state)
        self.mic_volume_box.configure(state=state)
        self.cut_dialogue_audio_check.configure(state=state)
        self.follow_phase3_audio_check.configure(
            state='normal' if self.audio_stream_options and not use_default else 'disabled')
        self.mixed_source_box.configure(state='readonly' if self.audio_stream_options and not use_default else 'disabled')
        inherited = self.follow_phase3_audio.get() and self.phase3_audio_streams
        source_state = 'readonly' if state == 'normal' and len(self.audio_stream_options) >= 2 and not inherited else 'disabled'
        for box in self.audio_source_boxes:
            box.configure(state=source_state)
        padding_state = 'normal' if state == 'normal' and self.cut_dialogue_audio.get() else 'disabled'
        for box in self.audio_padding_boxes:
            box.configure(state=padding_state)

    def _default_audio_changed(self):
        if self.use_default_audio.get():
            self.follow_phase3_audio.set(False)
        self._set_audio_controls()
        self.save_workspace_config()

    def _audio_source_key(self):
        video = self.video.get().strip()
        return os.path.normcase(str(Path(video).resolve())) if video else ''

    def _refresh_audio_streams(self, *_args):
        video = self._audio_source_key()
        self.pending = self.pending_report = None
        options = {}
        self.audio_stream_error = ''
        if video and Path(video).is_file():
            try:
                ffprobe = shutil.which('ffprobe')
                if not ffprobe:
                    raise RuntimeError('找不到 ffprobe，无法读取主视频的音轨。')
                result = subprocess.run(
                    [ffprobe, '-v', 'error', '-select_streams', 'a',
                     '-show_entries', 'stream=index:stream_tags=language,title', '-of', 'json', video],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                if result.returncode:
                    raise RuntimeError('无法读取主视频的音轨，请确认素材可以播放。')
                for number, stream in enumerate(json.loads(result.stdout).get('streams', []), 1):
                    index = int(stream['index'])
                    tags = stream.get('tags', {})
                    title = tags.get('title') or tags.get('language')
                    label = f'第 {number} 条 · 流 {index}'
                    options[index] = f'{label} · {title}' if title else label
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                options.clear()
                self.audio_stream_error = str(exc)

        self.audio_stream_options = options
        self._refresh_audio_source_preferences()

    def _using_phase3_mix(self):
        return self.follow_phase3_audio.get() and len(self.phase3_audio_streams) == 1

    def _using_mixed_audio(self):
        if self.use_default_audio.get() or len(self.audio_streams) != 1:
            return False
        video = self._audio_source_key()
        return self._using_phase3_mix() or (
            video in self.manual_audio_sources and self.audio_sources.get(video) == self.audio_streams
        )

    def _manual_mix_selected(self, _event=None):
        video = self._audio_source_key()
        label = self.mixed_source_box.get()
        choice = next((index for index, name in self.audio_stream_options.items() if name == label), None)
        if choice is None:
            if len(self.audio_sources.get(video, [])) == 1:
                self.audio_sources.pop(video, None)
        else:
            self.audio_sources[video] = [choice]
        self.manual_audio_sources.add(video)
        self._refresh_audio_source_preferences()
        self.save_workspace_config()

    def _refresh_audio_source_preferences(self):
        from pipeline.audio_cache import read_phase3_audio_labels

        video = self._audio_source_key()
        options = self.audio_stream_options
        preview_video = (self.preview_data or {}).get('video')
        tmp = self.workspace / 'tmp'
        labels = (read_phase3_audio_labels(video, tmp)
                  if options and self._draft_audio_cache_dir(video, preview_video) == tmp else {})
        by_role = {labels.get(str(index)): index for index in options
                   if isinstance(labels.get(str(index)), str)}
        if '游戏音' in by_role and '麦克风' in by_role:
            self.phase3_audio_streams = (by_role['游戏音'], by_role['麦克风'])
        elif '混合音轨' in by_role:
            self.phase3_audio_streams = (by_role['混合音轨'],)
        else:
            self.phase3_audio_streams = ()
        self.follow_phase3_audio.set(
            not self.use_default_audio.get() and video not in self.manual_audio_sources)

        saved = self.audio_sources.get(video)
        if self.follow_phase3_audio.get() and self.phase3_audio_streams:
            streams = self.phase3_audio_streams
            message = (f'阶段 3 混合音轨 · 流 {streams[0]}' if len(streams) == 1 else
                       f'阶段 3 · 游戏流 {streams[0]} / 麦克风流 {streams[1]}')
        elif (isinstance(saved, list) and len(saved) == 1 and video in self.manual_audio_sources
              and type(saved[0]) is int and saved[0] in options):
            streams = saved
            message = f'手选混合音轨 · 流 {streams[0]}'
        elif (isinstance(saved, list) and len(saved) == 2 and saved[0] != saved[1]
              and all(type(index) is int and index in options for index in saved)):
            streams = saved
            message = '手动指定'
        else:
            streams = self.phase3_audio_streams if len(self.phase3_audio_streams) == 2 else list(options)[:2]
            message = '手动指定' if self.phase3_audio_streams else '阶段 3 音轨信息未读取'
        self.audio_source_status.set(message if options else '')
        for box in self.audio_source_boxes:
            box.configure(values=tuple(options.values()))
        self._show_audio_sources(streams)
        mixed = len(streams) == 1 and video in self.manual_audio_sources and saved == streams
        self.mixed_source_box.configure(values=('不手选混合轨', *options.values()))
        self.mixed_source_box.set(options[streams[0]] if mixed else '不手选混合轨')
        self._set_audio_controls()

    def _phase3_audio_changed(self):
        video = self._audio_source_key()
        if self.follow_phase3_audio.get():
            self.use_default_audio.set(False)
            self.manual_audio_sources.discard(video)
        else:
            self.manual_audio_sources.add(video)
        self._refresh_audio_source_preferences()
        self.save_workspace_config()

    def _show_audio_sources(self, streams):
        self.audio_streams = list(streams)
        shown = () if self._using_mixed_audio() else streams
        for position, box in enumerate(self.audio_source_boxes):
            box.set(self.audio_stream_options[shown[position]] if position < len(shown) else '')

    def _audio_source_selected(self, position):
        label = self.audio_source_boxes[position].get()
        index = next(index for index, name in self.audio_stream_options.items() if name == label)
        streams = self.audio_streams.copy()
        other = 1 - position
        if streams[other] == index:
            streams[other] = streams[position]
        streams[position] = index
        self._show_audio_sources(streams)
        video = self._audio_source_key()
        self.audio_sources[video] = streams
        self.manual_audio_sources.add(video)
        self.follow_phase3_audio.set(False)
        self.audio_source_status.set('手动指定')
        self.save_workspace_config()
        if not self.generating:
            self.status.set('音轨来源已保存。请点击“生成预览”应用设置。')

    def _draft_audio_cache_dir(self, video, preview_video):
        tmp = self.workspace / 'tmp'
        # The workspace cache is shared with the analyzed source, including after a move.
        if not preview_video or not Path(preview_video).is_file() or Path(video).samefile(preview_video):
            return tmp
        from pipeline.audio_cache import file_identity

        identity = json.dumps(file_identity(video), sort_keys=True).encode()
        return tmp / 'draft_audio_sources' / hashlib.sha256(identity).hexdigest()[:20]

    def _prepare_draft_audio(self, snapshot):
        if snapshot['use_default_audio']:
            return []
        paths = self._extract_audio_tracks(snapshot['video'], snapshot['audio_streams'],
                                           self._set_generation_status, snapshot.get('audio_cache_dir'))
        if snapshot.get('phase3_mixed_audio'):
            return [{'name': '混合音轨', 'role': 'mixed', 'path': str(paths[0]), 'volume': 1.0}]
        return [{'name': '游戏轨', 'role': 'game', 'path': str(paths[0]), 'volume': snapshot['game_volume'] / 100},
                {'name': '麦克风轨', 'role': 'player', 'path': str(paths[1]), 'volume': snapshot['mic_volume'] / 100}]

    def _extract_audio_tracks(self, video, stream_indexes, progress, cache_dir=None):
        from pipeline.audio_cache import ensure_source_audios
        def report(value):
            message = ('正在检查或等待音轨缓存…' if value is None else
                       f'源音轨：{value:.0f}%（缺失音轨一次读取，未重新编码）')
            self._set_audio_progress(value or 0, message)
        paths = ensure_source_audios(video, cache_dir or self.workspace / 'tmp', stream_indexes, progress=report)
        progress('源音轨已就绪。')
        return paths

    def _set_audio_progress(self, percent, message):
        def update():
            if self.generating:
                self.audio_progress['value'] = percent
                self.status.set(message + ('；设置已更改，本次预览完成后需重新生成。' if self._generation_settings_changed else ''))
        try:
            self.root.after(0, update)
        except (tk.TclError, RuntimeError):
            pass

    def _pick_draft(self):
        p = filedialog.askdirectory(title='选择剪映草稿文件夹')
        if p: self.draft.set(p)

    def _pick_install(self):
        folder = filedialog.askdirectory(title='选择剪映安装目录')
        if folder:
            self.install.set(folder)
            self.font_options = list_fonts(Path(folder))
            self.save_workspace_config()

    def _export_fps(self):
        value = self.fps.get()
        if value not in ('24', '25', '30', '50', '60'):
            raise ValueError('请选择 24、25、30、50 或 60 fps 的草稿帧率。')
        return int(value)

    def _update_target_path(self, *_args):
        try:
            target = self.project_path()
        except (OSError, ValueError):
            self.target_path_text.set('')
            return
        collision = '（已存在，保存前须确认覆盖）' if os.path.lexists(target) else ''
        self.target_path_text.set(f'保存到：{target}{collision}')

    def _apply_export_defaults(self):
        from pipeline.draft_export import default_settings
        try:
            values = default_settings()
            self._applying_defaults = True
            try:
                for field, key in ((self.fps, 'fps'), (self.target_version, 'target_version'),
                                   (self.game_volume, 'game_volume'), (self.mic_volume, 'mic_volume'),
                                   (self.cut_dialogue_audio, 'cut_dialogue_audio'), (self.audio_pre_ms, 'audio_pre_ms'),
                                   (self.audio_post_ms, 'audio_post_ms'), (self.hide_low_volume, 'hide_low_volume'),
                                   (self.low_volume_threshold, 'low_volume_threshold'), (self.cut, 'cut_outside'),
                                   (self.classic_layout, 'classic_layout'), (self.classic_swap_avatars, 'classic_swap_avatars')):
                    field.set(values[key])
                self.use_default_audio.set(values['audio_mode'] == 'default')
                mode = values['audio_mode']
                self.follow_phase3_audio.set(mode == 'auto')
                key = self._audio_source_key()
                if mode == 'mixed' and self.audio_stream_options:
                    choice = self.audio_sources.get(key, [])
                    if len(choice) != 1 or choice[0] not in self.audio_stream_options:
                        self.audio_sources[key] = [next(iter(self.audio_stream_options))]
                elif mode == 'split' and len(self.audio_sources.get(key, [])) == 1:
                    self.audio_sources.pop(key, None)
                self._phase3_audio_changed()
                if root := values['draft_root']:
                    self.draft.set(root)
                if install := values['install']:
                    self.install.set(install)
                    self.font_options = list_fonts(Path(install))
            finally:
                self._applying_defaults = False
            self.save_workspace_config()
            self._load_layout_fields()
            self._load_style_fields()
            self.status.set('已应用全局导出默认值，可继续调整本项目参数。')
        except (OSError, ValueError, tk.TclError) as exc:
            messagebox.showerror('导出设置读取失败', str(exc))

    def _reload_profile_options(self):
        from pipeline.player_profiles import load_profiles
        self.profile_options = {'项目设置 / 默认配置': ''}
        try:
            profiles = load_profiles()
            self.profile_options.update({f'{int(slot):02d} · {profile["name"]}': slot
                for slot, profile in sorted(profiles.items(), key=lambda pair: int(pair[0]))
                if profile['players'] or profile['expression_directory']})
        except (OSError, ValueError, KeyError) as exc:
            self.status.set(f'无法读取玩家配置：{exc}')
        self.player_profile_box.configure(values=tuple(self.profile_options))
        current = next((label for label, slot in self.profile_options.items()
                        if slot == self.player_profile_id.get()), next(iter(self.profile_options)))
        self.player_profile_label.set(current)
        self.player_profile_id.set(self.profile_options[current])

    def _export_profile_changed(self, _event=None):
        self.player_profile_id.set(self.profile_options.get(self.player_profile_label.get(), ''))
        self.save_workspace_config()
        if self.preview_data:
            self.parse_preview(self.preview_data)

    def _cover_track_key(self):
        path = self.preview.get().strip()
        if path and self.preview_track_id:
            absolute = Path(path).expanduser().resolve()
            try:
                path = absolute.relative_to(self.workspace).as_posix()
            except ValueError:
                path = str(absolute)
            return f'{path}:{self.preview_track_id}'
        return ''

    def _capture_cover_options(self):
        return {'cover_mode': self.cover_mode.get(), 'cover_image': self.cover_image.get(),
                'cover_time': self.cover_time.get(), 'custom_cover': deepcopy(self.custom_cover)}

    def _restore_cover_options(self):
        saved = self.track_cover_options.get(self._cover_track_key()) or {}
        self.cover_mode.set(saved.get('cover_mode', 'auto'))
        self.cover_image.set(saved.get('cover_image', ''))
        self.cover_time.set(saved.get('cover_time', '0'))
        self.custom_cover = deepcopy(saved.get('custom_cover'))

    def save_config(self):
        try:
            value = self.draft.get().strip()
            if not value:
                raise ValueError('请填写剪映项目配置目录')
            settings = json.loads(SETTINGS.read_text(encoding='utf-8')) if SETTINGS.exists() else {}
            settings['draft_root'] = value
            SETTINGS.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding='utf-8')
            self.save_workspace_config()
            self.status.set('剪映项目配置目录已保存。')
        except Exception as exc:
            messagebox.showerror('保存配置失败', str(exc))

    def save_workspace_config(self):
        if self._applying_defaults:
            return
        self.workspace.mkdir(parents=True, exist_ok=True)
        people = dict(self.local_settings.get('people', {}))
        directories = {person: value.get().strip() for person, value in self.person_dirs.items()}
        for person, folder in getattr(self, 'inherited_person_dirs', {}).items():
            if directories.get(person) == folder:
                directories[person] = ''
        companion_directories = {p: var.get().strip() for p, var in self.companion_dirs.items()}
        for person, folder in self.inherited_companion_dirs.items():
            if companion_directories.get(person) == folder:
                companion_directories[person] = ''
        people.update({p: {'enabled': self.person_selected[p].get(),
                           'expression_directory': path,
                           'gif_directory': path,  # backward-compatible settings key
                           'companion_expression_directory': companion_directories[p],
                           'companion_directory_configured': bool(companion_directories[p]),
                           'positions': [side for side, flag in self.person_positions.get(p, {}).items() if flag.get()],
                           **{key: var.get() for key, var in self.person_layout_vars.get(p, {}).items()}}
                       for p, path in directories.items()})
        data = {**self.local_settings, 'draft_root': self.draft.get().strip(), 'install': self.install.get().strip(),
                'fps': self.fps.get(), 'player_profile_id': self.player_profile_id.get(),
                'project_name': self.name.get().strip(),
                'project_name_base': self.project_name_base,
                'project_track_suffix': self.project_track_suffix,
                'video': self.video.get().strip(), 'preview': self.preview.get().strip(),
                'preview_track_id': self.preview_track_id,
                'game_volume': self.game_volume.get().strip(),
                'mic_volume': self.mic_volume.get().strip(),
                'audio_sources': dict(self.audio_sources),
                'manual_audio_sources': sorted(self.manual_audio_sources),
                'use_default_audio': self.use_default_audio.get(),
                'cut_dialogue_audio': self.cut_dialogue_audio.get(),
                'audio_pre_ms': self.audio_pre_ms.get().strip(),
                'audio_post_ms': self.audio_post_ms.get().strip(),
                'classic_layout': self.classic_layout.get(),
                'classic_swap_avatars': self.classic_swap_avatars.get(),
                'hide_low_volume': self.hide_low_volume.get(),
                'low_volume_threshold': self.low_volume_threshold.get().strip(),
                'cut_outside': self.cut.get(),
                'cover_image': self.cover_image.get().strip(),
                'cover_time': self.cover_time.get().strip(),
                'cover_mode': self.cover_mode.get(),
                'custom_cover': self.custom_cover,
                'people': people}
        data['layout_positions'] = self.layout_positions
        data['subtitle_style'] = self.subtitle_style
        data['person_styles'] = self.person_styles
        data['target_version'] = self.target_version.get()
        if key := self._cover_track_key():
            self.track_cover_options[key] = self._capture_cover_options()
        data['track_cover_options'] = self.track_cover_options
        if self.generating and data != self.local_settings:
            self._generation_settings_changed = True
            self.status.set('设置已保存；本次生成使用旧设置，完成后请重新生成，避免覆盖当前设置。')
        self.workspace_config.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        self.local_settings = data
        self.pending = self.pending_report = None

    def close(self):
        if self.saving:
            self.status.set('正在写入并登记草稿，完成后才能关闭。')
            return
        for editor in self._cover_editors.values():
            if editor.winfo_exists():
                editor.close()
                if editor.winfo_exists():
                    return
        try:
            self.save_workspace_config()
        except OSError as exc:
            messagebox.showerror('保存工作区配置失败', str(exc))
            return
        if self._animation_job is not None:
            self.root.after_cancel(self._animation_job)
        self.root.destroy()

    def _project_name_edited(self, *_args):
        if self._updating_project_name:
            return
        current = self.name.get().strip()
        suffix = self.project_track_suffix
        if suffix and current.endswith(suffix):
            current = current[:-len(suffix)].rstrip()
        self.project_name_base = current

    def _set_project_name_for_track(self, track, tracks):
        base = self.project_name_base.strip()
        if not base:
            base = self.name.get().strip()
        index = next((i for i, item in enumerate(tracks, 1)
                      if item.get('id') == track.get('id')), 1)
        track_name = str(track.get('name') or '未命名预览')
        safe_name = ''.join('_' if c in '<>:"/\\|?*' else c for c in track_name).strip(' .')
        suffix = f' - 轨道{index} {safe_name or "未命名预览"}'
        self.project_track_suffix = suffix
        self._updating_project_name = True
        try:
            self.name.set(base + suffix)
        finally:
            self._updating_project_name = False

    def project_path(self):
        name = self.name.get().strip()
        if (not name or name.endswith('.') or PureWindowsPath(name).is_reserved() or Path(name).name != name
                or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name)):
            raise ValueError('请输入有效的项目名称')
        root_text = self.draft.get().strip()
        if not root_text:
            raise ValueError('请选择剪映草稿目录')
        root = Path(root_text).expanduser().resolve()
        if not root.is_dir():
            raise FileNotFoundError(f'剪映项目目录不存在：{root}')
        return root / name

    @staticmethod
    def _version_for_values(mode, root, install):
        if mode == '9.0.1':
            return {'app_version': '9.0.1', 'new_version': '143.0.0', 'version': 360000}
        return detect_local_draft_version(root, Path(install).expanduser())

    def _version_reference(self):
        return self._version_for_values(self.target_version.get(), self.draft.get().strip(), self.install.get().strip())

    def create_project(self):
        if self.generating or self.saving:
            return
        try:
            ensure_jianying_closed()
            from pyJianYingDraft import DraftFolder, VideoMaterial
            from pyJianYingDraft.draft_registration import DraftFolderRegistration
            project = self.project_path()
            if project.exists():
                self.status.set(f'项目已存在，请点击“解析”：{project}')
                return
            video = self.video.get().strip()
            if not video or not Path(video).is_file():
                raise FileNotFoundError('请先在主界面选择存在的视频文件')
            material = VideoMaterial(video)
            root = project.parent
            user_data = root.parent.parent if root.name == 'com.lveditor.draft' and root.parent.name == 'Projects' else None
            folder = DraftFolder(str(root), user_data_path=str(user_data) if user_data else None)
            # The configured C: Projects path is a junction to D:. DraftFolder's
            # registration compares normalized strings, so prune any old C:/D:
            # alias for this not-yet-created project before it registers the new
            # canonical path; otherwise Jianying can show two cards.
            registration = DraftFolderRegistration(
                str(root), user_data_path=str(user_data) if user_data else None)
            if registration.has_available_user_data_path():
                payload = registration.read_root_meta_payload()
                entries = payload['all_draft_store']
                stale_ids = {str(item.get('draft_id')) for item in entries
                             if isinstance(item, dict) and item.get('draft_id')
                             and same_draft_folder(item, project)}
                kept = [item for item in entries if not same_draft_folder(item, project)]
                if len(kept) != len(entries):
                    payload['all_draft_store'] = kept
                    registration.write_root_meta_info(payload)
                    registration.remove_stale_draft_folder_mappings(stale_ids)
            script = folder.create_draft(project.name, material.width, material.height, fps=self._export_fps())
            ref = self._version_reference()
            apply_local_version(script.content, ref)
            meta_path = project / 'draft_meta_info.json'
            initial_meta = json.loads(meta_path.read_text(encoding='utf-8'))
            initial_meta['draft_new_version'] = ref['new_version']
            meta_path.write_text(json.dumps(initial_meta, ensure_ascii=False), encoding='utf-8')
            script.save()
            # pyJianYingDraft's blank template targets Jianying 9.0.1 / 143.0.0;
            # restamp the freshly written draft with this installation's version.
            from pyJianYingDraft import DraftCryptoConfig, JianyingDraftCryptoCodec
            from pyJianYingDraft.draft_codec import load_json_object_with_codec
            codec = JianyingDraftCryptoCodec(DraftCryptoConfig(jy_install_dir=Path(self.install.get().strip()).expanduser()))
            ref = self._version_reference()
            for name in ('draft_info.json', 'draft_content.json'):
                main = project / name
                if not main.is_file():
                    continue
                content, encrypted = load_json_object_with_codec(main, content_codec=codec)
                apply_local_version(content, ref)
                raw = json.dumps(content, ensure_ascii=False)
                main.write_bytes(codec.encode(raw) if encrypted else raw.encode('utf-8'))
            meta_path = project / 'draft_meta_info.json'
            if meta_path.is_file():
                meta, meta_encrypted = load_json_object_with_codec(meta_path, content_codec=codec)
                meta['draft_new_version'] = ref['new_version']
                meta_text = json.dumps(meta, ensure_ascii=False)
                meta_path.write_bytes(codec.encode(meta_text) if meta_encrypted
                                      else meta_text.encode('utf-8'))
            self.save_workspace_config()
            self.status.set(f'已新建空草稿：{project}；点击“解析”读取。')
        except Exception as exc:
            messagebox.showerror('新建项目失败', str(exc))

    def _pick_preview(self):
        p = filedialog.askopenfilename(title='选择预览轨道 JSON', filetypes=[('JSON', '*.json')])
        if not p:
            return
        if Path(p).resolve() != Path(self.preview.get()).resolve():
            self.save_workspace_config()
            self._cover_request_id += 1
            self.preview.set(p)
            self.preview_track_id = ''
            self.parse_preview(restore_cover=True)
        else:
            self.parse_preview()

    def validate(self):
        try:
            from pyJianYingDraft import DraftCryptoConfig, JianyingDraftCryptoCodec
            from pyJianYingDraft.draft_codec import load_json_object_with_codec
            folder = self.project_path()
            main = next((folder / n for n in ('draft_content.json', 'draft_info.json')
                         if (folder / n).is_file()), None)
            if main is None: raise FileNotFoundError('找不到剪映草稿主文件')
            codec = JianyingDraftCryptoCodec(DraftCryptoConfig(jy_install_dir=Path(self.install.get().strip()).expanduser()))
            data, _ = load_json_object_with_codec(main, content_codec=codec)
            mats = data.get('materials', {}).get('videos', [])
            paths = sorted({m.get('path', '') for m in mats if m.get('path') and
                            Path(m['path']).suffix.lower() not in ('.gif', '.png', '.jpg', '.jpeg')})
            if self.video.get() and self.video.get() not in paths:
                paths.insert(0, self.video.get())
            self.video_box['values'] = paths
            if not self.video.get() and paths:
                self.video.set(paths[0])
            self.template = data
            self._refresh_cover_preview()
            self._draw_layout_canvas()
            self._show_template_defaults(data)
            self.save_workspace_config()
            self.status.set(f'草稿可解析：{len(data.get("tracks", []))} 条轨道，{len(paths)} 个视频素材。')
        except Exception as exc:
            messagebox.showerror('草稿验证失败', str(exc))

    def _show_template_defaults(self, data):
        mats = {m['id']: m for key in ('videos', 'texts')
                for m in data.get('materials', {}).get(key, [])}
        lines = []
        for t in data.get('tracks', []):
            if t.get('type') == 'text' and t.get('segments'):
                seg = t['segments'][0]
                m = mats.get(seg.get('material_id'), {})
                try:
                    rich = json.loads(m.get('content', '{}'))
                    lines.append(f'字幕模板：{rich.get("text", "")}')
                except Exception: pass
            elif t.get('type') == 'video' and t.get('segments'):
                seg = t['segments'][0]
                m = mats.get(seg.get('material_id'), {})
                if str(m.get('path', '')).lower().endswith('.gif'):
                    pos = seg.get('clip', {}).get('transform', {})
                    side = '左下' if float(pos.get('x', 0)) < 0 else '右下'
                    lines.append(f'{side}表情模板：{m.get("material_name")}')
        self.log.delete('1.0', 'end')
        self.log.insert('end', '\n'.join(lines) or '草稿中未找到文字或 GIF 模板。')

    def _edit_global_players(self):
        from pipeline.player_profiles import default_profile_slot
        if edit_player_settings(self.root, profile_slot=int(self.player_profile_id.get() or default_profile_slot() or 1)):
            self._reload_profile_options()
            if self.preview_data:
                self.parse_preview(self.preview_data)

    def parse_preview(self, data=None, *, restore_cover=False):
        try:
            from pipeline.build_jianying import load_preview_for_draft, speaker_key
            self.preview_data = data if data is not None else load_preview_for_draft(Path(self.preview.get()))
            if self.audio_stream_options:
                self._refresh_audio_source_preferences()
            tracks = self.preview_data.get('tracks', [])
            self._refresh_preview_track_choices(tracks)
            selected_track = next((track for track in tracks
                                   if track.get('id') == self.preview_track_id), None)
            if selected_track is None:
                raise ValueError('请选择有效的预览轨道')
            if restore_cover:
                self._restore_cover_options()
            self._set_project_name_for_track(selected_track, tracks)
            from pipeline.player_profiles import export_profile, profile_directories, selected_profile
            selected_profile_slot = export_profile(self.player_profile_id.get())
            settings = selected_profile()
            from pipeline.draft_export import person_folders
            speakers, player_names = {}, {}
            for clip in selected_track.get('clips', []):
                if clip.get('track') != 'voice':
                    continue
                key = speaker_key(clip)
                player_id = clip.get('player_id')
                if player_id is None or player_id == '':
                    label = f'未分配（{clip.get("sub") or "unknown"}）'
                else:
                    label = f'{clip.get("player_name") or "未命名"}（{player_id}）'
                if key not in speakers or speakers[key].startswith('未命名'):
                    speakers[key] = label
                    player_names[key] = clip.get('player_name', '')
            if self.person_dirs:
                self.save_workspace_config()
            people = sorted(speakers)
            self.person_labels = {speakers[p]: p for p in people}
            self.people = people
            for w in self.people_frame.winfo_children(): w.destroy()
            self.person_dirs = {}
            self.inherited_person_dirs = {}
            self.inherited_companion_dirs = {}
            self.companion_dirs = {}
            self.person_selected = {}
            self.person_positions = {}
            self.person_layout_vars = {}
            self.person_side_boxes = {}
            self.avatar_position_checks = {}
            self.classic_side_vars = {}
            self.text_slot_boxes = []
            for col, title in enumerate(('说话人', '陪伴', '水平翻转', '表情文件夹（PNG 按配置名称）', '', '轨道位置', '画布布局')):
                ttk.Label(self.people_frame, text=title).grid(row=0, column=col, sticky='w', padx=5)
            legacy_companion_default = str(Path.home() / 'Downloads' / 'Companion' / 'Boy')
            for i, person in enumerate(people):
                saved = self.local_settings.get('people', {}).get(person, {})
                folders = person_folders(person, player_names[person], saved, {}, selected_profile_slot, settings)
                saved_directory = saved.get('expression_directory') or saved.get('gif_directory', '')
                if (not saved_directory and person.startswith(('player:', 'unassigned:player'))
                        and folders['expression_directory']):
                    saved_directory = str(resolve_expression_directory(folders['expression_directory']))
                    self.inherited_person_dirs[person] = saved_directory
                folder = resolve_expression_directory(saved_directory)
                var = tk.StringVar(value=str(folder) if folder else '')
                self.person_dirs[person] = var
                saved_companion_directory = saved.get('companion_expression_directory') or ''
                # Older versions saved the generated path even if no folder was chosen.
                if (saved_companion_directory == legacy_companion_default
                        and not saved.get('companion_directory_configured')):
                    saved_companion_directory = ''
                if not saved_companion_directory and selected_profile_slot:
                    saved_companion_directory = profile_directories(selected_profile_slot, player_names[person])[1]
                    if saved_companion_directory:
                        self.inherited_companion_dirs[person] = saved_companion_directory
                companion_dir = tk.StringVar(value=saved_companion_directory)
                self.companion_dirs[person] = companion_dir
                companion = tk.BooleanVar(value=saved.get('companion', False))
                custom_avatar = tk.BooleanVar(value=saved.get('custom_avatar_position', False))
                enabled = tk.BooleanVar(value=saved.get('enabled', person.startswith('player:') or person == 'unassigned:player'))
                self.person_selected[person] = enabled
                flip_horizontal = tk.BooleanVar(value=saved.get(
                    'flip_horizontal', saved.get('flip_vertical', False)))
                positions = saved.get('positions', ['left', 'right'])
                pos = {'left': tk.BooleanVar(value='left' in positions), 'right': tk.BooleanVar(value='right' in positions)}
                self.person_positions[person] = pos
                row = i + 1
                ttk.Checkbutton(self.people_frame, text=speakers[person], variable=enabled,
                                command=self._players_changed).grid(row=row, column=0, sticky='w', padx=6, pady=4)
                ttk.Checkbutton(self.people_frame, variable=flip_horizontal,
                                command=lambda: (self.save_workspace_config(), self._draw_layout_canvas())
                                ).grid(row=row, column=2, padx=5)
                directory_entry = ttk.Entry(self.people_frame, textvariable=companion_dir if companion.get() else var)
                directory_entry.grid(row=row, column=3, sticky='ew', padx=6)
                ttk.Checkbutton(self.people_frame, variable=companion,
                                command=lambda p=person, entry=directory_entry: self._toggle_companion(p, entry)
                                ).grid(row=row, column=1, padx=5)
                ttk.Button(self.people_frame, text='选择 PNG 文件夹',
                           command=lambda p=person, label=speakers[person]: self._pick_person_directory(p, label)
                           ).grid(row=row, column=4, padx=4)
                gif_slot = tk.StringVar(value=saved.get('gif_slot', 'left' if i % 2 == 0 else 'right'))
                gif_key, text_key = f'gif_person_{person}', f'text_person_{person}'
                old_text = saved.get('text_slot', 'center')
                for key, base in ((gif_key, 'gif_' + gif_slot.get()),
                                  (text_key, 'text_' + old_text)):
                    if key not in self.layout_positions:
                        self.layout_positions[key] = json.loads(json.dumps(
                            self.layout_positions.get(base, self.layout_positions['text_center'])))
                text_slot = tk.StringVar(value=text_key.removeprefix('text_'))
                gif_layout = tk.StringVar(value=gif_key)
                self.person_layout_vars[person] = {'gif_slot': gif_slot, 'text_slot': text_slot,
                                                  'gif_layout': gif_layout,
                                                  'flip_horizontal': flip_horizontal,
                                                  'companion': companion,
                                                  'custom_avatar_position': custom_avatar}
                slot_box = ttk.Combobox(self.people_frame, textvariable=gif_slot, state='readonly', width=9,
                                       values=('left', 'right'))
                slot_box.grid(row=row, column=5, padx=4)
                self.person_side_boxes[person] = slot_box
                self.classic_side_vars[person] = tk.StringVar()
                slot_box.bind('<<ComboboxSelected>>', lambda _e: (self._load_layout_fields(), self.save_workspace_config()))
                layout_actions = ttk.Frame(self.people_frame)
                layout_actions.grid(row=row, column=6, padx=4, sticky='w')
                ttk.Button(layout_actions, text='调整表情 / 字幕',
                           command=lambda label=speakers[person]: self._edit_person(label)).pack(side='left')
                self.avatar_position_checks[person] = ttk.Checkbutton(
                    layout_actions, text='自定义头像位置', variable=custom_avatar,
                    command=lambda label=speakers[person]: self._avatar_position_changed(label))
                var.trace_add('write', lambda *_args: self._person_assets_changed())
                companion_dir.trace_add('write', lambda *_args: self._person_assets_changed())
            self._bind_draft_settings_wheel(self.people_frame)
            self.style_scope_box['values'] = ('通用字幕', *self.person_labels)
            self.person_preview_box['values'] = ('所有勾选玩家', *self.person_labels)
            if self.preview_person.get() not in self.person_preview_box['values']:
                self.preview_person.set(next(iter(self.person_labels), ''))
            self._choose_person()
            self.save_workspace_config()
            self.status.set(f'当前预览：{selected_track.get("name", "未命名")}；解析到 {len(people)} 位说话人，'
                            f'包含 {len(selected_track.get("clips", []))} 个区间。')
            self._refresh_cover_preview()
            return True
        except Exception as exc:
            messagebox.showerror('预览解析失败', str(exc))
            return False

    def _refresh_preview_track_choices(self, tracks):
        if not isinstance(tracks, list) or not tracks:
            raise ValueError('预览 JSON 中没有预览轨道')
        name_counts = {}
        for track in tracks:
            name = str(track.get('name') or '未命名预览')
            name_counts[name] = name_counts.get(name, 0) + 1
        options = {}
        for index, track in enumerate(tracks, 1):
            track_id = track.get('id')
            if not isinstance(track_id, str) or not track_id:
                continue
            name = str(track.get('name') or '未命名预览')
            display = f'{index}. {name}'
            if name_counts[name] > 1:
                display += f' · {track_id[-6:]}'
            options[display] = track_id
        if not options:
            raise ValueError('预览文件中没有有效的预览轨道编号')
        self.preview_track_options = options
        self.preview_track_box['values'] = tuple(options)
        if self.preview_track_id not in options.values():
            self.preview_track_id = next(iter(options.values()))
        self.preview_track_var.set(next(label for label, track_id in options.items()
                                        if track_id == self.preview_track_id))

    def _preview_track_changed(self, _event=None):
        try:
            self.save_workspace_config()
            self.preview_track_id = self.preview_track_options.get(self.preview_track_var.get(), '')
            self._cover_request_id += 1
            self._restore_cover_options()
            self.parse_preview()
        except Exception as exc:
            messagebox.showerror('切换预览轨道失败', str(exc))

    def _players_changed(self):
        current = self._current_person()
        if current and not self.person_selected[current].get():
            label = next((label for label, p in self.person_labels.items()
                          if self.person_selected[p].get()), None)
            if label:
                self.preview_person.set(label)
        self.save_workspace_config()
        self._load_layout_fields()

    def _edit_person(self, label):
        self.preview_person.set(label)
        self._choose_person()
        self.style_scope.set(label)
        self._load_style_fields()

    def _avatar_position_changed(self, label):
        self.drag_item = None
        self._edit_person(label)
        self.save_workspace_config()

    def _toggle_companion(self, person, entry):
        directory = self._person_directory(person)
        entry.configure(textvariable=directory)
        self._person_assets_changed()
        if self._is_companion(person) and not directory.get().strip():
            self.status.set('请点击「选择 PNG 文件夹」，为此说话人选择陪伴表情素材。')

    def _pick_person_directory(self, person, label):
        directory = filedialog.askdirectory(title='选择此人的表情 PNG 文件夹')
        if directory:
            self._edit_person(label)
            self._person_directory(person).set(directory)
            if not self._expression_frames(person):
                self.status.set('该文件夹中没有配置表情对应的 PNG，或文件无法读取；请检查表情配置名称。')

    def _person_assets_changed(self):
        self._gif_frame = 0
        self._draw_layout_canvas()
        self.save_workspace_config()

    def selected_track_id(self):
        if not self.preview_data or not self.preview_data.get('tracks'):
            raise ValueError('请先解析预览 JSON')
        if not any(track.get('id') == self.preview_track_id
                   for track in self.preview_data['tracks']):
            raise ValueError('请在“草稿使用预览”中选择一条有效轨道')
        return self.preview_track_id

    def generate(self):
        if self.generating or self.saving:
            return
        try:
            from pipeline.build_jianying import load_preview_for_draft
            latest_preview = load_preview_for_draft(Path(self.preview.get()))
            if latest_preview != self.preview_data and not self.parse_preview(latest_preview):
                return
            if not self.preview_data: return
            fps = self._export_fps()
            video = self.video.get().strip()
            if not video or not Path(video).is_file():
                raise FileNotFoundError('请选择有效的主视频素材，然后生成预览。')
            audio_cache_dir = self._draft_audio_cache_dir(video, self.preview_data.get('video'))
            self._collect_style()
            if self.audio_stream_options:
                self._refresh_audio_source_preferences()
            elif not self.use_default_audio.get() and not self.audio_streams:
                self._refresh_audio_streams()
            phase3_mixed = not self.use_default_audio.get() and self._using_mixed_audio()
            split_audio = not self.use_default_audio.get() and not phase3_mixed
            game_volume = mic_volume = 100
            audio_pre_ms = audio_post_ms = 0
            if self.cut_dialogue_audio.get() and split_audio:
                audio_pre_ms, audio_post_ms = float(self.audio_pre_ms.get()), float(self.audio_post_ms.get())
                if not all(math.isfinite(v) and 0 <= v <= 10000 for v in (audio_pre_ms, audio_post_ms)):
                    raise ValueError('音频前后扩展必须在 0–10000 毫秒之间。')
            low_volume_threshold = None
            if self.hide_low_volume.get():
                low_volume_threshold = float(self.low_volume_threshold.get())
                if not math.isfinite(low_volume_threshold) or not -120 <= low_volume_threshold <= 0:
                    raise ValueError('低音量阈值必须在 -120–0 dBFS 之间。')
                if not split_audio:
                    raise ValueError('低音量对话筛选需要独立的游戏轨和麦克风轨。请改用分轨来源或关闭低音量筛选。')
            if split_audio:
                if len(self.audio_streams) != 2:
                    raise ValueError(self.audio_stream_error or
                                     '主视频需要至少两条独立音轨。单条音轨可勾选“使用默认音轨”。')
                if self.audio_streams[0] == self.audio_streams[1]:
                    raise ValueError('请为游戏轨和麦克风轨选择不同的源音轨。')
                try:
                    game_volume = int(self.game_volume.get())
                    mic_volume = int(self.mic_volume.get())
                except ValueError as exc:
                    raise ValueError('游戏音量和麦克风音量请输入 0–200 的整数百分比。') from exc
                if not 0 <= game_volume <= 200 or not 0 <= mic_volume <= 200:
                    raise ValueError('游戏音量和麦克风音量范围为 0–200%。')
        except Exception as exc:
            self._show_generation_error(exc)
            return

        snapshot = {
            'video': video,
            'fps': fps,
            'version': self.target_version.get(),
            'draft_root': self.draft.get().strip(),
            'install': self.install.get().strip(),
            'preview': json.loads(json.dumps(self.preview_data)),
            'track_id': self.selected_track_id(),
            'cut_outside': self.cut.get(),
            'audio_streams': tuple(self.audio_streams),
            'audio_cache_dir': audio_cache_dir,
            'phase3_mixed_audio': phase3_mixed,
            'audio_source_status': self.audio_source_status.get(),
            'use_default_audio': self.use_default_audio.get(),
            'cut_dialogue_audio': self.cut_dialogue_audio.get() and not phase3_mixed,
            'audio_pre_ms': audio_pre_ms,
            'audio_post_ms': audio_post_ms,
            'game_volume': game_volume,
            'mic_volume': mic_volume,
            'low_volume_threshold': low_volume_threshold,
            'classic_layout': self.classic_layout.get(),
            'classic_swap_avatars': self.classic_swap_avatars.get(),
            'layout_positions': json.loads(json.dumps(self._effective_layout_positions())),
            'subtitle_style': json.loads(json.dumps(CLASSIC_SUBTITLE_STYLE if self.classic_layout.get() else self.subtitle_style)),
            'emotion_dirs': {p: self._person_directory(p).get().strip() for p in self.people},
            'selected_people': {p for p, v in self.person_selected.items() if v.get()},
            'speaker_positions': {p: [side for side, var in pos.items() if var.get()]
                                  for p, pos in self.person_positions.items()},
            'speaker_layouts': {p: {**cfg,
                                    'subtitle_style': CLASSIC_SUBTITLE_STYLE if self.classic_layout.get() else self.person_styles.get(p)}
                                for p, cfg in self._effective_speaker_layouts().items()},
            'template_identity': {k: self.template[k] for k in ('id', 'name')
                                  if self.template and k in self.template},
            'color': self.style_color.get(),
            'settings_state': self._generation_state(),
            'config_bytes': self.workspace_config.read_bytes() if self.workspace_config.is_file() else None,
        }
        self._generation_settings_changed = False
        self.audio_progress['value'] = 0
        self.generating = True
        self.pending = self.pending_report = None
        self.generate_button.configure(state='disabled')
        self.save_button.configure(state='disabled')
        self.status.set('正在准备草稿预览；缓存的音轨会直接复用。')
        threading.Thread(target=self._generate_worker, args=(snapshot,), daemon=True).start()

    def _generate_worker(self, snapshot):
        try:
            from pipeline.build_jianying import build_content, create_blank_template
            video = snapshot['video']
            self._set_generation_status('读取草稿版本和视频资料…')
            snapshot['reference'] = self._version_for_values(snapshot['version'], snapshot['draft_root'], snapshot['install'])
            self._set_generation_status('准备音轨与缓存…')
            template = create_blank_template(video, snapshot['layout_positions'],
                                             snapshot['subtitle_style'], fps=snapshot['fps'],
                                             version_reference=snapshot['reference'])
            template.update(snapshot['template_identity'])
            audio_tracks = self._prepare_draft_audio(snapshot)
            default_subtitles = not snapshot['selected_people']
            selected_people = snapshot['selected_people']
            if default_subtitles:
                from pipeline.build_jianying import speaker_key
                selected_track = next(t for t in snapshot['preview']['tracks'] if t['id'] == snapshot['track_id'])
                selected_people = {speaker_key(c) for c in selected_track['clips'] if c.get('track') == 'voice'}
            self._set_generation_status('组装画面、字幕和音频…')
            pending, report = build_content(
                template, snapshot['preview'], snapshot['track_id'],
                cut_outside=snapshot['cut_outside'], audio_tracks=audio_tracks,
                audio_cache_dir=snapshot.get('audio_cache_dir', self.workspace / 'tmp'),
                cut_dialogue_audio=snapshot.get('cut_dialogue_audio', True),
                audio_pre_ms=snapshot.get('audio_pre_ms', 150),
                audio_post_ms=snapshot.get('audio_post_ms', 250),
                low_volume_threshold=snapshot.get('low_volume_threshold'),
                emotion_dirs={} if default_subtitles else snapshot['emotion_dirs'],
                selected_people=selected_people,
                speaker_positions=snapshot['speaker_positions'],
                speaker_layouts={} if default_subtitles else snapshot['speaker_layouts'],
                layout_positions=snapshot['layout_positions'],
                subtitle_style=snapshot['subtitle_style'],
                version_reference=snapshot['reference'], allow_empty_voice=True)
            if default_subtitles:
                report['missing_emotions'] = []
            result = (pending, report, snapshot)
            error = None
        except Exception as exc:
            result, error = None, exc
        try:
            self.root.after(0, lambda: self._finish_generation(result, error))
        except tk.TclError:
            pass

    def _set_generation_status(self, message):
        try:
            self.root.after(0, lambda text=message: self.status.set(
                text + ('；设置已更改，本次预览完成后需重新生成。' if self._generation_settings_changed else '')) if self.generating else None)
        except (tk.TclError, RuntimeError):
            pass

    def _generation_state(self):
        return json.dumps({
            'video': self.video.get(), 'preview': self.preview.get(), 'track': self.preview_track_id,
            'name': self.name.get(), 'draft': self.draft.get(), 'cut': self.cut.get(),
            'game': self.game_volume.get(), 'mic': self.mic_volume.get(), 'default_audio': self.use_default_audio.get(),
            'audio_streams': self.audio_streams,
            'follow_phase3_audio': self.follow_phase3_audio.get(),
            'phase3_audio_streams': self.phase3_audio_streams,
            'cut_dialogue_audio': self.cut_dialogue_audio.get(),
            'audio_pre_ms': self.audio_pre_ms.get(), 'audio_post_ms': self.audio_post_ms.get(),
            'hide_low_volume': self.hide_low_volume.get(), 'low_volume_threshold': self.low_volume_threshold.get(),
            'classic_layout': self.classic_layout.get(),
            'classic_swap_avatars': self.classic_swap_avatars.get(),
            'positions': self.layout_positions, 'subtitle': self.subtitle_style, 'person_styles': self.person_styles,
            'people': {p: {'directory': self._person_directory(p).get(), 'selected': self.person_selected[p].get(),
                           'positions': {k: v.get() for k, v in self.person_positions.get(p, {}).items()},
                           'layout': {k: v.get() for k, v in self.person_layout_vars.get(p, {}).items()}}
                       for p in self.person_dirs},
            'version': self.target_version.get(), 'install': self.install.get(), 'fps': self.fps.get(),
            'player_profile_id': self.player_profile_id.get(), 'cover_options': self._capture_cover_options(),
        }, ensure_ascii=False, sort_keys=True)

    def _show_generation_error(self, error):
        guidance = generation_error_guidance(error)
        self.status.set('预览生成失败，请按下方操作指引处理后重新生成。')
        self.log.delete('1.0', 'end')
        self.log.insert('end', guidance + '\n\n技术信息（反馈时可复制）：\n' + str(error))
        messagebox.showerror('生成失败 · 操作指引', guidance)

    def _finish_generation(self, result, error):
        self.generating = False
        self.generate_button.configure(state='normal')
        self.save_button.configure(state='normal')
        if error is not None:
            self.pending = self.pending_report = None
            self._show_generation_error(error)
            return
        _, _, snapshot = result
        config_bytes = self.workspace_config.read_bytes() if self.workspace_config.is_file() else None
        if (self._generation_settings_changed or config_bytes != snapshot['config_bytes']
                or self._generation_state() != snapshot['settings_state']):
            self.pending = self.pending_report = None
            self.status.set('提取完成，但生成期间设置已更改；新设置已保留，请重新生成预览后再保存草稿。')
            messagebox.showwarning('设置已更改', '生成期间界面设置或配置文件发生变化。旧预览不会覆盖当前设置，请重新生成预览。')
            return
        self.pending, self.pending_report, snapshot = result
        self.pending_snapshot = snapshot
        report = self.pending_report
        if snapshot['use_default_audio']:
            audio_summary = '使用视频默认音轨'
            audio_detail = ('视频默认音频已按同步设置放置在独立音轨。' if report.get('default_audio_detached')
                            else '视频默认音频随视频片段保留。')
        elif snapshot.get('phase3_mixed_audio'):
            audio_summary = snapshot.get('audio_source_status') or f'混合音轨 · 源流 {snapshot["audio_streams"][0]}'
            audio_detail = '混音完整随场景保留。'
        else:
            audio_summary = (f'游戏轨取源流 {snapshot["audio_streams"][0]}（{snapshot["game_volume"]}%） / '
                             f'麦克风轨取源流 {snapshot["audio_streams"][1]}（{snapshot["mic_volume"]}%）')
            if snapshot.get('audio_source_status', '').startswith('阶段 3 ·'):
                audio_summary += ' · 跟随阶段 3'
            audio_detail = (f'麦克风按对白裁剪，前扩展 {snapshot.get("audio_pre_ms", 150):g} 毫秒、'
                            f'后扩展 {snapshot.get("audio_post_ms", 250):g} 毫秒。'
                            if snapshot.get('cut_dialogue_audio', True) else '麦克风完整随场景保留。')
        lines = [f'目标剪映版本：{snapshot["reference"]["app_version"]}（草稿格式 {snapshot["reference"]["new_version"]}）',
                 ('布局：经典布局（预设字幕，头像可按人物自定义）' if snapshot.get('classic_layout') else '布局：自定义'),
                 f'模式：{"只保留场景区间" if snapshot["cut_outside"] else "保留完整视频"}',
                 f'草稿音轨：{audio_summary}',
                 audio_detail,
                 f'生成对话：{report["dialogue_count"]} 条',
                 f'生成 PNG 表情：{report["png_segment_count"]} 个',
                 f'主视频片段：{report["main_segment_count"]} 段',
                 f'新草稿时长：{self.pending["duration"] / 1e6:.3f} 秒',
                 ('字幕样式：跟随草稿模板' if report['subtitle_style'].get('mode') == 'template'
                  else f'字幕样式：{Path(report["subtitle_style"]["font_path"]).stem} / '
                       f'{report["subtitle_style"]["effect_style_id"] or "无花字"} / '
                       f'{report["subtitle_style"]["size"]} 号 / {snapshot["color"]}')]
        self.log.delete('1.0', 'end')
        track = next(item for item in snapshot['preview']['tracks'] if item['id'] == snapshot['track_id'])
        override_ranges = {(clip.get('src'), clip.get('start'), clip.get('end')) for clip in track.get('clips', [])
                           if isinstance(clip.get('subtitle_override'), dict) and clip['subtitle_override']}
        styled = sum((item.get('src'), item.get('original_start'), item.get('original_end')) in override_ranges
                     for item in report.get('dialogues', []))
        lines.insert(1, f'草稿帧率：{snapshot["fps"]} fps')
        if styled:
            lines.append(f'导出单句字幕样式：{styled} 条。')
        if sync_ranges := report.get('audio_sync_ranges'):
            lines.append(f'音画同步：已应用 {len(sync_ranges)} 个原片区间。')
        if sync_points := report.get('audio_sync_points'):
            lines.append(f'音画同步：已读取 {len(sync_points)} 个累加偏移点，音频、字幕和头像按同一时间生成。')
        skipped_timing = report.get('skipped_timing_dialogues', [])
        if skipped_timing:
            lines.append(f'时间异常对白：已自动略过 {len(skipped_timing)} 条，画面保留；可在网页预览对话查看“草稿自动略过”标记。')
            lines.extend(f'略过 {item.get("src", "")}「{item["text"]}」 '
                         f'定位范围 {item["review_range"][0]:.3f}–{item["review_range"][1]:.3f} 秒'
                         for item in skipped_timing)
        if report.get('low_volume_threshold') is not None:
            lines.append(f'低音量筛选：低于 {report["low_volume_threshold"]:g} dBFS，'
                         f'已禁用 {report["disabled_dialogue_count"]} 条对白的字幕、表情'
                         + ('及对应玩家音频片段。' if report.get('cut_dialogue_audio', True) else '；麦克风声音保留。'))
            if report.get('missing_volume_count'):
                lines.append(f'{report["missing_volume_count"]} 条对白缺少音量数据，保持启用；可重跑阶段3复用转写补算音量。')
        self.log.insert('end', '\n'.join(lines) + '\n\n' + '\n'.join(
            f'{x["src"]}: {x["text"]} [{x["start_us"]/1e6:.3f}-{x["end_us"]/1e6:.3f}]'
            for x in report['dialogues']))
        if report.get('missing_emotions'):
            self.log.insert('end', '\n缺少表情文件，已跳过对应 PNG：' + '；'.join(
                f"{item['person']} / {item['emotion']}" for item in report['missing_emotions']))
        self.status.set('预览已生成；未写入草稿。确认后点击“导出草稿”。')

    def save(self):
        if self.saving or self.generating:
            return
        if self.pending is None:
            messagebox.showwarning('还没有预览', '请先点击“生成预览”。')
            return
        from pipeline.draft_export import existing_draft

        try:
            if self.pending_snapshot is not None:
                before = json.loads(self.pending_snapshot['settings_state'])
                current = json.loads(self._generation_state())
                # The draft name is not used to construct the timeline; allow a
                # different name after declining an overwrite.
                before.pop('name', None)
                current.pop('name', None)
                if current != before:
                    raise ValueError('预览生成后导出设置已改变，请重新生成预览。')
                from pipeline.build_jianying import load_preview_for_draft
                if load_preview_for_draft(Path(self.preview.get())) != self.pending_snapshot['preview']:
                    raise ValueError('预览文件或源对白已变更，请重新生成预览。')
            target = self.project_path()
            install_text = self.install.get().strip()
            install = Path(install_text).expanduser().resolve()
            if not install_text or not install.is_dir():
                raise ValueError(f'请选择有效的剪映安装目录：{install}')
            expected = existing_draft(target, True)
            if expected is not None and not messagebox.askyesno(
                    '确认覆盖现有草稿',
                    f'将替换这个剪映草稿：\n{target}\n\n原草稿会保留在草稿目录下的隐藏备份中。\n要继续吗？',
                    parent=self.root, default='no'):
                self.status.set('未覆盖草稿；可修改名称后另存。')
                return
            snapshot = {'target': target, 'install': install, 'expected': expected,
                        'draft': self.pending, 'report': self.pending_report or {},
                        'cover_mode': self.cover_mode.get(), 'cover_image': self.cover_image.get().strip(),
                        'layered_cover': deepcopy(self._selected_cover()),
                        'cover_base': self._cover_asset_base(), 'cover_font': self.cover_default_font}
        except Exception as exc:
            messagebox.showerror('保存失败', str(exc))
            return

        self.saving = True
        self.generate_button.configure(state='disabled')
        self.save_button.configure(state='disabled')
        self.audio_progress.configure(mode='indeterminate')
        self.audio_progress.start(15)
        self.status.set('正在检查草稿设置…（生成剪映项目，不渲染成片）')
        events = Queue()

        def poll():
            try:
                while True:
                    stage, result = events.get_nowait()
                    if stage == 'progress':
                        self.status.set(f'{result}…（生成剪映项目，不渲染成片）')
                    else:
                        self._finish_save(result if stage == 'done' else None,
                                          result if stage == 'error' else None)
                        return
            except Empty:
                self.root.after(35, poll)

        def worker():
            try:
                result = self._save_snapshot(snapshot, lambda stage: events.put(('progress', stage)))
            except Exception as exc:
                events.put(('error', exc))
            else:
                events.put(('done', result))

        self.root.after(0, poll)
        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _save_snapshot(snapshot, progress):
        from pipeline.draft_export import publish_draft
        from pipeline.jianying_cover import prepare_cover, prepare_default_cover

        progress('检查草稿设置')
        ensure_jianying_closed()
        target, install = snapshot['target'], snapshot['install']
        draft = deepcopy(snapshot['draft'])
        previous = None
        if snapshot['expected'] is not None:
            from pyJianYingDraft import DraftCryptoConfig, JianyingDraftCryptoCodec
            from pyJianYingDraft.draft_codec import load_json_object_with_codec

            original = next((target / n for n in ('draft_content.json', 'draft_info.json')
                             if (target / n).is_file()), None)
            if original is not None:
                codec = JianyingDraftCryptoCodec(DraftCryptoConfig(jy_install_dir=install))
                previous, _ = load_json_object_with_codec(original, content_codec=codec)
                if previous.get('id'):
                    draft['id'] = previous['id']
        progress('生成封面')
        cover = snapshot['layered_cover']
        if cover is not None:
            from pipeline.cover_assets import cover_jpeg
            image = cover_jpeg(cover, snapshot['cover_base'], snapshot['cover_font'], draft.get('canvas_config', {}))
        elif snapshot['cover_mode'] == 'image' and snapshot['cover_image']:
            image = prepare_cover(snapshot['cover_image'], draft.get('canvas_config', {}))
        else:
            image = prepare_default_cover(draft, target, previous,
                                          reuse_existing=snapshot['cover_mode'] == 'original')
        progress('写入并登记草稿')
        backup = publish_draft(target, install, draft, image, expected_existing=snapshot['expected'],
                               retain_previous=snapshot['expected'] is not None)
        return target, backup, draft, snapshot['report']

    def _finish_save(self, result, error):
        self.saving = False
        self.audio_progress.stop()
        self.audio_progress.configure(mode='determinate', value=0 if error else 100)
        self.generate_button.configure(state='normal')
        self.save_button.configure(state='normal')
        self._update_target_path()
        if error:
            self.status.set('草稿导出未完成，请查看错误详情。')
            messagebox.showerror('保存失败', str(error))
            return
        target, backup, draft, report = result
        self.pending = self.pending_report = self.pending_snapshot = None
        self.template = draft
        self.saved_output = target
        self.open_output_button.configure(state='normal')
        self._refresh_cover_preview()
        skipped = len(report.get('skipped_timing_dialogues', []))
        self.status.set(f'已保存并登记草稿：{target} · {draft.get("duration", 0) / 1e6:.3f} 秒'
                        f' · {report.get("dialogue_count", 0)} 条对白'
                        + (f' · 跳过 {skipped} 条时间异常对白' if skipped else ''))
        detail = f'草稿已保存：\n{target}\n\n区间对齐：{report.get("timing", "已按帧对齐")}'
        if backup:
            detail += f'\n\n原草稿备份：\n{backup}'
        messagebox.showinfo('保存完成', detail)

    def _open_saved_output(self):
        if self.saved_output is None:
            return
        try:
            if not self.saved_output.is_dir():
                raise FileNotFoundError(f'草稿目录已不存在：{self.saved_output}')
            if os.name == 'nt':
                os.startfile(str(self.saved_output))
            elif os.sys.platform == 'darwin':
                subprocess.Popen(['open', str(self.saved_output)])
            else:
                subprocess.Popen(['xdg-open', str(self.saved_output)])
        except OSError as exc:
            messagebox.showerror('无法打开草稿文件夹', str(exc))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--workspace', default=str(ROOT))
    parser.add_argument('--video', default='')
    args = parser.parse_args()
    # On Windows pyJianYingDraft imports uiautomation, which changes the
    # process DPI awareness. Load it before Tk creates any window so that a
    # later click on “新建” or “解析” cannot change an existing window's scale.
    if os.name == 'nt':
        import pyJianYingDraft  # noqa: F401
    root = tk.Tk()
    try: ttk.Style().theme_use('vista' if os.name == 'nt' else 'clam')
    except Exception: pass
    DraftGenerator(root, workspace=args.workspace, video=args.video)
    root.mainloop()


if __name__ == '__main__': main()
