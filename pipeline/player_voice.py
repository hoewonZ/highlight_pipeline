"""Classify existing player dialogue intervals by voice, without changing the transcript."""
from collections import Counter
from pathlib import Path


MODEL_ID = "microsoft/wavlm-base-plus-sv"
DEFAULT_PLAYER_COUNT = 2
MAX_PLAYERS = 16
MAX_GPU_BATCH = 16
MAX_BATCH_SAMPLES = 60 * 16000


def independent_voice_windows(audio, sample_rate=16000):
    """Build non-overlapping acoustic windows without consulting ASR output."""
    import math
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    vad = VadOptions(threshold=.45, min_speech_duration_ms=80,
                     min_silence_duration_ms=180, speech_pad_ms=35)
    spans = get_speech_timestamps(audio, vad)
    merged = []
    for span in spans:
        a, b = span['start'] / sample_rate, span['end'] / sample_rate
        if merged and a - merged[-1][1] <= .35 and b - merged[-1][0] <= 4.5:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    windows = []
    for a, b in merged:
        count = max(1, math.ceil((b - a) / 4.5))
        for i in range(count):
            start, end = a + (b - a) * i / count, a + (b - a) * (i + 1) / count
            if end - start >= .4:
                windows.append(dict(start=start, end=end, text=''))
    return windows


def map_voice_windows(rows, windows):
    """Require a clear majority of acoustic evidence; mixed lines stay unknown."""
    for row in rows:
        votes = Counter()
        total = 0.0
        for window in windows:
            overlap = min(row['end'], window['end']) - max(row['start'], window['start'])
            if overlap <= 0:
                continue
            total += overlap
            speaker = window.get('speaker', 'player_unknown')
            if speaker.startswith('player') and speaker not in ('player', 'player_unknown'):
                votes[speaker] += overlap
        row['speaker'] = 'player_unknown'
        if total and votes:
            speaker, duration = votes.most_common(1)[0]
            if duration / total >= .8:
                row['speaker'] = speaker
        row['speaker_assignment'] = dict(method='independent_vad',
            voiced_overlap_sec=round(total, 3),
            votes_sec={key: round(value, 3) for key, value in votes.items()})
    return dict(sorted(Counter(r['speaker'] for r in rows).items()))


def classify_independent_voices(rows, audio, count, model_dir, device):
    windows = independent_voice_windows(audio)
    groups = classify_player_voices(windows, audio, count, model_dir, device)
    before = len(rows)
    rows[:] = split_voice_turns(rows, windows)
    result = map_voice_windows(rows, windows)
    return result, dict(method='independent_vad', window_count=len(windows),
                        window_groups=groups, turn_split_added=len(rows) - before)


def split_voice_turns(rows, windows):
    """Split only when word timing supports two sustained speaker assignments."""
    import copy
    import re
    output = []
    normalize = lambda s: re.sub(r'\W', '', s).lower()
    for row in rows:
        words = row.get('timing', {}).get('words', [])
        # Uncertain/mismatched alignment is not evidence for a new cut.
        if ('player_override_id' in row or row.get('manual_player_id') is not None
                or row.get('timing', {}).get('status') != 'aligned'
                or not words or ''.join(w['word'] for w in words) != row['text']):
            output.append(row)
            continue
        probes = [dict(start=w['start'], end=w['end']) for w in words]
        map_voice_windows(probes, windows)
        groups = []
        for word, probe in zip(words, probes):
            speaker = probe['speaker']
            if not groups or groups[-1][0] != speaker:
                groups.append((speaker, []))
            groups[-1][1].append(word)
        reliable = {s for s, g in groups if s != 'player_unknown'
                    and sum(w['end'] - w['start'] for w in g) >= .35
                    and len(normalize(''.join(w['word'] for w in g))) >= 2}
        if len(reliable) < 2:
            output.append(row)
            continue
        for _, group in groups:
            child = copy.deepcopy(row)
            child.update(start=group[0]['start'], end=group[-1]['end'],
                         text=''.join(w['word'] for w in group))
            child['timing']['words'] = copy.deepcopy(group)
            child['timing']['split_method'] = 'independent_speaker_turn'
            child.pop('speaker_assignment', None)
            output.append(child)
    return output


