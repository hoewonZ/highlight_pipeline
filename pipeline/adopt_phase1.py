"""Validate and adopt a completed, unclassified legacy phase-one result."""
from copy import deepcopy
from datetime import datetime, timezone
import math
from pathlib import Path

from PIL import Image

from pipeline.checkpoints import fingerprint, identity, phase1_key, scene_images_key
from pipeline.common import read_json, write_json


def adopt_completed_phase1(cfg, provenance):
    path = Path(cfg['paths']['scenes'])
    original = path.read_bytes()
    data = read_json(path)
    if data.get('phase1_checkpoint'):
        raise ValueError('已有新版存档，不重复导入')
    if data.get('scene_postprocess_version') or data.get('death_candidates'):
        raise ValueError('需要阶段一原始场景结果，不能将后处理结果冒充原始存档')
    settings = cfg['phase1']['scene']
    normalize = lambda values: {k: v for k, v in values.items() if k != 'thumbnail_workers'}
    if normalize(data.get('detection_config', {})) != normalize(settings):
        raise ValueError('场景检测参数不一致')
    source = identity(cfg['video'])
    if source != identity(data.get('video', '')) or source[-1] is None:
        raise ValueError('视频来源不一致或视频不可用')
    started = datetime.fromisoformat(provenance['started_at']).timestamp()
    if path.stat().st_mtime < started or source[-1] / 1e9 > started:
        raise ValueError('结果早于本次任务，或视频在任务开始后发生变化')
    rows = deepcopy(data.get('scenes', []))
    stats = data.get('stats', {})
    fps, duration = float(stats.get('fps', 0)), float(stats.get('duration_sec', 0))
    if not rows or len(rows) != stats.get('n_scenes') or fps <= 0 or duration <= 0:
        raise ValueError('场景统计不完整')
    previous_end = 0.0
    count = 0
    frames = Path(cfg['tmp']['frames']).resolve()
    for idx, row in enumerate(rows, 1):
        start, end = row['start'], row['end']
        if (row['idx'] != idx or not math.isfinite(start) or not math.isfinite(end)
                or end <= start or abs(start - previous_end) > .002):
            raise ValueError(f'场景#{idx}编号或区间不连续')
        previous_end = end
        planned = int(settings.get('images_per_scene', 2 if settings.get('include_midpoint') else 1))
        if end-start < settings['min_scene_len_sec'] - 1e-6:
            planned = 1
        names, times, roles = (row.get(k, []) for k in ('frames', 'frame_times', 'frame_roles'))
        expected_roles = {1: ['start'], 2: ['start', 'midpoint'],
                          4: ['start', 'quarter', 'midpoint', 'three_quarter']}[planned]
        if len(names) != planned or len(times) != planned or roles != expected_roles:
            raise ValueError(f'场景#{idx}截图或采样信息不完整')
        files = {}
        for name, stamp in zip(names, times):
            image_path = (frames / name).resolve()
            if image_path.parent != frames or not start-.001 <= stamp < end+.001:
                raise ValueError(f'场景#{idx}图片路径或采样时间无效')
            if image_path.stat().st_mtime < started:
                raise ValueError(f'场景#{idx}截图早于本次任务')
            with Image.open(image_path) as image:
                image.load()
                if image.width != settings['thumb_width'] or image.height <= 0:
                    raise ValueError(f'场景#{idx}图片尺寸不一致')
            files[name] = identity(image_path)
            count += 1
        row.update(planned_frames=planned, frame_files=files)
    # Container duration can include a short audio tail beyond the last video frame.
    if abs(previous_end-duration) > max(1., 2/fps):
        raise ValueError('场景未覆盖完整视频时长')
    imported = datetime.now(timezone.utc).isoformat()
    manifest = dict(version=1, imported_at=imported, source=source, provenance=provenance,
                    detection_config=settings, death_config=cfg.get('death_detect'),
                    result_before=fingerprint(original.hex()), scenes=len(rows), images=count,
                    scan_measurements_available=False)
    root = Path(cfg['tmp_dir']) / 'checkpoints' / 'phase1'
    archive = root / 'legacy-import' / provenance['task_id']
    archive.mkdir(parents=True, exist_ok=True)
    backup = archive / 'scenes.original.json'
    with backup.open('xb') as output:
        output.write(original)
    write_json(archive / 'provenance.json', manifest)
    image_dir = root / ('images-' + scene_images_key(cfg['video'], settings))
    for row in rows:
        write_json(image_dir / f"{row['idx']}.json", {k: row[k] for k in
            ('idx', 'frames', 'frame_times', 'frame_roles', 'frame_files')})
    if path.read_bytes() != original:
        raise RuntimeError('导入期间场景文件发生变化，保留备份，未覆盖结果')
    data['scenes'] = rows
    data['phase1_inputs'] = deepcopy(rows)
    data['phase1_checkpoint'] = dict(key=phase1_key(cfg), complete=True,
                                    imported_from_legacy=True, provenance=str(archive / 'provenance.json'))
    write_json(path, data)
    return dict(scenes=len(rows), images=count, backup=str(backup), manifest=str(archive / 'provenance.json'))
