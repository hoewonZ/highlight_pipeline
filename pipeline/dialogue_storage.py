"""Persist manual dialogue annotations without replacing transcription fields."""
from copy import deepcopy
import hashlib
import json
import math
import os
import re
from pathlib import Path
import tempfile

from pipeline.emotion_mapping import emotion_map


EMOTIONS = tuple(emotion_map())


class DialogueRevisionConflict(ValueError):
    pass


def is_voice_group(speaker):
    return isinstance(speaker, str) and re.fullmatch(r'player[1-9]\d*', speaker) is not None


def is_ungrouped_player(speaker):
    return speaker in ('player', 'player_unknown')


def voice_groups(document):
    if not document.get('player_voice', {}).get('count'):
        return set()
    return {row['speaker'] for row in document.get('speech', []) if is_voice_group(row.get('speaker'))}


def normalize_player_ids(document):
    result = deepcopy(document)
    players = result.get('players', [])
    next_id = max([p['id'] for p in players if type(p.get('id')) is int] or [0])+1
    aliases = {}
    for player in players:
        if isinstance(player['id'], str):
            old = player['id']
            if old not in aliases:
                aliases[old] = next_id
                next_id += 1
            player['id'] = aliases[old]
    for row in result.get('speech', []):
        for field in ('player_id', 'manual_player_id', 'player_override_id'):
            if isinstance(row, dict) and isinstance(row.get(field), str) and row[field] in aliases:
                row[field] = aliases[row[field]]
    if isinstance(result.get('voice_bindings'), dict):
        result['voice_bindings'] = {
            key: aliases.get(value, value) if isinstance(value, str) else value
            for key, value in result['voice_bindings'].items()
        }
    return result


def dialogue_hash(document):
    projection = [
        [[p['id'], p['name'], (p.get('color') or '').lower()] for p in document.get('players', [])],
        [[str(math.floor(float(s.get('start') or 0)*1000+.5)),
          str(math.floor(float(s.get('end') or 0)*1000+.5)),
          s.get('speaker') or '', s.get('text') or '', s.get('player_id'), s.get('emotion')]
         for s in document.get('speech', [])],
    ]
    return hashlib.sha256(json.dumps(projection, ensure_ascii=False,
                                    separators=(',', ':')).encode('utf-8')).hexdigest()


def read_dialogue_storage(result_dir):
    path = Path(result_dir) / 'speech.json'
    raw = path.read_bytes() if path.exists() else b''
    doc = json.loads(raw.decode('utf-8-sig')) if raw else {'speech': [], 'stats': {}}
    return dict(document=doc, revision=hashlib.sha256(raw).hexdigest(),
                dialogue_hash=dialogue_hash(doc), path=str(path))