def player_voice_count(cfg):
    phase3 = cfg["phase3"]
    enabled = phase3.get("player_voice_enabled")
    if enabled is None:
        enabled = cfg.get("phase2", {}).get("vlm", {}).get("video_type", "game") == "game"
    if type(enabled) is not bool:
        raise ValueError("玩家声纹分类开关必须是布尔值")
    if not enabled:
        return 0
    count = phase3.get("player_voice_count", DEFAULT_PLAYER_COUNT)
    if type(count) is not int or not 0 <= count <= MAX_PLAYERS:
        raise ValueError(f"玩家声纹人数必须是 0–{MAX_PLAYERS} 的整数")
    return count


def _unit(vectors):
    import numpy as np
    return vectors / np.maximum(np.linalg.norm(vectors, axis=-1, keepdims=True), 1e-8)


def _centers(whole, windows, anchors, count):
    import numpy as np
    from scipy.cluster.vq import ClusterError, kmeans2

    samples = whole[anchors]
    if len(samples) < max(2, count * 3 if count > 1 else 2):
        return np.empty((0, whole.shape[1]))
    if count == 1:
        return _unit(samples.mean(axis=0, keepdims=True))

    # Repeat deterministic initializations to avoid splitting a strong cluster
    # simply because the first seed missed a quieter player.
    best, best_loss = None, float("inf")
    for seed in range(8):
        try:
            centers, _ = kmeans2(samples, count, minit="++", iter=30, missing="raise", seed=19 + seed)
        except ClusterError:
            continue
        centers = _unit(centers)
        loss = float((1 - (samples @ centers.T).max(axis=1)).sum())
        if loss < best_loss:
            best, best_loss = centers, loss
    if best is None:
        return np.empty((0, whole.shape[1]))

    scores = whole @ best.T
    refs = []
    for group in range(count):
        members = []
        for i in anchors:
            ranked = np.sort(scores[i])
            if (scores[i].argmax() == group and ranked[-1] >= .45 and ranked[-1] - ranked[-2] >= .12
                    and all((v @ best.T).argmax() == group for v in windows[i])):
                members.append(i)
        members.sort(key=lambda i: scores[i, group], reverse=True)
        if len(members) >= 3:
            refs.append((min(members), _unit(whole[members[:32]].mean(axis=0))))
    # Number groups by their first reliable occurrence for repeatable display.
    return np.stack([center for _, center in sorted(refs, key=lambda x: x[0])]) if refs else best[:0]


