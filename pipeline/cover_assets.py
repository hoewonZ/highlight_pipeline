"""Portable, editable cover layers shared by preview tracks and the draft GUI.

Coordinates and font sizes use a 1920 x 1080 design canvas (or canvas_size).
Images are never modified; only the final draft cover is flattened.
"""
from copy import deepcopy
from io import BytesIO
import json
import math
import os
from pathlib import Path
import uuid

from PIL import Image, ImageDraw, ImageFont, ImageOps

from pipeline.jianying_cover import parse_cover_time


def asset_path(base, value):
    path = Path(value)
    return path if path.is_absolute() else Path(base) / path


def portable_path(base, value):
    return Path(os.path.relpath(Path(value).resolve(), Path(base).resolve())).as_posix()


def new_cover(title='', frame_time=0, background='', png=''):
    return {'id': 'cover-' + uuid.uuid4().hex, 'title': title,
            'frame_time': parse_cover_time(frame_time), 'canvas_size': [1920, 1080],
            'background': {'path': background, 'scale': 1.0, 'x': 960, 'y': 540},
            'png_layers': ([{'id': 'player-boss', 'path': png, 'x': 1150, 'y': 650,
                             'width': 1280, 'scale': 1.0}] if png else []),
            'title_style': {'font_path': '', 'font_size': 112, 'x': 550, 'y': 220,
                            'color': '#fff3cb', 'stroke_color': '#19120e', 'stroke_width': 8}}


def validate_cover(cover):
    if not isinstance(cover, dict) or not isinstance(cover.get('id'), str) or not cover['id']:
        raise ValueError('封面缺少 id')
    if not isinstance(cover.get('title'), str):
        raise ValueError('封面标题必须为文字')
    frame_time = cover.get('frame_time', 0)
    if isinstance(frame_time, bool) or not isinstance(frame_time, (int, float)):
        raise ValueError('原帧时间必须是原视频秒数')
    parse_cover_time(frame_time)
    size = cover.get('canvas_size', [1920, 1080])
    if not isinstance(size, list) or len(size) != 2 or any(
            isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n)
            or n < 1 or n > 8192 for n in size):
        raise ValueError('封面画布尺寸无效')
    layers = cover.get('png_layers', [])
    if not isinstance(layers, list):
        raise ValueError('PNG 图层必须是数组')
    for layer in [cover.get('background', {}), *layers, cover.get('title_style', {})]:
        if not isinstance(layer, dict):
            raise ValueError('封面图层格式无效')
        for key in ('x', 'y', 'scale', 'width', 'font_size', 'stroke_width'):
            if key not in layer:
                continue
            number = layer[key]
            if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number):
                raise ValueError(f'封面 {key} 必须为有限数字')
            if key in ('scale', 'width', 'font_size') and not 0 < number <= 16384:
                raise ValueError(f'封面 {key} 必须大于 0 且不超过 16384')
            if key == 'stroke_width' and not 0 <= number <= 100:
                raise ValueError('标题描边宽度必须在 0 到 100 之间')
        for key in ('path', 'font_path', 'color', 'stroke_color'):
            if key in layer and not isinstance(layer[key], str):
                raise ValueError(f'封面 {key} 必须为字符串')
    return cover


def load_track_covers(preview_path, track_id):
    """The track snapshot is sufficient even when the manifest is moved/lost."""
    document = json.loads(Path(preview_path).read_text(encoding='utf-8-sig'))
    track = next((t for t in document['tracks'] if t['id'] == track_id), None)
    if track is None:
        raise ValueError('预览轨道不存在')
    binding = deepcopy(track.get('cover') or {})
    if binding:
        validate_cover_binding(binding)
    covers = binding.get('candidates', [])
    for cover in covers:
        validate_cover(cover)
    return binding, covers


