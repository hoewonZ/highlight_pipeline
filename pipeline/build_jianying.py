"""Build a separate Jianying draft from one saved preview track.

Preserves the complete source timeline, splitting at every scene boundary.
Copies the template's subtitle and both GIF placements for every player line.
Subtitle font / artist effect / size / colour and clip geometry are configurable;
their defaults come from the Jianying draft preset supplied by the user.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import time
import uuid

from pipeline.emotion_mapping import match_emotion_asset
from pipeline.audio_sync import (effective_audio_sync_ranges, split_audio_sync,
                                 validate_audio_sync_points, validate_audio_sync_ranges)


def new_id() -> str:
    return str(uuid.uuid4()).upper()


def frame_us(seconds: float, fps: float) -> int:
    value = Decimal(str(seconds))
    if not value.is_finite() or value < 0:
        raise ValueError(f"Invalid timestamp: {seconds}")
    rate = Decimal(str(fps))
    frames = (value * rate).to_integral_value(rounding=ROUND_HALF_UP)
    return int((frames * 1000000 / rate).to_integral_value(rounding=ROUND_HALF_UP))


def clip_range(clip: dict, fps: float, duration: int,
               *, allow_empty: bool = False) -> tuple[int, int]:
    if not 0 <= float(clip['start']) < float(clip['end']) <= duration / 1e6:
        raise ValueError(f"Clip outside draft timeline: {clip}")
    start, end = (frame_us(clip[k], fps) for k in ('start', 'end'))
    # A valid sub-frame interval can round to a single boundary. Exporters
    # may omit it, but malformed source intervals must still fail above.
    if allow_empty and 0 <= start == end <= duration:
        return start, end
    if not 0 <= start < end <= duration:
        raise ValueError(f"Invalid frame-aligned clip: {clip}")
    return start, end


def clone_segment(template: dict, start: int, end: int, *, source_start: int | None) -> dict:
    seg = deepcopy(template)
    seg['id'] = new_id()
    seg['target_timerange'] = {'start': start, 'duration': end - start}
    if source_start is not None:
        seg['source_timerange'] = {'start': source_start, 'duration': end - start}
    return seg


def split_overlay_track(track: dict) -> list[dict]:
    """Keep simultaneous clips on separate Jianying tracks without retiming them."""
    segments = sorted(track['segments'], key=lambda segment: segment['target_timerange']['start'])
    track['segments'] = []
    lanes = [track]
    ends = [0]
    for segment in segments:
        interval = segment['target_timerange']
        start = interval['start']
        lane = next((i for i, end in enumerate(ends) if end <= start), len(lanes))
        if lane == len(lanes):
            name = track.get('name') or ('对白字幕' if track['type'] == 'text' else '玩家表情')
            lanes.append({**track, 'id': new_id(), 'name': f'{name} {lane + 1}',
                          'is_default_name': False, 'segments': []})
            ends.append(0)
        lanes[lane]['segments'].append(segment)
        ends[lane] = start + interval['duration']
    return lanes


def speaker_key(voice: dict) -> str:
    player_id = voice.get('player_id')
    if player_id is not None and player_id != '':
        return f'player:{player_id}'
    return f'unassigned:{voice.get("sub") or "unknown"}'


def load_preview_for_draft(path: Path) -> dict:
    """Load preview annotations, filling only fields absent from legacy previews."""
    preview = json.loads(path.read_text(encoding='utf-8-sig'))
    source_path = path.parent / 'result' / 'speech.json'
    if not source_path.is_file():
        return preview
    source = json.loads(source_path.read_text(encoding='utf-8-sig'))
    return enrich_preview_for_draft(preview, source)


def enrich_preview_for_draft(preview: dict, source: dict) -> dict:
    from pipeline.dialogue_storage import is_ungrouped_player, is_voice_group

    video = preview.get('video')
    if (not video or
            os.path.normcase(os.path.normpath(video)) != os.path.normcase(os.path.normpath(source.get('video') or ''))):
        return preview
    speech = source.get('speech', [])
    players = {p['id']: p for p in source.get('players', [])}
    bindings = source.get('voice_bindings', {})
    for track in preview['tracks']:
        for clip in track['clips']:
            match = re.fullmatch(r'sp(\d+)', clip.get('src', '')) if clip.get('track') == 'voice' else None
            if not match or (index := int(match[1])) >= len(speech):
                continue
            row = speech[index]
            # Recover review metadata for legacy previews that copied only times.
            # Read source timing even when a preview owns its edited subtitle text.
            if row.get('timing'):
                clip['timing'] = deepcopy(row['timing'])
            group = row.get('speaker')
            if ((is_voice_group(group) or is_ungrouped_player(group))
                    and row['start'] <= clip['start'] < clip['end'] <= row['end']):
                for key in ('rms_dbfs', 'peak_dbfs'):
                    clip[key] = row.get(key)
            if not source.get('player_voice', {}).get('count'):
                continue
            if (not (is_voice_group(group) or is_ungrouped_player(group)) or row.get('text') != clip.get('label')
                    or min(row['end'], clip['end']) <= max(row['start'], clip['start'])):
                continue
            player = players.get(row.get('player_override_id', bindings.get(group, row.get('manual_player_id'))), {})
            # Modern previews own their annotations, including an explicit null.
            # Replacing them here can clear a manually assigned player and make
            # the draft's selected_people filter drop both subtitle and expression.
            if 'player_id' not in clip:
                clip.update(sub=group, player_id=player.get('id'), player_name=player.get('name', ''),
                            player_color=player.get('color', ''))
            if 'emotion' not in clip and row.get('emotion') is not None:
                clip['emotion'] = row['emotion']
    return preview


# --- Subtitle appearance -------------------------------------------------
# Defaults are transcribed from the source Jianying draft supplied by the
# user: zh-hans.ttf, artistEffect 6896138122774498567, size 15, solid white.
JY_INSTALL_DIR = Path(r'D:\Program Files\Jianying_Pro\6.0.1.11779')
EFFECT_CACHE_DIR = Path(
    r'C:\Users\14887\AppData\Local\JianyingPro\User Data\Cache\artistEffect')
DEFAULT_FONT_PATH = 'D:/Program Files/Jianying_Pro/6.0.1.11779/Resources/Font/SystemFont/zh-hans.ttf'
DEFAULT_EFFECT_STYLE_ID = '6896138122774498567'
DEFAULT_EFFECT_STYLE_PATH = (
    'C:/Users/14887/AppData/Local/JianyingPro/User Data/Cache/artistEffect/'
    '6896138122774498567/893df30edadda8bf6a3f26b7e3024c39')

DEFAULT_SUBTITLE_STYLE = {
    'mode': 'custom',
    'font_path': DEFAULT_FONT_PATH,
    'effect_style_id': DEFAULT_EFFECT_STYLE_ID,
    'effect_style_path': DEFAULT_EFFECT_STYLE_PATH,
    'size': 15.0,
    'color': [1.0, 1.0, 1.0],
}

# Width before the clip's scale is applied, as a fraction of the canvas.
SUBTITLE_LINE_WIDTH = 0.8

# Normalized Jianying canvas coordinates: origin at centre, +x right, +y up.
DEFAULT_LAYOUT_POSITIONS = {
    'gif_left': {'transform': {'x': -0.7348094463517354, 'y': -0.5289094636410911},
                 'scale': {'x': 0.471090536358909, 'y': 0.471090536358909}},
    'gif_right': {'transform': {'x': 0.7562134687472817, 'y': -0.5669320562705777},
                  'scale': {'x': 0.43306794372942226, 'y': 0.43306794372942226}},
    'text_left': {'transform': {'x': -0.48, 'y': -0.7195121951219512},
                  'scale': {'x': 0.5563504229830236, 'y': 0.5563504229830236}},
    'text_right': {'transform': {'x': 0.48, 'y': -0.7195121951219512},
                   'scale': {'x': 0.5563504229830236, 'y': 0.5563504229830236}},
    'text_center': {'transform': {'x': 0.0, 'y': -0.7195121951219512},
                    'scale': {'x': 0.5563504229830236, 'y': 0.5563504229830236}},
}


# Classic layout is based on the two player placements in the 2026-11-07
# 1920x1080 draft. Average both avatar scales and subtitle heights, then use
# symmetric edge margins. Fractions keep the same composition at other sizes.
CLASSIC_AVATAR_SCALE = (0.471090536358909 + 0.43306794372942226) / 2
CLASSIC_TEXT_SCALE = 0.5563504229830236
CLASSIC_TEXT_Y = (-0.8761746046579237 - 0.7944376953348076) / 2
CLASSIC_SUBTITLE_STYLE = {**DEFAULT_SUBTITLE_STYLE, 'size': 10.0}


@lru_cache(maxsize=64)
def subtitle_measure_font(path: str, size: int):
    from PIL import ImageFont

    for candidate in (path, DEFAULT_FONT_PATH, 'C:/Windows/Fonts/msyh.ttc', 'DejaVuSans.ttf'):
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def subtitle_lines(text, font, width):
    """Estimate native wrapping while preserving authored line breaks."""
    for paragraph in text.split('\n'):
        line = ''
        for char in paragraph:
            if line and font.getlength(line + char) > width:
                yield line
                line = ''
            line += char
        yield line


def place_classic_overlaps(subtitles, canvas):
    """Keep each overlapping left subtitle above the right subtitles it meets."""
    width, height = canvas.get('width', 1920), canvas.get('height', 1080)
    margin, gap = height * .025, height * .012
    active = {'left': [], 'right': []}
    pairs = []

    def span(item):
        segment = item[0]
        timing = segment['target_timerange']
        return timing['start'], timing['start'] + timing['duration']

    for item in sorted(subtitles, key=lambda item: span(item)[0]):
        start, _ = span(item)
        side = item[1]
        other = 'right' if side == 'left' else 'left'
        active[side] = [previous for previous in active[side] if span(previous)[1] > start]
        active[other] = [previous for previous in active[other] if span(previous)[1] > start]
        for previous in active[other]:
            pairs.append((item, previous) if side == 'left' else (previous, item))
        active[side].append(item)

    measured = {}
    for pair in pairs:
        for segment, side, material, rich in pair:
            key = segment['id']
            if key in measured:
                continue
            clip = segment['clip']
            style = rich['styles'][0]
            size = max(1, round(style.get('size', 10) * 6))
            font = subtitle_measure_font(style.get('font', {}).get('path') or DEFAULT_FONT_PATH, size)
            wrap_width = material.get('fixed_width', 0)
            if wrap_width <= 0:
                wrap_width = material['line_max_width'] * width
            lines = sum(1 for _ in subtitle_lines(rich['text'], font, wrap_width * .94))
            text_height = max(lines * size * 1.32 + size * .35, material.get('fixed_height', 0))
            text_height *= clip['scale']['y']
            # Reserve up to half the safe canvas for either speaker on unusually long lines.
            limit = (height - 2 * margin - gap) / 2
            if text_height > limit:
                ratio = limit / text_height
                clip['scale']['x'] *= ratio
                clip['scale']['y'] *= ratio
                text_height = limit
            base = (1 + clip['transform']['y']) * height / 2
            bottom = max(margin, min(base - text_height / 2, height - margin - text_height))
            if side == 'right':
                bottom = min(bottom, height - margin - gap - limit - text_height)
            measured[key] = (text_height, bottom)

    right_tops = {}
    for left, right in pairs:
        right_height, right_bottom = measured[right[0]['id']]
        key = left[0]['id']
        right_tops[key] = max(right_tops.get(key, 0), right_bottom + right_height)
    for segment, side, _, _ in subtitles:
        if segment['id'] not in measured:
            continue
        text_height, bottom = measured[segment['id']]
        if side == 'left':
            bottom = max(bottom, right_tops[segment['id']] + gap)
        segment['clip']['transform']['y'] = 2 * (bottom + text_height / 2) / height - 1


def classic_speaker_layouts(speaker_layouts: dict, selected_people: set[str],
                            *, swap: bool = False) -> dict:
    """Assign checked players in list order; NPCs do not occupy avatar slots."""
    result = deepcopy(speaker_layouts)
    players = [p for p in result if p in selected_people
               and (p.startswith('player:') or p.startswith('unassigned:player'))]
    for index, person in enumerate(players):
        right = index % 2 == 1
        if swap and len(players) > 1:
            right = not right
        result[person]['gif_slot'] = 'right' if right else 'left'
    return result


def classic_layout_positions(positions: dict, speaker_layouts: dict) -> dict:
    """Return a reusable preset without replacing saved custom placements."""
    result = deepcopy(positions)
    text = {'transform': {'x': 0.0, 'y': CLASSIC_TEXT_Y},
            'scale': {'x': CLASSIC_TEXT_SCALE, 'y': CLASSIC_TEXT_SCALE},
            'text_align': 'center'}
    for side in ('left', 'right'):
        avatar = {'transform': {'x': -.5 if side == 'left' else .5, 'y': -.5},
                  'scale': {'x': CLASSIC_AVATAR_SCALE, 'y': CLASSIC_AVATAR_SCALE},
                  'edge_anchor': {'side': side, 'margin_x': .125, 'margin_bottom': .025}}
        result['gif_' + side] = avatar
        result['text_' + side] = deepcopy(text)
    result['text_center'] = deepcopy(text)
    for person, layout in speaker_layouts.items():
        side = layout.get('gif_slot', 'left')
        if side not in ('left', 'right'):
            side = 'left'
        gif_key = layout.get('gif_layout') or f'gif_person_{person}'
        if not layout.get('custom_avatar_position') or gif_key not in result:
            result[gif_key] = deepcopy(result['gif_' + side])
        slot = str(layout.get('text_slot') or f'person_{person}')
        result[slot if slot.startswith('text_') else 'text_' + slot] = deepcopy(text)
    return result


def resolve_edge_placement(placement: dict, canvas: dict, media_width: float,
                           media_height: float) -> dict:
    """Place the fitted image's bounds at fixed canvas-relative edge margins."""
    result = deepcopy(placement)
    anchor = result.pop('edge_anchor', None)
    if not anchor:
        return result
    width, height = canvas.get('width', 1920), canvas.get('height', 1080)
    fit = min(width / media_width, height / media_height)
    image_width = media_width * fit * result['scale']['x']
    image_height = media_height * fit * result['scale']['y']
    x = -1 + 2 * anchor['margin_x'] + image_width / width
    result['transform'] = {'x': x if anchor['side'] == 'left' else -x,
                           'y': -1 + 2 * anchor['margin_bottom'] + image_height / height}
    return result


