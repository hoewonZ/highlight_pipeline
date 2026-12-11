"""Save preview scene edits with one original backup and atomic replacement."""
from collections import Counter
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile


class SceneRevisionConflict(ValueError):
    pass


def read_scene_storage(result_dir):
    path = Path(result_dir) / 'scenes.json'
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raw = b''
    document = json.loads(raw.decode('utf-8-sig')) if raw else {'scenes': [], 'stats': {}}
    return dict(document=document, revision=hashlib.sha256(raw).hexdigest(), path=str(path))


def validate_scene_document(document):
    if not isinstance(document, dict) or not isinstance(document.get('scenes'), list):
        raise ValueError('场景文件必须包含scenes数组')
    result = deepcopy(document)
    ids, lengths = set(), []
    for scene in result['scenes']:
        if not isinstance(scene, dict) or type(scene.get('idx')) is not int or scene['idx'] < 1:
            raise ValueError('场景编号必须为正整数')
        if scene['idx'] in ids:
            raise ValueError('场景编号重复')
        ids.add(scene['idx'])
        start, end = scene.get('start'), scene.get('end')
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start):
            raise ValueError(f"场景#{scene['idx']}的时间区间无效")
        if 'category' in scene and not isinstance(scene['category'], str):
            raise ValueError('场景类别必须是文字')
        lengths.append(end-start)
    stats = result.get('stats', {})
    if not isinstance(stats, dict):
        raise ValueError('stats必须为对象')
    stats.update(n_scenes=len(ids),
                 category_counts=dict(Counter(s.get('category','unknown') for s in result['scenes'])),
                 death_scenes=sum(s.get('category')=='death' for s in result['scenes']),
                 scene_len_mean=round(sum(lengths)/len(lengths),2) if lengths else 0,
                 scene_len_min=round(min(lengths),2) if lengths else 0,
                 scene_len_max=round(max(lengths),2) if lengths else 0)
    result['stats'] = stats
    next_idx = result.get('next_scene_idx',1)
    if type(next_idx) is not int or next_idx < 1:
        raise ValueError('next_scene_idx必须为正整数')
    result['next_scene_idx'] = max(max(ids,default=0)+1, next_idx)
    return result


def save_scene_storage(result_dir, document, revision):
    path = Path(result_dir) / 'scenes.json'
    backup = path.with_name('scenes.json.bak')
    current = read_scene_storage(result_dir)
    if revision != current['revision']:
        raise SceneRevisionConflict('scenes.json已被其他页面或流水线修改，请重新加载后再保存')
    document = validate_scene_document(document)
    payload = (json.dumps(document,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode('utf-8')
    path.parent.mkdir(parents=True,exist_ok=True)
    staging = None
    created_backup = False
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,suffix='.scenes.tmp',delete=False) as stream:
            staging = stream.name
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            if backup.exists() and not backup.is_file():
                raise ValueError('scenes.json.bak已存在但不是文件，无法保存')
            if not backup.exists():
                original = path.read_bytes()
                if hashlib.sha256(original).hexdigest() != revision:
                    raise SceneRevisionConflict('场景文件已变化，请重新加载后再保存')
                try:
                    with backup.open('xb') as stream:
                        try:
                            stream.write(original)
                            stream.flush()
                            os.fsync(stream.fileno())
                        except BaseException:
                            stream.close()
                            backup.unlink(missing_ok=True)
                            raise
                    created_backup = True
                except FileExistsError:
                    pass  # Another saver created the one-time backup first.
        if read_scene_storage(result_dir)['revision'] != revision:
            raise SceneRevisionConflict('场景文件已变化，请重新加载后再保存')
        os.replace(staging,path)
        return dict(revision=hashlib.sha256(payload).hexdigest(),path=str(path),
                    backup_path=str(backup) if backup.is_file() else None,
                    backup_created=created_backup,document=document)
    finally:
        if staging and os.path.isfile(staging):
            os.unlink(staging)