def validate_cover_binding(binding):
    if not isinstance(binding, dict) or not isinstance(binding.get('candidates'), list):
        raise ValueError('预览封面配置无效')
    ids = []
    for cover in binding['candidates']:
        validate_cover(cover)
        ids.append(cover['id'])
    if len(ids) != len(set(ids)) or binding.get('selected_id') not in ids:
        raise ValueError('预览封面编号重复或选中项无效')
    if not isinstance(binding.get('manifest', ''), str):
        raise ValueError('封面说明文件路径无效')
    return binding


def save_track_covers(preview_path, track_id, covers, selected_id, default_font='', expected=None):
    """Merge into the latest preview, preserving clips and unrelated track changes."""
    preview_path = Path(preview_path)
    covers = deepcopy(covers)
    for cover in covers:
        validate_cover(cover)
    if selected_id not in [c['id'] for c in covers]:
        raise ValueError('请选择有效的封面')
    if len({c['id'] for c in covers}) != len(covers):
        raise ValueError('封面 id 重复')
    original = preview_path.read_bytes()
    document = json.loads(original.decode('utf-8-sig'))
    track = next((t for t in document['tracks'] if t['id'] == track_id), None)
    if track is None:
        raise ValueError('预览轨道已被删除，请重新加载')
    if expected is not None and (track.get('cover') or {}) != expected:
        raise ValueError('此轨道的封面已在其他窗口更新，请关闭编辑器后重新加载')
    manifest_path = preview_path.parent / 'cover_assets.json'
    old_manifest = manifest_path.read_bytes() if manifest_path.exists() else None
    manifest = json.loads(old_manifest.decode('utf-8-sig')) if old_manifest else {'schema_version': 1, 'covers': []}
    if (not isinstance(manifest, dict) or manifest.get('schema_version') != 1
            or not isinstance(manifest.get('covers'), list)
            or not all(isinstance(c, dict) for c in manifest['covers'])):
        raise ValueError('cover_assets.json 格式无效，请检查原文件')
    manifest.update(video=document.get('video', ''), default_font_path=default_font)
    manifest['covers'] = [c for c in manifest.get('covers', []) if c.get('preview_track_id') != track_id]
    manifest['covers'].extend(dict(deepcopy(c), preview_track_id=track_id) for c in covers)
    binding = {'manifest': manifest_path.name, 'selected_id': selected_id, 'candidates': covers}
    track['cover'] = binding
    document['revision'] = uuid.uuid4().hex
    # Stage both files before changing either destination. Detect concurrent timeline writes.
    staged = []
    try:
        for path, data in ((manifest_path, manifest), (preview_path, document)):
            temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.pending')
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            staged.append(temp)
        if preview_path.read_bytes() != original:
            raise ValueError('预览已被其他窗口更新，请重新保存封面')
        os.replace(staged[0], manifest_path)
        try:
            os.replace(staged[1], preview_path)
        except OSError:
            if old_manifest is None:
                manifest_path.unlink(missing_ok=True)
            else:
                manifest_path.write_bytes(old_manifest)
            raise
    finally:
        for temp in staged:
            temp.unlink(missing_ok=True)
    return binding