# Jianying ships these fonts under terse file names. The display names are
# derived from each font's internal family name (read with Pillow) so the UI
# can show readable Chinese labels instead of "zh-hans" / "en".
FONT_DISPLAY_NAMES = {
    'zh-hans': '思源黑体 · 简体中文',
    'zh-hant': '思源黑体 · 繁体中文',
    'ja': '思源黑体 · 日文',
    'ko': '思源黑体 · 韩文',
    'en': 'Metropolis · 英文',
    'th': 'Noto Sans · 泰文',
    'NotoSans-Regular': 'Noto Sans · 无衬线',
    'NotoSansArabic-Regular': 'Noto Sans · 阿拉伯文',
    'NotoSansBengali-Regular': 'NotoSans · 孟加拉文',
    'NotoSansHebrew-Regular': 'Noto Sans · 希伯来文',
    'NotoSansKhmer-Regular': 'Noto Sans · 高棉文',
    'NotoSansMyanmar-Regular': 'Noto Sans · 缅甸文',
    'NotoSansSymbols2-Regular': 'Noto Sans · 符号',
    'NotoSansThai-Regular': 'Noto Sans · 泰文',
    'seguiemj': 'Segoe UI Emoji · 表情',
}


def font_display_name(path: str | Path) -> str:
    stem = Path(path).stem
    return FONT_DISPLAY_NAMES.get(stem, stem)


