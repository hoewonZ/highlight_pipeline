"""Prepare a portable static cover for a Jianying draft."""
from io import BytesIO
from pathlib import Path
import json
import math
import os
import re
import shutil
import subprocess
import uuid


def parse_cover_time(value):
    """Accept source seconds or mm:ss / hh:mm:ss, including fractions."""
    try:
        parts = str(value).strip().split(':')
        if not 1 <= len(parts) <= 3 or any(not part.strip() for part in parts):
            raise ValueError
        numbers = [float(part) for part in parts]
        if any(not math.isfinite(n) or n < 0 for n in numbers):
            raise ValueError
        if len(parts) > 1:
            if any(n >= 60 for n in numbers[1:]) or any(not n.is_integer() for n in numbers[:-1]):
                raise ValueError
        return sum(n * 60 ** i for i, n in enumerate(reversed(numbers)))
    except (TypeError, ValueError, OverflowError):
        raise ValueError('请输入非负秒数或 时:分:秒，例如 83.5、01:23.5') from None


def extract_cover_frame(video_path, time_value, *, preview=False):
    """Decode the first source video frame at the requested source time."""
    seconds = parse_cover_time(time_value)
    video = Path(video_path).resolve()
    if not video.is_file():
        raise FileNotFoundError('请先选择存在的主视频素材')
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise RuntimeError('找不到 ffmpeg，无法截取视频封面')
    image_options = (["-vf", "scale='min(iw,1000)':'min(ih,750)':force_original_aspect_ratio=decrease",
                      "-c:v", "mjpeg", "-q:v", "3"] if preview else
                     ["-vf", "scale=1920:1920:force_original_aspect_ratio=decrease", "-c:v", "png"])
    try:
        result = subprocess.run([
            ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin',
            '-ss', str(seconds), '-i', str(video), '-map', '0:v:0',
            '-frames:v', '1', *image_options, '-f', 'image2pipe', 'pipe:1'],
            capture_output=True, timeout=60,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired:
        raise RuntimeError('视频截帧超时，请换一个时间点重试') from None
    if result.returncode:
        detail = result.stderr.decode('utf-8', errors='replace').strip()[-1200:]
        raise RuntimeError(f'视频截帧失败：{detail}')
    if not result.stdout:
        raise ValueError('该时间点没有可用画面，请检查是否超出原视频时长')
    from PIL import Image
    with Image.open(BytesIO(result.stdout)) as frame:
        frame.verify()
    return result.stdout


def prepare_cover(image_path, canvas_config):
    """Fit the whole image on the video canvas, using black letterboxing."""
    from PIL import Image, ImageOps

    width = int(canvas_config.get('width', 1920))
    height = int(canvas_config.get('height', 1080))
    if width <= 0 or height <= 0:
        raise ValueError('草稿画布尺寸必须大于零')
    # Bound cover resolution while retaining portrait / landscape proportions.
    scale = min(1, 1920 / max(width, height))
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    with Image.open(image_path) as original:
        image = ImageOps.exif_transpose(original).convert('RGBA')
        image = ImageOps.contain(image, size, Image.Resampling.LANCZOS)
        canvas = Image.new('RGB', size, 'black')
        canvas.paste(image, ((size[0] - image.width) // 2,
                            (size[1] - image.height) // 2), image)
    output = BytesIO()
    canvas.save(output, format='JPEG', quality=95)
    return output.getvalue()


def prepare_default_cover(content, folder, original_content=None, *, reuse_existing=True):
    """Reuse an existing cover, or initialize one from the edited video's first frame."""
    folder = Path(folder).resolve()
    canvas = content.get('canvas_config', {})

    def local_path(value):
        path = Path(value)
        return path if path.is_absolute() else folder / path

    for document in (content, original_content or {}) if reuse_existing else ():
        cover = document.get('cover') or {}
        if isinstance(cover, dict) and cover.get('type') == 'image':
            composition = next((item for item in document.get('materials', {}).get('drafts', [])
                                if item.get('id') == cover.get('cover_draft_id')), {})
            photos = composition.get('draft', {}).get('materials', {}).get('videos', [])
            for photo in photos:
                if photo.get('path') and local_path(photo['path']).is_file():
                    return prepare_cover(local_path(photo['path']), canvas)
            thumbnail = folder / 'draft_cover.jpg'
            if thumbnail.is_file():
                return prepare_cover(thumbnail, canvas)
        static = document.get('static_cover_image_path')
        if static and local_path(static).is_file():
            return prepare_cover(local_path(static), canvas)

    materials = {item['id']: item for item in content.get('materials', {}).get('videos', [])}
    candidates = []
    for index, track in enumerate(content.get('tracks', [])):
        if not isinstance(track, dict) or track.get('type') != 'video':
            continue
        for segment in track.get('segments', []):
            material = materials.get(segment.get('material_id'), {})
            path = material.get('path')
            target = segment.get('target_timerange') or {}
            if not path or Path(path).suffix.lower() == '.gif' or target.get('duration', 0) <= 0:
                continue
            candidates.append((track.get('name') != 'main_video', target.get('start', 0),
                               index, segment, local_path(path)))
    if not candidates:
        return None
    _, _, _, segment, path = min(candidates, key=lambda item: item[:3])
    if path.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp', '.bmp'):
        return prepare_cover(path, canvas)
    start = (segment.get('source_timerange') or {}).get('start', 0) / 1_000_000
    return prepare_cover(BytesIO(extract_cover_frame(path, start)), canvas)


def apply_cover_metadata(content, meta, folder, image_bytes, *, published_folder=None):
    """Create Jianying's local image-cover composition and its own image asset."""
    from PIL import Image

    folder = Path(folder).resolve()
    template = Path(__file__).with_name('assets') / 'jianying_cover_image_template.json'
    raw = template.read_text(encoding='utf-8')
    ids = {}
    def replace_id(match):
        key = match.group(0).lower()
        if key not in ids:
            ids[key] = str(uuid.uuid4()).upper()
        return ids[key]
    raw = re.sub(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}', replace_id, raw)
    material = json.loads(raw)
    with Image.open(BytesIO(image_bytes)) as image:
        image.verify()
    with Image.open(BytesIO(image_bytes)) as image:
        width, height = image.size
    cover_dir = folder / 'Resources' / 'cover'
    cover_dir.mkdir(parents=True, exist_ok=True)
    asset = cover_dir / (str(uuid.uuid4()).upper() + '.jpg')
    temporary = asset.with_suffix('.jpg.pending')
    try:
        temporary.write_bytes(image_bytes)
        os.replace(temporary, asset)
    finally:
        temporary.unlink(missing_ok=True)
    inner = material['draft']
    photo = inner['materials']['videos'][0]
    published_asset = Path(published_folder) / asset.relative_to(folder) if published_folder else asset
    photo.update(path=published_asset.as_posix(), width=width, height=height)
    inner['tracks'][0]['segments'][0]['target_timerange']['start'] = int(content.get('duration', 0)) + 1_000_000
    drafts = content.setdefault('materials', {}).setdefault('drafts', [])
    previous_id = (content.get('cover') or {}).get('cover_draft_id') if isinstance(content.get('cover'), dict) else None
    if previous_id:
        drafts[:] = [item for item in drafts if item.get('id') != previous_id]
    drafts.append(material)
    content['static_cover_image_path'] = ''
    content['cover'] = {'cover_draft_id': material['id'], 'cover_template': None,
                        'sub_type': 'local', 'type': 'image', 'web_cover_info': None}
    content['retouch_cover'] = None
    meta['draft_cover'] = 'draft_cover.jpg'
    return asset