def apply_annotations(original, incoming):
    if not isinstance(incoming, dict) or not isinstance(incoming.get('speech'), list):
        raise ValueError('对话文件必须包含speech数组')
    players = incoming.get('players', [])
    if not isinstance(players, list):
        raise ValueError('players必须为数组')
    ids, names = set(), set()
    for p in players:
        if (not isinstance(p, dict) or not ((type(p.get('id')) is int and 0 < p['id'] <= 9007199254740991)
                                          or (isinstance(p.get('id'), str) and bool(p['id'])))
                or not isinstance(p.get('name'), str) or not p['name'].strip()
                or len(p['name']) > 80 or p['id'] in ids or p['name'].strip() in names):
            raise ValueError('玩家编号或名称无效或重复')
        ids.add(p['id'])
        names.add(p['name'].strip())
        color = p.get('color', '')
        if not isinstance(color, str) or (color and not re.fullmatch(r'#[0-9a-fA-F]{6}', color)):
            raise ValueError('玩家颜色必须为六位十六进制颜色')
    if len(original.get('speech', [])) != len(incoming['speech']):
        raise ValueError('对话数量已变化，请重新加载')
    incoming = normalize_player_ids(incoming)
    players = incoming.get('players', [])
    ids = {p['id'] for p in players}
    grouped = bool(original.get('player_voice', {}).get('count'))
    result = normalize_player_ids(original) if grouped else deepcopy(original)
    result['players'] = [dict(id=p['id'], name=p['name'].strip(), color=p.get('color', '').lower()) for p in players]
    if grouped:
        bindings = incoming.get('voice_bindings', original.get('voice_bindings', {}))
        groups = voice_groups(original)
        if (not isinstance(bindings, dict) or any(key not in groups or type(value) is not int or value not in ids
                                                  for key, value in bindings.items())):
            raise ValueError('声纹组或绑定的玩家无效')
        result['voice_bindings'] = bindings
    for source, patch in zip(result.get('speech', []), incoming['speech']):
        if not isinstance(patch, dict):
            raise ValueError('对话标记无效')
        if any(source.get(k) != patch.get(k) for k in ('start', 'end', 'text', 'speaker')):
            raise ValueError('此接口仅保存玩家与表情，不允许改变原转写内容或时间')
        player, emotion = patch.get('player_id'), patch.get('emotion')
        speaker = source.get('speaker')
        if grouped and is_voice_group(speaker):
            if 'player_override_id' in patch:
                source['player_override_id'] = patch['player_override_id']
            else:
                source.pop('player_override_id', None)
            manual_id = source.get('manual_player_id')
            player = source.get('player_override_id', bindings.get(
                speaker, manual_id if type(manual_id) is int and manual_id in ids else None))
        if player is not None and (type(player) is not int or player not in ids):
            raise ValueError('对话引用了不存在的玩家')
        if emotion is not None and emotion not in EMOTIONS:
            raise ValueError('对话表情无效')
        if grouped and is_ungrouped_player(speaker):
            source.pop('player_override_id', None)
            source['manual_player_id'] = player
        source['player_id'], source['emotion'] = player, emotion
    result['dialogue_hash'] = dialogue_hash(result)
    return result


def save_dialogue_storage(result_dir, incoming, revision):
    current = read_dialogue_storage(result_dir)
    if current['revision'] != revision:
        raise DialogueRevisionConflict('speech.json已被其他页面或流水线修改，请重新加载后再保存')
    doc = apply_annotations(current['document'], incoming)
    return write_dialogue_storage(result_dir, doc, revision)


def save_preview_dialogue_text(result_dir, updates, revision):
    """Explicitly copy player preview text back without changing source timing."""
    current = read_dialogue_storage(result_dir)
    if current['revision'] != revision:
        raise DialogueRevisionConflict('speech.json已变化，请重新加载后再同步')
    if not isinstance(updates, list) or not updates:
        raise ValueError('必须提供要同步的玩家对白')
    doc = deepcopy(current['document'])
    seen = set()
    for update in updates:
        if not isinstance(update, dict):
            raise ValueError('对白同步数据无效')
        match = re.fullmatch(r'sp(\d+)', str(update.get('src', '')))
        index = int(match[1]) if match else -1
        if not 0 <= index < len(doc['speech']) or index in seen:
            raise ValueError('来源对白不存在或重复')
        seen.add(index)
        row = doc['speech'][index]
        if not (is_voice_group(row.get('speaker')) or is_ungrouped_player(row.get('speaker'))):
            raise ValueError('仅允许同步玩家对白文字')
        text = update.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > 10000:
            raise ValueError('对白文字不能为空且不能超过10000字')
        if row.get('text') != update.get('expected_text'):
            raise DialogueRevisionConflict('来源对白文字已变化，请重新加载后再同步')
        row['text'] = text
    return write_dialogue_storage(result_dir, doc, revision)


def write_dialogue_storage(result_dir, doc, revision):
    path = Path(result_dir) / 'speech.json'
    doc['dialogue_hash'] = dialogue_hash(doc)
    payload = (json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False)+'\n').encode('utf-8')
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.speech.tmp', delete=False) as stream:
            staging = stream.name
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if read_dialogue_storage(result_dir)['revision'] != revision:
            raise DialogueRevisionConflict('对话文件已变化，请重新加载后再保存')
        os.replace(staging, path)
    finally:
        if staging and os.path.exists(staging):
            os.unlink(staging)
    return dict(document=doc, revision=hashlib.sha256(payload).hexdigest(),
                dialogue_hash=doc['dialogue_hash'], path=str(path))