# pyJianYingDraft ships a blank-draft template built for Jianying 9.0.1
# (last_modified_platform.app_version="9.0.1", new_version="143.0.0").
# Drafts created from it are treated by older installations as coming from a
# newer version.  Always stamp generated drafts with the local version, and
# prefer the values found in an existing healthy local draft.
DEFAULT_DRAFT_NEW_VERSION = '112.0.0'
DEFAULT_DRAFT_VERSION = 360000


def installed_app_version(install_dir: Path = JY_INSTALL_DIR) -> str:
    """e.g. D:/.../Jianying_Pro/6.0.1.11779 -> '6.0.1'."""
    parts = install_dir.name.split('.')
    if len(parts) >= 3 and all(part.isdigit() for part in parts[:3]):
        return '.'.join(parts[:3])
    return '6.0.1'


def detect_local_draft_version(draft_root: str | Path | None = None,
                               install_dir: Path = JY_INSTALL_DIR) -> dict:
    """Read version fields from a draft made by the installed Jianying version."""
    app_version = installed_app_version(install_dir)
    reference = {'app_version': app_version,
                 'new_version': DEFAULT_DRAFT_NEW_VERSION,
                 'version': DEFAULT_DRAFT_VERSION,
                 'platform': None, 'last_modified_platform': None}
    if not draft_root:
        return reference
    root = Path(draft_root)
    if not root.is_dir():
        return reference
    try:
        from pyJianYingDraft import DraftCryptoConfig, JianyingDraftCryptoCodec
        from pyJianYingDraft.draft_codec import load_json_object_with_codec
        codec = JianyingDraftCryptoCodec(DraftCryptoConfig(jy_install_dir=install_dir))
    except Exception:
        return reference
    counts: dict[tuple[str, int], int] = {}
    samples: dict[tuple[str, int], dict] = {}
    for folder in sorted(root.iterdir())[:80]:
        if not folder.is_dir():
            continue
        main = next((folder / n for n in ('draft_content.json', 'draft_info.json')
                     if (folder / n).is_file()), None)
        if main is None:
            continue
        try:
            data, _ = load_json_object_with_codec(main, content_codec=codec)
            version = ((data.get('last_modified_platform') or {}).get('app_version')
                       or (data.get('platform') or {}).get('app_version'))
            if version != app_version:
                continue
            new_version = str(data.get('new_version') or '')
            if not new_version:
                continue
            key = (new_version, int(data.get('version') or 0))
            counts[key] = counts.get(key, 0) + 1
            samples.setdefault(key, data)
        except Exception:
            continue
    if not counts:
        return reference
    key = max(counts, key=counts.get)
    data = samples[key]
    reference.update(new_version=key[0], version=key[1],
                     platform=deepcopy(data.get('platform')),
                     last_modified_platform=deepcopy(data.get('last_modified_platform')))
    return reference


def apply_local_version(content: dict, reference: dict | None = None) -> dict:
    """Stamp a draft's version fields with the local installation's values."""
    if not reference:
        return content
    content['new_version'] = reference.get('new_version') or DEFAULT_DRAFT_NEW_VERSION
    content['version'] = reference.get('version') or DEFAULT_DRAFT_VERSION
    for key in ('platform', 'last_modified_platform'):
        block = reference.get(key)
        if isinstance(block, dict):
            content[key] = deepcopy(block)
        content.setdefault(key, {})['app_version'] = reference.get('app_version') or installed_app_version()
    return content


def list_fonts(install_dir: Path = JY_INSTALL_DIR) -> list[tuple[str, str]]:
    """Return (Chinese display name, absolute path) for the fonts Jianying ships."""
    found: dict[str, str] = {}
    for folder in (install_dir / 'Resources' / 'Font' / 'SystemFont',
                   install_dir / 'Resources' / 'Font' / 'Effect'):
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob('*.tt*')):
            found.setdefault(path.as_posix(), path.stem)
    found.setdefault(DEFAULT_FONT_PATH, Path(DEFAULT_FONT_PATH).stem)
    return [(font_display_name(path), path) for path in found]


def list_effect_styles(cache_dir: Path = EFFECT_CACHE_DIR) -> list[tuple[str, str]]:
    """Return (effect id, resource path) for locally cached Jianying text effects."""
    result: list[tuple[str, str]] = []
    if cache_dir.is_dir():
        for entry in sorted(cache_dir.iterdir(), key=lambda p: p.name, reverse=True):
            if not entry.is_dir() or not entry.name.isdigit():
                continue
            sub = next((d for d in sorted(entry.iterdir()) if d.is_dir()), None)
            result.append((entry.name, (sub or entry).as_posix()))
    if not any(sid == DEFAULT_EFFECT_STYLE_ID for sid, _ in result):
        result.insert(0, (DEFAULT_EFFECT_STYLE_ID, DEFAULT_EFFECT_STYLE_PATH))
    return result


EFFECT_FEATURE_RULES = (
    ('渐变', ('_Color2', '_Color3', '_ColorPercent', 'gradient')),
    ('描边', ('_Outline', 'outlineColor', 'stroke')),
    ('阴影', ('_ShadowOffset', 'shadow.material')),
    ('发光', ('BLUR', 'glow', 'bloom')),
    ('贴图', ('texture/', 'lieheng')),
    ('序列帧', ('SequenceMap', 'sequence')),
)


@lru_cache(maxsize=128)
def describe_effect_style(effect_id: str, resource: str) -> dict:
    """Derive readable labels and visual hints from a cached artist effect.

    Jianying does not store display names for text effects locally, so the
    shader/material sources are inspected for recognizable features instead.
    """
    root = Path(resource)
    if root.is_file():
        root = root.parent
    features: list[str] = []
    cover = None
    if root.is_dir():
        chunks = []
        for path in sorted(root.rglob('*')):
            if not path.is_file():
                continue
            if path.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp', '.rt', '.meta'):
                continue
            try:
                if path.stat().st_size > 400_000:
                    continue
                chunks.append(path.read_bytes().decode('utf-8', errors='ignore'))
            except OSError:
                continue
        text = '\n'.join(chunks)
        for name, keys in EFFECT_FEATURE_RULES:
            if any(key in text for key in keys):
                features.append(name)
        if (root / 'material' / 'shadow.material').exists() and '阴影' not in features:
            features.append('阴影')
        for name in ('cover_icon.png', 'singleImage.png'):
            match = next(iter(sorted(root.rglob(name))), None)
            if match:
                cover = match.as_posix()
                break
    return {
        'id': effect_id,
        'features': features,
        'cover': cover,
        'label': f"花字 {effect_id[-8:]} · {'/'.join(features) or '基础'}",
    }


def list_effect_details(cache_dir: Path = EFFECT_CACHE_DIR) -> list[dict]:
    result = []
    for sid, path in list_effect_styles(cache_dir):
        detail = dict(describe_effect_style(sid, path))
        detail['path'] = path
        result.append(detail)
    return result


def resolve_effect_style_path(style_id: str, cache_dir: Path = EFFECT_CACHE_DIR) -> str:
    for sid, path in list_effect_styles(cache_dir):
        if sid == str(style_id):
            return path
    return ''