def render_cover(cover, base, default_font='', size=None, return_bounds=False, *, background_image=None,
                 capture_layer=None):
    """Render the exact same layers for Tk display, PNG export and draft JPEG."""
    validate_cover(cover)
    design_w, design_h = cover.get('canvas_size', [1920, 1080])
    width, height = size or (int(design_w), int(design_h))
    sx, sy = width / design_w, height / design_h
    canvas = Image.new('RGBA', (width, height), '#101012')
    bounds = {}

    def paste(layer, key, background=False):
        path = layer.get('path', '')
        if background and background_image is not None:
            image = ImageOps.exif_transpose(background_image).convert('RGBA')
        else:
            if not path:
                return
            with Image.open(asset_path(base, path)) as source:
                image = ImageOps.exif_transpose(source).convert('RGBA')
        ratio = (max(width / image.width, height / image.height) if background else
                 layer.get('width', image.width) * sx / image.width) * layer.get('scale', 1)
        new_size = (max(1, round(image.width * ratio)), max(1, round(image.height * ratio)))
        if max(new_size) > 32768 or new_size[0] * new_size[1] > 100_000_000:
            raise ValueError('图层缩放过大，请减小缩放比例')
        image = image.resize(new_size, Image.Resampling.LANCZOS)
        x = round(layer.get('x', design_w / 2) * sx - image.width / 2)
        y = round(layer.get('y', design_h / 2) * sy - image.height / 2)
        canvas.alpha_composite(image, (x, y))
        bounds[key] = (x, y, x + image.width, y + image.height)
        if capture_layer is not None:
            capture_layer(key, image)

    paste(cover.get('background', {}), 'background', True)
    for index, layer in enumerate(cover.get('png_layers', [])):
        paste(layer, f'png:{index}')
    title = cover.get('title', '')
    if title:
        style = cover.get('title_style', {})
        font_path = style.get('font_path') or default_font
        if not font_path:
            raise ValueError('请先为封面标题选择字体文件')
        font = ImageFont.truetype(str(asset_path(base, font_path)), max(1, round(style.get('font_size', 112) * sx)))
        stroke = max(0, round(style.get('stroke_width', 8) * sx))
        draw = ImageDraw.Draw(canvas)
        box = draw.multiline_textbbox((0, 0), title, font=font, stroke_width=stroke, align='center')
        x = style.get('x', design_w / 2) * sx - (box[0] + box[2]) / 2
        y = style.get('y', 220) * sy - (box[1] + box[3]) / 2
        text_options = dict(font=font, fill=style.get('color', '#fff3cb'), stroke_width=stroke,
                            stroke_fill=style.get('stroke_color', '#19120e'), align='center')
        draw.multiline_text((x, y), title, **text_options)
        bounds['title'] = (x + box[0], y + box[1], x + box[2], y + box[3])
        if capture_layer is not None:
            left, top, right, bottom = bounds['title']
            left, top, right, bottom = math.floor(left), math.floor(top), math.ceil(right), math.ceil(bottom)
            layer_width, layer_height = max(1, right - left), max(1, bottom - top)
            if max(layer_width, layer_height) <= 8192 and layer_width * layer_height <= 8_000_000:
                overlay = Image.new('RGBA', (layer_width, layer_height))
                ImageDraw.Draw(overlay).multiline_text((x - left, y - top), title, **text_options)
                bounds['title'] = (left, top, right, bottom)
                capture_layer('title', overlay)
    return (canvas, bounds) if return_bounds else canvas


def cover_jpeg(cover, base, default_font='', canvas_config=None, *, background_image=None):
    config = canvas_config or {}
    width, height = int(config.get('width', 1920)), int(config.get('height', 1080))
    if width <= 0 or height <= 0:
        raise ValueError('草稿画布尺寸无效')
    ratio = min(1, 1920 / max(width, height))
    output = BytesIO()
    render_cover(cover, base, default_font, (max(1, round(width * ratio)), max(1, round(height * ratio))),
                 background_image=background_image).convert('RGB').save(output, 'JPEG', quality=95)
    return output.getvalue()


def save_finished_cover(cover, base, default_font=''):
    """Export the chosen layout as the preview directory's default cover."""
    base = Path(base)
    if not cover.get('background', {}).get('path'):
        raise ValueError('请先选择真实原帧，再保存完整封面')
    path = base / 'draft_cover.jpg'
    sources = [cover['background']['path'], *(p['path'] for p in cover.get('png_layers', []))]
    if path.resolve() in [asset_path(base, p).resolve() for p in sources]:
        raise ValueError('合成封面不能覆盖原帧或独立 PNG 素材')
    data = cover_jpeg(cover, base, default_font,
                      dict(zip(('width', 'height'), cover.get('canvas_size', [1920, 1080]))))
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.pending')
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path
