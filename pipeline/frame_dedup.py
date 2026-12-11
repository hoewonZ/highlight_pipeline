"""CPU-only similarity filtering of a scene's sampled images."""
import math
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image


def image_signature(path):
    with Image.open(path) as image:
        pixels = np.asarray(image.convert('RGB').resize((160, 96), Image.Resampling.BILINEAR),
                            dtype=np.float32)
    return pixels.reshape(6, 16, 10, 16, 3).transpose(0, 2, 4, 1, 3).reshape(-1, 256)


def image_similarity(a, b):
    """RGB block SSIM; low-scoring blocks help retain localized visual changes."""
    ma, mb = a.mean(axis=1), b.mean(axis=1)
    da, db = a - ma[:, None], b - mb[:, None]
    scores = ((2 * ma * mb + 6.5025) * (2 * (da * db).mean(axis=1) + 58.5225)) / (
        (ma * ma + mb * mb + 6.5025) *
        ((da * da).mean(axis=1) + (db * db).mean(axis=1) + 58.5225))
    return float(np.clip(min(scores.mean(), np.quantile(scores, .05)), 0, 1))


def deduplicate_frames(paths, threshold=.98):
    """Return representative indices and a mapping for EVERY original sample."""
    if not math.isfinite(threshold) or not 0 < threshold <= 1:
        raise ValueError('图片相似度阈值必须大于0且不超过1')
    kept, signatures, mapping, similarities = [], [], [], []
    for index, path in enumerate(paths):
        signature = image_signature(path)
        scores = [image_similarity(signature, old) for old in signatures]
        best = int(np.argmax(scores)) if scores else None
        if best is not None and scores[best] >= threshold:
            mapping.append(best)
            similarities.append(scores[best])
        else:
            mapping.append(len(kept))
            similarities.append(1.0)
            kept.append(index)
            signatures.append(signature)
    return kept, mapping, similarities


def plan_scene_dedup(groups, threshold=.98, workers=4, enabled=True):
    """Compare independent scenes concurrently, yielding plans in input order."""
    if not 1 <= workers <= 16:
        raise ValueError('CPU图片去重线程数必须在1~16之间')

    def plan(paths):
        indices = list(range(len(paths)))
        fallback = (indices, indices.copy(), [1.0] * len(paths))
        if not enabled or len(paths) < 2:
            return (*fallback, None)
        try:
            return (*deduplicate_frames(paths, threshold), None)
        except (OSError, ValueError) as exc:
            return (*fallback, str(exc))

    if workers == 1 or len(groups) < 2 or not enabled or all(len(g) < 2 for g in groups):
        yield from map(plan, groups)
    else:
        # Workers only read images and produce plans. The caller updates scenes.
        with ThreadPoolExecutor(max_workers=min(workers, len(groups)), thread_name_prefix='scene-dedup') as pool:
            yield from pool.map(plan, groups)