def style_from_template(template: dict) -> dict:
    """Read the draft's own first text style so the editor can preload it."""
    texts = {m['id']: m for m in template.get('materials', {}).get('texts', [])}
    for track in template.get('tracks', []):
        if track.get('type') != 'text' or not track.get('segments'):
            continue
        material = texts.get(track['segments'][0].get('material_id'), {})
        try:
            rich = json.loads(material.get('content', '{}'))
        except (TypeError, ValueError):
            continue
        styles = rich.get('styles') or []
        if not styles:
            continue
        slot = styles[0]
        solid = ((slot.get('fill') or {}).get('content') or {}).get('solid') or {}
        return {
            'mode': 'custom',
            'font_path': (slot.get('font') or {}).get('path') or DEFAULT_FONT_PATH,
            'effect_style_id': (slot.get('effectStyle') or {}).get('id', ''),
            'effect_style_path': (slot.get('effectStyle') or {}).get('path', ''),
            'size': float(slot.get('size') or 15.0),
            'color': solid.get('color') or [1.0, 1.0, 1.0],
        }
    return deepcopy(DEFAULT_SUBTITLE_STYLE)


def _normalize_color(value) -> list[float]:
    if isinstance(value, str):
        text = value.strip().lstrip('#')
        if len(text) != 6:
            raise ValueError('字幕颜色需为 #RRGGBB，例如 #FFFFFF')
        try:
            return [int(text[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
        except ValueError as exc:
            raise ValueError('字幕颜色需为 #RRGGBB，例如 #FFFFFF') from exc
    if isinstance(value, (list, tuple)) and len(value) == 3:
        return [min(1.0, max(0.0, float(channel))) for channel in value]
    raise ValueError('字幕颜色格式无效')


def merge_subtitle_style(raw: dict | None) -> dict:
    """Validate native/CLI input and fill in the supplied draft defaults."""
    if raw is None:
        return {'mode': 'template'}
    style = deepcopy(DEFAULT_SUBTITLE_STYLE)
    style.update({key: value for key, value in raw.items() if value is not None})
    if str(style.get('mode')) == 'template':
        return {'mode': 'template'}
    raw_size = style.get('size')
    try:
        style['size'] = 15.0 if raw_size in (None, '') else float(raw_size)
    except (TypeError, ValueError) as exc:
        raise ValueError('字幕字号必须是数字') from exc
    if style['size'] <= 0:
        raise ValueError('字幕字号必须大于 0')
    style['color'] = _normalize_color(style.get('color'))
    if 'stroke_color' in style:
        _normalize_color(style['stroke_color'])
    if 'stroke_width' in style:
        width = float(style['stroke_width'])
        if not 0 <= width <= 100:
            raise ValueError('字幕描边宽度必须在 0 到 100 之间')
        style['stroke_width'] = width
    effect_id = str(style.get('effect_style_id') or '')
    style['effect_style_id'] = effect_id
    if effect_id and not style.get('effect_style_path'):
        style['effect_style_path'] = resolve_effect_style_path(effect_id)
    return style


def apply_subtitle_style(rich: dict, style: dict | None) -> dict:
    """Write the chosen font/effect/size/colour into every generated subtitle."""
    if not style or style.get('mode') == 'template':
        return rich
    out = deepcopy(rich)
    slots = out.get('styles') or []
    if not slots:
        return out
    slot = slots[0]
    if style.get('font_path'):
        slot['font'] = {'id': '', 'path': str(style['font_path'])}
    effect_id = str(style.get('effect_style_id') or '')
    if effect_id:
        path = style.get('effect_style_path') or resolve_effect_style_path(effect_id)
        if path:
            slot['effectStyle'] = {'id': effect_id, 'path': path}
    else:
        slot.pop('effectStyle', None)
    if style.get('size') is not None:
        slot['size'] = float(style['size'])
    color = style.get('color')
    if color:
        fill = slot.setdefault('fill', {'alpha': 1.0, 'content': {}})
        solid = fill.setdefault('content', {}).setdefault('solid', {})
        solid.setdefault('alpha', 1.0)
        solid['color'] = list(color)
    return out


def configure_subtitle_material(material: dict, style: dict, position: dict | None = None,
                                canvas: dict | None = None) -> None:
    """Keep native subtitle wrapping and legacy size metadata in sync."""
    material['line_feed'] = 1
    material['line_max_width'] = SUBTITLE_LINE_WIDTH
    material['force_apply_line_max_width'] = True
    position = position or {}
    material['alignment'] = {'left': 0, 'center': 1, 'right': 2}.get(position.get('text_align'), 1)
    box = position.get('text_box') or {}
    scale = position.get('scale', {}).get('x', 1.0)
    if 'width' in box:
        material['line_max_width'] = box['width'] / scale
        material['fixed_width'] = box['width'] * (canvas or {}).get('width', 1920) / scale
    if 'height' in box:
        material['fixed_height'] = box['height'] * (canvas or {}).get('height', 1080) / scale
    if style.get('mode') != 'template':
        # Native materials otherwise ask Jianying to prefer the effect's own colour.
        material['use_effect_default_color'] = False
        if style.get('color'):
            material['text_color'] = '#' + ''.join(f'{round(c * 255):02x}' for c in style['color'])
        if 'font_size' in material:
            material['font_size'] = style['size']
        if 'text_size' in material:
            material['text_size'] = round(style['size'] * 6)
        if 'font_path' in material and style.get('font_path'):
            material['font_path'] = str(style['font_path'])


def apply_line_subtitle_override(material, rich, line_position, template_clip, override):
    """Overlay only explicit properties after the normal template/person style."""
    if not override:
        return line_position
    slot = rich['styles'][0]
    if 'font_path' in override:
        path = override['font_path']
        slot['font'] = {'id': '', 'path': path}
        if 'font_path' in material:
            material['font_path'] = path
    if 'size' in override:
        size = override['size']
        slot['size'] = size
        if 'font_size' in material:
            material['font_size'] = size
        if 'text_size' in material:
            material['text_size'] = round(size * 6)
    if 'color' in override:
        # A preset flower effect can override the fill. Explicit colour on
        # this line wins; the speaker's preset on other lines is untouched.
        slot.pop('effectStyle', None)
        fill = slot.setdefault('fill', {'alpha': 1.0, 'content': {}})
        solid = fill.setdefault('content', {}).setdefault('solid', {})
        solid.setdefault('alpha', 1.0)
        solid['color'] = _normalize_color(override['color'])
        material['text_color'] = override['color'].lower()
        material['use_effect_default_color'] = False
    if 'stroke_color' in override or 'stroke_width' in override:
        set_text_stroke(slot, material, override)
    if 'x' not in override and 'y' not in override:
        return line_position
    position = deepcopy(line_position or {})
    transform = position.setdefault('transform', deepcopy(template_clip.get('transform') or {}))
    if 'x' in override:
        transform['x'] = override['x'] / 50 - 1
    if 'y' in override:
        transform['y'] = 1 - override['y'] / 50
    return position


def set_text_stroke(slot, material, style):
    previous = (slot.get('strokes') or [{}])[0]
    solid = previous.get('content', {}).get('solid', {})
    color = _normalize_color(style.get('stroke_color', solid.get('color', '#19120E')))
    width = style['stroke_width'] * .002 if 'stroke_width' in style else previous.get('width') or .08
    slot.pop('effectStyle', None)
    slot['strokes'] = [{'content': {'solid': {'alpha': 1.0, 'color': color}}, 'width': width}] if width else []
    material['border_color'] = '#' + ''.join(f'{round(channel * 255):02x}' for channel in color) if width else ''
    material['border_width'] = width
    material['border_alpha'] = 1.0 if width else 0.0
    flags = material.get('check_flag', 7)
    material['check_flag'] = flags | 8 if width else flags & ~8


def create_blank_template(video_path: str | Path, layout_positions: dict | None = None,
                          subtitle_style: dict | None = None, fps: int = 30,
                          version_reference: dict | None = None) -> dict:
    """Create an in-memory track scaffold for a newly created empty Jianying draft."""
    from pyJianYingDraft import (
        ClipSettings, ScriptFile, TextSegment, TextStyle, Timerange, TrackSpec,
        TrackType, VideoMaterial, VideoSegment,
    )

    video = VideoMaterial(str(video_path))
    if video.duration <= 0:
        raise ValueError('主视频素材无法读取时长，不能创建草稿时间线。')
    layout_positions = layout_positions or DEFAULT_LAYOUT_POSITIONS
    style = merge_subtitle_style(subtitle_style)
    script = ScriptFile(video.width, video.height, int(fps), True)
    tracks = {
        name: script.append_track(TrackSpec(kind, name))
        for name, kind in (
            ('main_video', TrackType.video), ('gif_left', TrackType.video),
            ('gif_right', TrackType.video), ('dialogue_text', TrackType.text),
        )
    }
    script.add_material(video)
    script.add_segment(VideoSegment(video, target_timerange=Timerange(0, video.duration)),
                       tracks['main_video'])

    placeholder = VideoMaterial(str(Path(__file__).with_name('assets') / 'transparent.gif'))
    script.add_material(placeholder)
    for side in ('left', 'right'):
        position = layout_positions.get(f'gif_{side}', DEFAULT_LAYOUT_POSITIONS[f'gif_{side}'])
        transform, scale = position['transform'], position['scale']
        settings = ClipSettings(scale_x=float(scale['x']), scale_y=float(scale['y']),
                                transform_x=float(transform['x']), transform_y=float(transform['y']))
        segment = VideoSegment(placeholder, target_timerange=Timerange(0, placeholder.duration),
                              clip_settings=settings)
        script.add_segment(segment, tracks[f'gif_{side}'])

    text_position = layout_positions.get('text_center', DEFAULT_LAYOUT_POSITIONS['text_center'])
    transform, scale = text_position['transform'], text_position['scale']
    text_clip = ClipSettings(scale_x=float(scale['x']), scale_y=float(scale['y']),
                             transform_x=float(transform['x']), transform_y=float(transform['y']))
    color = tuple(style.get('color', (1.0, 1.0, 1.0)))
    text_style = TextStyle(size=float(style.get('size', 15.0)), color=color)
    text = TextSegment('模板文字', Timerange(0, min(video.duration, 1_000_000)),
                       font_path=str(style.get('font_path') or DEFAULT_FONT_PATH),
                       style=text_style, clip_settings=text_clip)
    script.add_segment(text, tracks['dialogue_text'])
    content = json.loads(script.dumps())
    return apply_local_version(content, version_reference or detect_local_draft_version())


def build_content(template: dict, preview: dict, track_id: str | None = None,
                  *, cut_outside: bool = False,
                  audio_tracks: list[dict] | None = None,
                  audio_cache_dir: Path | None = None,
                  cut_dialogue_audio: bool = True,
                  audio_pre_ms: float = 150,
                  audio_post_ms: float = 250,
                  low_volume_threshold: float | None = None,
                  emotion_dirs: dict[str, str] | None = None,
                  selected_people: set[str] | None = None,
                  speaker_positions: dict[str, list[str]] | None = None,
                  speaker_layouts: dict[str, dict] | None = None,
                  layout_positions: dict[str, dict] | None = None,
                  subtitle_style: dict | None = None,
                  classic_layout: bool = False,
                  version_reference: dict | None = None,
                  allow_empty_voice: bool = False,
                  skip_unreliable_dialogue: bool = True) -> tuple[dict, dict]:
    tracks = preview['tracks']
    if track_id:
        tracks = [t for t in tracks if t['id'] == track_id]
    if len(tracks) != 1:
        raise ValueError('Select exactly one preview track with --track-id')
    selected = tracks[0]
    from pipeline.speech_timing import validate_dialogue_timing
    from pipeline.subtitle_override import validate_subtitle_override
    sync_ranges = validate_audio_sync_ranges(preview.get('audio_sync_ranges', []))
    sync_points = validate_audio_sync_points(preview.get('audio_sync_points', []))
    sync_us = [(round(r['start'] * 1e6), round(r['end'] * 1e6), round(r['offset_ms'] * 1000))
               for r in sync_ranges]
    sync_us = [(left, right, shift) for left, right, shift in sync_us if left < right and shift]
    audio_tracks = audio_tracks or []
    if type(cut_dialogue_audio) is not bool:
        raise ValueError('按对话裁剪音频必须为布尔值。')
    if cut_dialogue_audio:
        audio_pre_ms, audio_post_ms = float(audio_pre_ms), float(audio_post_ms)
        if not all(math.isfinite(v) and 0 <= v <= 10000 for v in (audio_pre_ms, audio_post_ms)):
            raise ValueError('音频前后扩展必须在 0–10000 毫秒之间。')
    if low_volume_threshold is not None:
        low_volume_threshold = float(low_volume_threshold)
        if not math.isfinite(low_volume_threshold) or not -120 <= low_volume_threshold <= 0:
            raise ValueError('低音量阈值必须在 -120–0 dBFS 之间。')
        if not any(t.get('role') == 'player' for t in audio_tracks) or not any(
                t.get('role') == 'game' for t in audio_tracks):
            raise ValueError('低音量对话筛选需要独立的游戏轨和麦克风轨，请在音频来源中选择阶段 3 分轨或手选游戏与麦克风轨。')
    for item in audio_tracks:
        try:
            volume = float(item.get('volume', 1.0))
        except (TypeError, ValueError) as exc:
            raise ValueError('音轨音量必须是 0–2 之间的数字比例。') from exc
        if not math.isfinite(volume) or not 0 <= volume <= 2:
            raise ValueError('音轨音量必须是 0–2 之间的数字比例。')
        if not item.get('path'):
            raise ValueError('音轨文件路径不能为空。')
        item['volume'] = volume
    out = deepcopy(template)
    fps, duration = float(out['fps']), int(out['duration'])
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError('Invalid draft fps or duration')
    if duration <= 0 or not out.get('tracks'):
        raise ValueError(
            '所选剪映草稿是空项目（时长为 0 或没有轨道）。当前生成流程需要一个含有主视频、'
            '两个 GIF 位置和文字模板的草稿作为轨道模板；空项目目前不能直接生成。')
    if sync_points:
        sync_us = effective_audio_sync_ranges(sync_us, sync_points, duration)
    videos = {m['id']: m for m in out['materials']['videos']}
    main_tracks, gif_tracks, text_tracks = [], [], []
    for track in out['tracks']:
        if track['type'] == 'text':
            text_tracks.append(track)
        elif track['type'] == 'video':
            ids = [s['material_id'] for s in track['segments']]
            if ids and all(Path(videos[mid]['path']).suffix.lower() == '.gif' for mid in ids):
                gif_tracks.append(track)
            else:
                main_tracks.append(track)
    if len(main_tracks) != 1 or len(gif_tracks) != 2 or len(text_tracks) != 1:
        raise ValueError('Expected one main video track, two GIF tracks, one text track')
    if any(len(t['segments']) != 1 for t in main_tracks + gif_tracks + text_tracks):
        raise ValueError('Each template track must contain exactly one segment')
    main = main_tracks[0]
    original = main['segments'][0]
    if (original['target_timerange'] != {'start': 0, 'duration': duration}
            or original.get('speed', 1) != 1 or original.get('reverse')
            or original.get('common_keyframes') or original.get('keyframe_refs')):
        raise ValueError('Main template must span the complete draft at normal speed without keyframes')
    # Only scene/voice records are used. UI selection and zones do not filter export.
    scenes = [c for c in selected['clips'] if c.get('track') == 'scenes']
    voices = sorted((c for c in selected['clips'] if c.get('track') == 'voice'),
                    key=lambda c: (c['start'], c['end']))
    if not scenes or (not voices and not allow_empty_voice):
        raise ValueError('Preview must contain scenes and player dialogue')
    def quiet(voice):
        level = voice.get('rms_dbfs')
        return (low_volume_threshold is not None and voice.get('sub') != 'npc'
                and isinstance(level, (int, float)) and not isinstance(level, bool)
                and math.isfinite(level) and level < low_volume_threshold)

    selected_people = selected_people if selected_people is not None else {
        speaker_key(c) for c in voices
    }
    skipped_timing_dialogues = []
    retained_voices = []
    for voice in voices:
        if speaker_key(voice) in selected_people:
            try:
                validate_dialogue_timing(voice)
            except ValueError as error:
                if not skip_unreliable_dialogue:
                    raise
                skipped_timing_dialogues.append({
                    'src': voice.get('src'), 'text': voice.get('label', ''),
                    'sub': voice.get('sub'), 'start': voice['start'], 'end': voice['end'],
                    'review_range': (voice.get('timing') or {}).get('review_range',
                                                                               [voice['start'], voice['end']]),
                    'reason': str(error), 'status': 'skipped_unreliable_timing'})
                continue
        retained_voices.append(voice)
    voices = retained_voices
    # The microphone track contains room noise and unselected speech between
    # lines. Retain only selected player dialogue, using subtitle timing.
    player_voices = [v for v in voices if v.get('sub') != 'npc'
                     and speaker_key(v) in selected_people]
    # Unselected/NPC reference rows do not drive microphone cuts or player
    # overlays. Validate only the dialogue used by this particular export.
    for voice in player_voices:
        validate_dialogue_timing(voice)
    def audio_range(voice):
        if not cut_dialogue_audio:
            return clip_range(voice, fps, duration, allow_empty=True)
        return clip_range({**voice, 'start': max(0, voice['start'] - audio_pre_ms / 1000),
                           'end': min(duration / 1e6, voice['end'] + audio_post_ms / 1000)},
                          fps, duration, allow_empty=True)

    player_intervals = [audio_range(v) for v in player_voices]
    quiet_intervals = [audio_range(v) for v in player_voices if quiet(v)]
    # Preserve audible dialogue when multiple voices share one microphone interval.
    audible_intervals = [audio_range(v) for v in player_voices
                         if not quiet(v)]

    def audio_pieces(start, end):
        edges = sorted({start, end, *(t for a, b in player_intervals
                                     for t in (a, b) if start < t < end)})
        pieces = []
        for a, b in zip(edges, edges[1:]):
            if not any(x <= a and b <= y for x, y in player_intervals):
                continue
            disabled = (any(x <= a and b <= y for x, y in quiet_intervals)
                        and not any(x <= a and b <= y for x, y in audible_intervals))
            if pieces and pieces[-1][1] == a and pieces[-1][2] == disabled:
                pieces[-1] = (pieces[-1][0], b, disabled)
            else:
                pieces.append((a, b, disabled))
        return pieces
    boundaries = {0, duration}
    intervals = []
    skipped_frame_clips = []
    for scene in scenes:
        start, end = clip_range(scene, fps, duration, allow_empty=True)
        if start == end:
            skipped_frame_clips.append(deepcopy(scene))
            continue
        intervals.append((start, end))
        boundaries.update((start, end))
    cuts = sorted(boundaries)
    source_offset = original['source_timerange']['start']
    audio_source_offset = 0
    default_audio_detached = False
    if sync_us and not audio_tracks:
        from pipeline.audio_cache import ensure_source_audio, probe_default_audio

        video_path = Path(videos[original['material_id']]['path'])
        stream_index = probe_default_audio(video_path)
        if stream_index is not None:
            # A video segment's embedded audio always follows its picture in-point.
            # Detach it so the draft can give audio and picture independent in-points.
            audio_path = ensure_source_audio(video_path, audio_cache_dir or video_path.parent / 'tmp', stream_index)
            audio_tracks = [{'name': '默认音轨', 'path': audio_path, 'volume': original.get('volume', 1.0)}]
            audio_source_offset = source_offset
            default_audio_detached = True
    if cut_outside:
        if not intervals:
            raise ValueError('预览场景按帧对齐后没有可保留的画面，请扩大场景区间。')
        play_order = selected.get('play_order') or []
        ordered_scene_ranges = {}
        if play_order:
            for scene in scenes:
                start, end = clip_range(scene, fps, duration, allow_empty=True)
                if start < end:
                    ordered_scene_ranges[scene['src']] = (start, end)
        intervals.sort()
        merged = []
        for start, end in intervals:
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        main['segments'] = []
        # Compact later timeline intervals while preserving source in-points.
        offset = 0
        source_to_target = []
        # Preserve every scene edge, including edges inside touching/overlapping scenes.
        retained = [(a, b) for start, end in merged
                    for a, b in zip([t for t in cuts if start <= t <= end],
                                    [t for t in cuts if start <= t <= end][1:])]
        if ordered_scene_ranges:
            kept = dict.fromkeys(retained)
            in_order = []
            for src in play_order:
                if src not in ordered_scene_ranges:
                    continue
                start, end = ordered_scene_ranges[src]
                for segment in retained:
                    if start <= segment[0] and segment[1] <= end and segment in kept:
                        in_order.append(segment)
                        del kept[segment]
            retained = in_order + list(kept)
        for start, end in retained:
            group_id = new_id()
            main_segment = clone_segment(original, start, end, source_start=source_offset + start)
            main_segment['target_timerange']['start'] = offset
            if audio_tracks:
                main_segment['volume'] = 0
            main_segment['group_id'] = group_id
            main['segments'].append(main_segment)
            source_to_target.append((start, end, offset, group_id))
            offset += end - start
        out['duration'] = offset
    else:
        main['segments'] = []
        source_to_target = []
        for start, end in zip(cuts, cuts[1:]):
            group_id = new_id()
            main_segment = clone_segment(original, start, end, source_start=source_offset + start)
            if audio_tracks:
                main_segment['volume'] = 0
            main_segment['group_id'] = group_id
            main['segments'].append(main_segment)
            source_to_target.append((start, end, start, group_id))

    # Reuse the same picture windows and source offsets for audio and avatars.
    audio_windows = [(left, right, shift, dst_a + left - src_a, group_id)
                     for src_a, src_b, dst_a, group_id in source_to_target
                     for left, right, shift in split_audio_sync(src_a, src_b, sync_us)]

    def target_intervals(start, end, windows):
        mapped = []
        for left, right, shift, target, group_id in windows:
            a, b = max(start + shift, left), min(end + shift, right)
            if a < b:
                mapped.append((target + a - left, target + b - left, group_id))
        return mapped

    picture_windows = [(left, right, 0, target, group_id)
                       for left, right, target, group_id in source_to_target]
    text_track = text_tracks[0]
    text_segment = text_track['segments'][0]
    text_material = next(m for m in out['materials']['texts'] if m['id'] == text_segment['material_id'])
    rich = json.loads(text_material['content'])
    if len(rich.get('styles', [])) != 1:
        raise ValueError('This exporter requires one uniform template text style')
    if any(t['segments'][0].get('common_keyframes') or t['segments'][0].get('keyframe_refs')
           for t in gif_tracks + text_tracks):
        raise ValueError('Animated template keyframes require explicit retiming support')
    text_track['segments'] = []
    gif_templates = [deepcopy(t['segments'][0]) for t in gif_tracks]
    gif_material_templates = [deepcopy(videos[t['segments'][0]['material_id']]) for t in gif_tracks]
    for t in gif_tracks:
        t['segments'] = []
    generated = []
    missing_emotions = []
    emotion_dirs = emotion_dirs or {}
    speaker_positions = speaker_positions or {}
    speaker_layouts = speaker_layouts or {}
    layout_positions = layout_positions or {}
    subtitle_style = merge_subtitle_style(subtitle_style)
    dialogue_placements = []
    for voice in voices:
        person = speaker_key(voice)
        if person not in selected_people:
            continue
        src_start, src_end = clip_range(voice, fps, duration, allow_empty=True)
        if src_start == src_end:
            skipped_frame_clips.append(deepcopy(voice))
            continue
        mapped = target_intervals(src_start, src_end, audio_windows if sync_points else picture_windows)
        if mapped:
            # Selected NPC lines also need valid source timing.
            validate_dialogue_timing(voice)
            dialogue_placements.append((voice, person, mapped))
    dialogue_placements.sort(key=lambda placement: placement[2][0][0])
    classic_subtitles = []

    for voice, person, mapped in dialogue_placements:
        content = voice.get('label')
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f"Missing dialogue text: {voice}")
        material = deepcopy(text_material)
        material['id'] = new_id()
        person_layout = speaker_layouts.get(person, {})
        line_style = merge_subtitle_style(person_layout.get('subtitle_style') or subtitle_style)
        new_rich = apply_subtitle_style(rich, line_style)
        if new_rich is rich:
            new_rich = deepcopy(rich)
        new_rich['text'] = content
        new_rich['styles'][0]['range'] = [0, len(content)]
        text_slot = person_layout.get('text_slot')
        text_key = (text_slot if str(text_slot).startswith('text_') else f'text_{text_slot}') if text_slot else None
        text_position = layout_positions.get(text_key or 'text_center')
        configure_subtitle_material(material, line_style, text_position, out.get('canvas_config'))
        if 'stroke_color' in line_style or 'stroke_width' in line_style:
            set_text_stroke(new_rich['styles'][0], material, line_style)
        override = validate_subtitle_override(voice)
        if override:
            text_position = apply_line_subtitle_override(
                material, new_rich, text_position, text_segment.get('clip') or {}, override)
        material['content'] = json.dumps(new_rich, ensure_ascii=False)
        out['materials']['texts'].append(material)
        subtitle_ids = []
        expression_ids = []
        emotion = str(voice.get('emotion') or voice.get('expression') or 'playing').strip() or 'playing'
        selected_image = match_emotion_asset(emotion_dirs.get(person), emotion,
                                             companion=person_layout.get('companion', False))
        if not selected_image:
            missing_emotions.append({'person': person, 'emotion': emotion, 'src': voice.get('src')})
        positions = speaker_positions.get(person, ['left', 'right'])
        gif_slot = person_layout.get('gif_slot')
        for slot, (gif_track, gif_template, material_template) in enumerate(
                zip(gif_tracks, gif_templates, gif_material_templates)):
            if not selected_image:
                continue
            side = 'left' if slot == 0 else 'right'
            if gif_slot:
                if side != gif_slot:
                    continue
            elif side not in positions:
                continue
            material_data = deepcopy(material_template)
            if selected_image:
                from pyJianYingDraft import VideoMaterial
                new_material = VideoMaterial(str(selected_image))
                material_data = new_material.export_json()
                material_id = new_material.material_id
            else:
                material_id = material_data['id']
            if not any(m.get('id') == material_id for m in out['materials']['videos']):
                out['materials']['videos'].append(material_data)
            for start, end, group_id in mapped:
                gif = clone_segment(gif_template, start, end, source_start=0)
                gif['material_id'] = material_id
                gif['group_id'] = group_id
                if quiet(voice):
                    gif['visible'] = False
                gif.setdefault('clip', {}).setdefault('flip', {})['horizontal'] = bool(
                    person_layout.get('flip_horizontal', False))
                placement = layout_positions.get(person_layout.get('gif_layout') or f'gif_{side}')
                if placement:
                    placement = resolve_edge_placement(placement, out.get('canvas_config') or {},
                        material_data['width'], material_data['height'])
                    gif.setdefault('clip', {}).update(deepcopy(placement))
                pieces = [gif]
                gif_track['segments'].extend(pieces)
                expression_ids.extend(piece['id'] for piece in pieces)
        for start, end, group_id in mapped:
            subtitle = clone_segment(text_segment, start, end, source_start=None)
            subtitle['material_id'] = material['id']
            subtitle['group_id'] = group_id
            if quiet(voice):
                subtitle['visible'] = False
            if text_position:
                subtitle.setdefault('clip', {}).update({k: deepcopy(text_position[k])
                    for k in ('transform', 'scale') if k in text_position})
            text_track['segments'].append(subtitle)
            if (classic_layout and gif_slot in ('left', 'right') and subtitle.get('visible', True)
                    and (person.startswith('player:') or person == 'unassigned:player')
                    and not (override and 'y' in override)):
                classic_subtitles.append((subtitle, gif_slot, material, new_rich))
            subtitle_ids.append(subtitle['id'])
        generated.append({'src': voice.get('src'), 'text': content,
                          'disabled_low_volume': quiet(voice), 'rms_dbfs': voice.get('rms_dbfs'),
                          'original_start': voice['start'], 'original_end': voice['end'],
                          'start_us': mapped[0][0], 'end_us': mapped[-1][1],
                          'subtitle_segment_ids': subtitle_ids,
                          'expression_segment_ids': expression_ids})
    if classic_subtitles:
        place_classic_overlaps(classic_subtitles, out.get('canvas_config') or {})
    overlay_tracks = {id(track): split_overlay_track(track) for track in [*gif_tracks, text_track]}
    out['tracks'] = [lane for track in out['tracks'] for lane in overlay_tracks.get(id(track), [track])]
    out['materials']['texts'] = [m for m in out['materials']['texts'] if m['id'] != text_material['id']]
    if audio_tracks:
        from pyJianYingDraft import AudioMaterial, AudioSegment, Timerange, TrackType
        from pyJianYingDraft.track import Track
        order = max((int(t.get('track_order', 0)) for t in out['tracks']), default=0) + 1
        for audio_spec in audio_tracks:
            audio = AudioMaterial(str(audio_spec['path']))
            audio_track = Track(TrackType.audio, str(audio_spec.get('name') or '音轨'), order, False)
            order += 1
            segment_groups = {}
            disabled_ids = set()
            for picture_start, picture_end, shift, target, group_id in audio_windows:
                # Dialogue cuts follow the source samples. Unavailable samples leave silence.
                start = max(picture_start - shift, -audio_source_offset)
                end = min(picture_end - shift, audio.duration - audio_source_offset)
                if start >= end:
                    continue
                pieces = (audio_pieces(start, end) if cut_dialogue_audio and audio_spec.get('role') == 'player'
                          else [(start, end, False)])
                for a, b, disabled in pieces:
                    segment = AudioSegment(audio,
                        target_timerange=Timerange(target + a + shift - picture_start, b - a),
                        source_timerange=Timerange(audio_source_offset + a, b - a), volume=audio_spec['volume'])
                    segment_groups[segment.segment_id] = group_id
                    if disabled:
                        disabled_ids.add(segment.segment_id)
                    audio_track.add_segment(segment)
            out['materials'].setdefault('audios', []).append(audio.export_json())
            audio_track_json = audio_track.export_json()
            for segment_json in audio_track_json['segments']:
                segment_json['group_id'] = segment_groups[segment_json['id']]
                if segment_json['id'] in disabled_ids:
                    segment_json['visible'] = False
            out['tracks'].append(audio_track_json)
    # The selected source video and generated expression images are the only video materials
    # retained; discard unused template GIFs and unrelated imported media.
    used_video_ids = {s['material_id'] for t in out['tracks'] if t['type'] == 'video' for s in t['segments']}
    out['materials']['videos'] = [m for m in out['materials']['videos'] if m['id'] in used_video_ids]
    out['id'] = new_id()
    report = {'preview_track_id': selected['id'], 'preview_track_name': selected['name'],
              **({'audio_sync_ranges': sync_ranges} if sync_ranges else {}),
              **({'audio_sync_points': sync_points} if sync_points else {}),
              'default_audio_detached': default_audio_detached,
              'audio_tracks': [{'name': item.get('name', ''), 'path': str(item['path']),
                               'volume': item['volume']} for item in audio_tracks],
              'cut_outside': cut_outside,
              'cut_dialogue_audio': cut_dialogue_audio,
              'audio_pre_ms': audio_pre_ms if cut_dialogue_audio else 0,
              'audio_post_ms': audio_post_ms if cut_dialogue_audio else 0,
              'mode': 'keep_scene_intervals' if cut_outside else 'split_only_keep_full_timeline',
              'fps': fps, 'duration_us': out['duration'], 'source_duration_us': duration,
              'missing_emotions': missing_emotions,
              'skipped_frame_clips': skipped_frame_clips,
              'skipped_timing_dialogues': skipped_timing_dialogues,
              'scene_count': len(scenes), 'main_segment_count': len(main['segments']),
              'latest_source_end_us': source_offset + max(end for _, end, _, _ in source_to_target),
              'dialogue_count': len(generated),
              'low_volume_threshold': low_volume_threshold,
              'disabled_dialogue_count': sum(g['disabled_low_volume'] for g in generated),
              'missing_volume_count': sum(not isinstance(v.get('rms_dbfs'), (int, float))
                                          for v in voices if v.get('sub') != 'npc'),
              'expression_segment_count': sum(len(g['expression_segment_ids']) for g in generated),
              'png_segment_count': sum(len(g['expression_segment_ids']) for g in generated),
              'gif_segment_count': 0,
              'cut_points_us': cuts, 'dialogues': generated,
              'timing': 'nearest video frame; subtitle and expression clips are split at scene boundaries and grouped with matching video clips',
              'subtitle_style': subtitle_style,
              'expression_placements': [{'material_id': g['material_id'], 'clip': g['clip']}
                                        for g in gif_templates]}
    if version_reference:
        apply_local_version(out, version_reference)
    return out, report


def sync_media_metadata(content, meta):
    """Populate the media bin as well as the timeline's material references."""
    from types import SimpleNamespace
    from pyJianYingDraft.draft_registration import DraftFolderRegistration
    registration = DraftFolderRegistration('.')
    script = SimpleNamespace(content=content, _draft_registration_context={})
    for media in registration.iter_script_media_for_meta_info(script):
        if not Path(media['path']).is_file():
            raise FileNotFoundError(f"草稿素材不存在：{media['path']}")
    registration.sync_draft_materials(meta, script)
    meta['draft_timeline_materials_size_'] = registration.calculate_timeline_materials_size(script)


def split_gif_loops(segment, material_duration, fps):
    """Repeat short GIF sources without reading beyond their available frames."""
    frame_count = math.floor(material_duration * fps / 1_000_000)
    if frame_count < 1:
        raise ValueError('表情 GIF 时长不足一帧，无法生成。')
    start = segment['target_timerange']['start']
    end = start + segment['target_timerange']['duration']
    # Work in frame indices so adjacent rounded microsecond boundaries agree.
    cursor = round(start * fps / 1_000_000)
    last = round(end * fps / 1_000_000)
    result = []
    while cursor < last:
        stop = min(last, cursor + frame_count)
        a, b = frame_us(cursor / fps, fps), frame_us(stop / fps, fps)
        # Rounding can add one microsecond to the nominal source duration.
        if b - a > material_duration:
            stop -= 1
            if stop <= cursor:
                raise ValueError('表情 GIF 无法匹配草稿帧率。')
            b = frame_us(stop / fps, fps)
        result.append(clone_segment(segment, a, b, source_start=0))
        cursor = stop
    return result


def write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def export(source: Path, preview_path: Path, output: Path, install: Path,
           track_id: str | None = None, *, cut_outside: bool = False,
           emotion_dirs: dict[str, str] | None = None,
           selected_people: set[str] | None = None,
           speaker_positions: dict[str, list[str]] | None = None,
           speaker_layouts: dict[str, dict] | None = None,
           layout_positions: dict[str, dict] | None = None,
           subtitle_style: dict | None = None,
           version_reference: dict | None = None) -> dict:
    from pyJianYingDraft import DraftCryptoConfig, JianyingDraftCryptoCodec
    from pyJianYingDraft.draft_codec import load_json_object_with_codec

    source, output = source.resolve(), output.resolve()
    if output == source or source in output.parents or output in source.parents:
        raise ValueError('Source and output directories must be separate')
    if output.exists():
        raise FileExistsError(f'Refusing to overwrite an existing draft: {output}')
    codec = JianyingDraftCryptoCodec(DraftCryptoConfig(jy_install_dir=install))
    main = next((source / n for n in ('draft_content.json', 'draft_info.json')
                 if (source / n).is_file()), None)
    if main is None:
        raise FileNotFoundError('No draft main file found')
    source_hash = hashlib.sha256(main.read_bytes()).hexdigest()
    template, _source_encrypted = load_json_object_with_codec(main, content_codec=codec)
    preview = load_preview_for_draft(preview_path)
    ref = version_reference or detect_local_draft_version(source.parent, install)
    draft, report = build_content(template, preview, track_id,
                                  cut_outside=cut_outside, emotion_dirs=emotion_dirs,
                                  audio_cache_dir=preview_path.parent / 'tmp',
                                  selected_people=selected_people,
                                  speaker_positions=speaker_positions,
                                  speaker_layouts=speaker_layouts,
                                  layout_positions=layout_positions,
                                  subtitle_style=subtitle_style,
                                  version_reference=ref)
    # Keep all local resources but leave old recovery snapshots and temporary files behind.
    shutil.copytree(source, output, ignore=shutil.ignore_patterns('.backup', '*.bak', '*.tmp'))
    draft['name'] = output.name
    serialized = json.dumps(draft, ensure_ascii=False)
    output_main = output / 'draft_content.json'
    # Jianying 6.0.1 native drafts use the encrypted draft_content format.
    output_main.write_bytes(codec.encode(serialized))
    # Avoid conflicting main files and emit the same canonical format as the app.
    for name in ('draft_info.json', 'draft_content.json'):
        if name != output_main.name and (output / name).exists():
            (output / name).unlink()
    meta_path = source / 'draft_meta_info.json'
    if meta_path.exists():
        meta, meta_encrypted = load_json_object_with_codec(meta_path, content_codec=codec)
        meta.update(draft_id=draft['id'], draft_name=output.name,
                    draft_fold_path=output.as_posix(), draft_root_path=str(output.parent),
                    tm_duration=draft['duration'], tm_draft_modified=int(time.time() * 1e6),
                    draft_new_version=draft.get('new_version', ''))
        sync_media_metadata(draft, meta)
        meta_text = json.dumps(meta, ensure_ascii=False)
        (output / meta_path.name).write_bytes(codec.encode(meta_text) if meta_encrypted else meta_text.encode('utf-8'))
    actual, encrypted = load_json_object_with_codec(output_main, content_codec=codec)
    if actual != draft:
        raise RuntimeError('Saved draft differs after decoding')
    if hashlib.sha256(main.read_bytes()).hexdigest() != source_hash:
        raise RuntimeError('Source draft changed during export')
    report.update(source=str(source), output=str(output), source_sha256=source_hash,
                  source_unchanged=True, encrypted=encrypted, roundtrip_verified=True,
                  preview_revision=preview.get('revision'))
    # Diagnostics are kept next to the draft, outside the app's draft directory.
    write_json(output.parent / f'{output.name}.decoded.json', draft)
    write_json(output.parent / f'{output.name}.report.json', report)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--template', required=True, type=Path)
    parser.add_argument('--preview', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--jy-install-dir', required=True, type=Path)
    parser.add_argument('--track-id')
    parser.add_argument('--cut-outside', action='store_true')
    parser.add_argument('--subtitle-style',
                        help="'default' for the supplied Jianying preset, or a JSON file with overrides")
    args = parser.parse_args()
    subtitle_style = None
    if args.subtitle_style:
        if args.subtitle_style == 'default':
            subtitle_style = deepcopy(DEFAULT_SUBTITLE_STYLE)
        else:
            subtitle_style = json.loads(Path(args.subtitle_style).read_text(encoding='utf-8'))
    report = export(args.template, args.preview, args.output, args.jy_install_dir,
                    args.track_id, cut_outside=args.cut_outside,
                    subtitle_style=subtitle_style)
    print(json.dumps({k: report[k] for k in ('main_segment_count', 'dialogue_count',
                                          'png_segment_count', 'gif_segment_count',
                                          'roundtrip_verified')}, indent=2))


if __name__ == '__main__':
    main()
