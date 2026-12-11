"""CPU energy VAD and ASR window planning, in original recording time."""
import math

import numpy as np


def merge_voiced_regions(regions, merge_gap=0.6, min_dur=0.15):
    """Only bridge nearby regions; isolated short noise never extends a distant one."""
    if merge_gap < 0 or min_dur < 0:
        raise ValueError("VAD merge_gap / min_dur 不能为负数")
    merged = []
    for start, end in sorted(regions):
        if end <= start:
            continue
        if merged and start - merged[-1][1] <= merge_gap + 1e-9:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return [(s, e) for s, e in merged if e - s + 1e-9 >= min_dur]


def energy_regions(data, sr, cfg):
    """Calculate RMS in bounded vectorized CPU blocks, including the audio tail."""
    data = np.asarray(data, dtype=np.float32)
    if data.ndim != 1 or sr <= 0:
        raise ValueError("VAD 需要单声道波形和正采样率")
    win, hop = int(sr * cfg["win"]), int(sr * cfg["hop"])
    if not 0 < hop <= win:
        raise ValueError("VAD 需要 0 < hop <= win")
    if len(data) == 0:
        return []
    nframes = math.ceil(len(data) / hop)
    voiced = np.empty(nframes, dtype=bool)
    for offset in range(0, nframes, 4096):
        count = min(4096, nframes - offset)
        start = offset * hop
        required = (count - 1) * hop + win
        block = data[start:min(len(data), start + required)]
        if len(block) < required:
            block = np.pad(block, (0, required - len(block)))
        frames = np.lib.stride_tricks.sliding_window_view(block, win)[::hop][:count]
        valid_lengths = np.minimum(win, len(data) - (offset + np.arange(count)) * hop)
        rms = np.sqrt(np.sum(frames * frames, axis=1) / valid_lengths)
        voiced[offset:offset + count] = 20 * np.log10(rms + 1e-9) > cfg["sil_db"]
    changes = np.diff(np.r_[0, voiced.astype(np.int8), 0])
    starts, ends = np.flatnonzero(changes == 1), np.flatnonzero(changes == -1)
    return [(float(s * hop / sr), float(min(len(data), (e - 1) * hop + win) / sr))
            for s, e in zip(starts, ends)]


def plan_asr_chunks(regions, duration, pad=0.3, max_chunk=30.0, pack_gap=5.0):
    """Union context overlaps and pack nearby speech without removing time gaps.

    Gaps larger than pack_gap stay separate. Every returned bound refers directly
    to source audio; no concatenation/time remapping is required.
    """
    if not all(math.isfinite(v) for v in (duration, pad, max_chunk, pack_gap)):
        raise ValueError("ASR 分块参数必须为有限数字")
    if duration < 0 or pad < 0 or max_chunk <= 0 or pack_gap < 0:
        raise ValueError("ASR max_chunk 必须大于 0，其余分块参数不能为负")
    intervals = []
    for start, end in regions:
        if not math.isfinite(start) or not math.isfinite(end):
            raise ValueError("ASR 区间必须为有限数字")
        if end <= start:
            continue
        start, end = max(0.0, start - pad), min(duration, end + pad)
        if end > start:
            intervals.append((start, end))
    # Padding can overlap even when raw VAD regions do not. Decode the union once.
    union = []
    for start, end in sorted(intervals):
        if union and start <= union[-1][1] + 1e-9:
            union[-1] = (union[-1][0], max(end, union[-1][1]))
        else:
            union.append((start, end))
    packed = []
    for start, end in union:
        if (packed and start - packed[-1][1] <= pack_gap + 1e-9
                and end - packed[-1][0] <= max_chunk + 1e-9):
            packed[-1] = (packed[-1][0], end)
        else:
            packed.append((start, end))
    chunks = []
    for start, end in packed:
        # Balance a long interval, avoiding a 30s + tiny tail pattern.
        count = max(1, math.ceil((end - start) / max_chunk - 1e-9))
        step = (end - start) / count
        chunks.extend((start + i * step, end if i == count - 1 else start + (i + 1) * step)
                      for i in range(count))
    return chunks
