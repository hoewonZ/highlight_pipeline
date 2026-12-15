"""Shared expression-name mapping for dialogue annotation and Jianying drafts."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path


CONFIG_PATH = Path(__file__).with_name('emotions.json')
COMPANION_CONFIG_PATH = Path(__file__).with_name('companion_emotions.json')


@lru_cache(maxsize=1)
def emotion_map() -> dict[str, dict]:
    """Load the project-owned expression map used by the native timeline and draft export."""
    data = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or not data:
        raise ValueError(f'表情配置无效: {CONFIG_PATH}')
    for key, entry in data.items():
        if (not isinstance(key, str) or not key.strip() or not isinstance(entry, dict)
                or not isinstance(entry.get('name'), str) or not entry['name'].strip()
                or not isinstance(entry.get('label'), str) or not entry['label'].strip()
                or not isinstance(entry.get('gif'), str) or Path(entry['gif']).name != entry['gif']
                or (entry.get('source_image') is not None and
                    (not isinstance(entry['source_image'], str)
                     or Path(entry['source_image']).name != entry['source_image']))
                or type(entry.get('common')) is not bool):
            raise ValueError(f'表情映射配置项无效: {key!r}')
    return data


def emotion_gif_name(key: str | None) -> str | None:
    """Return the GIF filename configured for a dialogue emotion key."""
    entry = emotion_map().get(str(key or '').strip().casefold())
    return entry.get('gif') if entry else None


@lru_cache(maxsize=1)
def companion_emotion_map() -> dict[str, str]:
    """Load the PNG overrides used for players in companion mode."""
    data = json.loads(COMPANION_CONFIG_PATH.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.keys() != emotion_map().keys():
        raise ValueError(f'陪伴表情配置必须覆盖所有预览表情键：{COMPANION_CONFIG_PATH}')
    for key, filename in data.items():
        if (not isinstance(filename, str) or '/' in filename or '\\' in filename
                or Path(filename).suffix.casefold() != '.png'):
            raise ValueError(f'陪伴表情配置项必须是 PNG 文件名：{key!r}')
    return data


def emotion_image_name(key: str | None, *, companion: bool = False) -> str | None:
    """Return the configured PNG filename used by the current draft generator."""
    key = str(key or '').strip().casefold()
    if companion:
        return companion_emotion_map().get(key)
    entry = emotion_map().get(key)
    return entry.get('source_image') if entry else None


def match_emotion_asset(folder: str | Path | None, key: str | None,
                        media_type: str = 'png', *, companion: bool = False) -> Path | None:
    """Match a configured image or GIF by filename, case-insensitively.

    The draft generator currently requests PNG. GIF lookup remains available at
    this API boundary for a future switch without changing the shared mapping.
    """
    kind = media_type.casefold()
    if kind == 'png':
        name = emotion_image_name(key, companion=companion)
        root = resolve_expression_directory(folder)
    elif kind == 'gif':
        name = emotion_gif_name(key)
        root = Path(folder).expanduser() if folder else None
    else:
        raise ValueError("media_type must be 'png' or 'gif'")
    if not name or root is None or not root.is_dir():
        return None
    expected = name.casefold()
    try:
        return next((path for path in root.iterdir()
                     if path.is_file() and path.name.casefold() == expected), None)
    except OSError:
        return None


def resolve_expression_directory(folder: str | Path | None) -> Path | None:
    """Resolve only the directory explicitly selected in the draft generator."""
    return Path(folder).expanduser() if folder else None


def emotion_preview_gif_names() -> list[str]:
    """GIF filenames in preview preference order (common expressions first)."""
    entries = emotion_map()
    return [entry['gif'] for _, entry in sorted(
        entries.items(), key=lambda item: (not item[1]['common'], item[0]))]


def emotion_preview_image_names(*, companion: bool = False) -> list[str]:
    """PNG filenames in preview preference order, starting with the default pose."""
    entries = emotion_map()
    keys = sorted(entries, key=lambda key: (key != 'playing', not entries[key]['common'], key))
    return list(dict.fromkeys(name for key in keys
                              if (name := emotion_image_name(key, companion=companion))))