def _embeddings(parts, model_dir, device):
    import torch
    from transformers import Wav2Vec2FeatureExtractor, WavLMForXVector

    checkpoint = model_dir if Path(model_dir).is_dir() else MODEL_ID
    extractor = Wav2Vec2FeatureExtractor.from_pretrained(checkpoint)
    model = WavLMForXVector.from_pretrained(checkpoint).eval().to(device)
    gpu = torch.device(device).type == "cuda"
    # Start with larger allocations so their CUDA blocks can serve later, shorter windows.
    parts.sort(key=lambda part: len(part[2]), reverse=gpu)
    batch_size = 2
    largest_batch, completed_batches, retries = 0, 0, 0
    next_log = 120
    index = 0

    def encode(batch):
        inputs = extractor([signal for _, _, signal in batch], sampling_rate=16000,
                           padding=True, return_attention_mask=True, return_tensors="pt").to(device)
        return torch.nn.functional.normalize(model(**inputs).embeddings, dim=-1).cpu().numpy()

    with torch.inference_mode():
        if gpu and len(parts) > 1:
            longest = len(parts[0][2])
            free, _ = torch.cuda.mem_get_info(device)
            allocated = torch.cuda.memory_allocated(device)
            cached = torch.cuda.memory_reserved(device) - allocated
            torch.cuda.reset_peak_memory_stats(device)
            encode(parts[:1])
            peak = max(1, torch.cuda.max_memory_allocated(device) - allocated)
            # Reserve half the usable memory for other models and allocation spikes.
            memory_limit = (free + cached) // (2 * peak)
            batch_size = max(1, min(len(parts), MAX_GPU_BATCH, MAX_BATCH_SAMPLES // longest, memory_limit))
            print(f"[p3-speaker] 启动试算：可用显存 {free // 2**20} MiB，最长窗口 {longest / 16000:.2f}s，"
                  f"单窗峰值 {peak / 2**20:.1f} MiB，固定批大小 {batch_size}")
        while index < len(parts):
            batch = parts[index:index + batch_size]
            try:
                vectors = encode(batch)
            except torch.cuda.OutOfMemoryError:
                if len(batch) == 1:
                    raise
                batch_size = len(batch) // 2
                retries += 1
                print(f"[p3-speaker] 显存不足，批大小降至 {batch_size} 后重试")
            else:
                for (row, main, _), vector in zip(batch, vectors):
                    yield row, main, vector
                index += len(batch)
                completed_batches += 1
                largest_batch = max(largest_batch, len(batch))
                if index >= next_log or index == len(parts):
                    print(f"[p3-speaker] 声纹窗口 {index}/{len(parts)}，当前批 {len(batch)} 个")
                    next_log = index + 120
                continue
            torch.cuda.empty_cache()
    print(f"[p3-speaker] 共 {completed_batches} 批，最大实际批大小 {largest_batch}，显存重试 {retries} 次")
    if gpu:
        del model
        torch.cuda.empty_cache()


def measure_dialogue_levels(rows, audio, sample_rate=16000):
    """Store whole-line RMS/peak dBFS on the analysed player track, before GUI gain."""
    import numpy as np

    for row in rows:
        start, end = (max(0, round(row[key] * sample_rate)) for key in ('start', 'end'))
        signal = np.asarray(audio[start:end], dtype=np.float64)
        row['rms_dbfs'] = row['peak_dbfs'] = None
        if not signal.size or not np.isfinite(signal).all():
            continue
        rms = float(np.sqrt(np.mean(signal * signal)))
        peak = float(np.max(np.abs(signal)))
        row['rms_dbfs'] = round(20 * np.log10(max(rms, 1e-6)), 2)
        row['peak_dbfs'] = round(20 * np.log10(max(peak, 1e-6)), 2)


def classify_player_voices(rows, audio, count, model_dir, device):
    """Set speaker=playerN or player_unknown using the 16 kHz player track."""
    import numpy as np
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    sample_rate = 16000
    vad = VadOptions(threshold=.45, min_speech_duration_ms=80, min_silence_duration_ms=180, speech_pad_ms=35)
    parts, quality = [], {}
    for i, row in enumerate(rows):
        row["speaker"] = "player_unknown"
        start, end = (max(0, round(row[key] * sample_rate)) for key in ("start", "end"))
        signal = audio[start:end]
        if len(signal) < 6400:
            continue
        rms = float(np.sqrt(np.mean(signal * signal)))
        if rms < 10 ** (-56 / 20):
            continue
        voiced = sum(s["end"] - s["start"] for s in get_speech_timestamps(signal, vad)) / sample_rate
        if voiced < .4:
            continue
        duration = len(signal) / sample_rate
        quality[i] = (voiced, 2.25 <= duration <= 6 and voiced >= 1.05 and rms >= 10 ** (-54 / 20))
        windows = np.array_split(signal, (len(signal) + 79999) // 80000)
        parts.extend((i, True, window) for window in windows)
        if len(windows) == 1 and len(signal) >= 40000:
            parts.extend((i, False, half) for half in np.array_split(signal, 2))

    if parts:
        main, halves = ([[] for _ in rows] for _ in range(2))
        for i, is_main, vector in _embeddings(parts, model_dir, device):
            (main if is_main else halves)[i].append(vector)
        empty = np.zeros_like(main[next(iter(quality))][0])
        whole = np.stack([_unit(np.mean(v, axis=0)) if v else empty for v in main])
        checks = [half or (full if len(full) > 1 else []) for half, full in zip(halves, main)]
        anchors = [i for i, (_, anchor) in quality.items() if anchor]
        if count == 1 and len(anchors) < 2:
            anchors = [i for i, (voiced, _) in quality.items() if voiced >= 1]
        centers = _centers(whole, checks, anchors, count)
        # An incomplete fit can identify a strong group, but needs stricter evidence.
        for i, (voiced, _) in quality.items():
            if not len(centers):
                break
            scores = whole[i] @ centers.T
            group = scores.argmax()
            margin = .17 if voiced < 1 else .105
            floor = .65 if len(centers) < count else .42
            if scores[group] < floor or (len(scores) > 1 and np.sort(scores)[-2] > scores[group] - margin):
                continue
            sub = np.asarray(checks[i]) @ centers.T if checks[i] else []
            if any(s.max() - s[group] >= .055 or s[group] < floor for s in sub):
                continue
            rows[i]["speaker"] = f"player{group + 1}"

    return dict(sorted(Counter(row["speaker"] for row in rows).items()))
