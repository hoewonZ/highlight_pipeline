"""Sparse presentation overrides owned by one preview dialogue clip."""

import math
import re

KEY = 'subtitle_override'
_LIMITS = {'size': (1, 100), 'x': (0, 100), 'y': (0, 100), 'stroke_width': (0, 100)}
_COLORS = ('color', 'stroke_color')


def validate_subtitle_override(clip):
    value = clip.get(KEY)
    if value is None:
        return {}
    if clip.get('track') != 'voice' or not isinstance(value, dict) or (
            set(value) - {*_LIMITS, *_COLORS, 'font_path'}):
        raise ValueError('单句字幕样式无效：仅支持预览对白')
    for key, (low, high) in _LIMITS.items():
        if key in value and (type(value[key]) not in (int, float)
                             or not low <= value[key] <= high or not math.isfinite(value[key])):
            raise ValueError(f'单句字幕 {key} 必须在 {low}–{high} 之间')
    for key in _COLORS:
        if key in value and (not isinstance(value[key], str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', value[key])):
            raise ValueError('单句字幕颜色和描边颜色格式为 #RRGGBB')
    if 'font_path' in value and (not isinstance(value['font_path'], str)
                                or not re.fullmatch(r'[A-Za-z]:[\\/][^\x00-\x1f]+\.(?:ttf|otf|ttc)',
                                                    value['font_path'], re.IGNORECASE)):
        raise ValueError('单句字幕请选择本机字体文件（TTF/OTF/TTC）')
    return value
