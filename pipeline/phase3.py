# -*- coding: utf-8 -*-
"""阶段 3 · 音频分析（最小化：玩家/NPC 语音合并 + 游戏场景音）。

音轨来源由 cfg["phase3"]["audio"]["mixed"] 决定：
  mixed=True  -> 单条混音轨，Demucs 人声分离：vocals=人声(玩家) / no_vocals=游戏音
  mixed=False -> 已分轨，直接用 audio.game_track / audio.voice_track 指定

分析：
  人声轨  -> VAD + ASR -> 玩家语音（内容 + 时间）
  游戏轨  -> ① 场景音分析：FFT 频段区间 + AST 事件分类 -> game_sound.json
            ② NPC 语音：场景音里的语音/dialogue 区间 ASR -> NPC 对话

输出（result/）：
  speech.json      全量语音清单，玩家+NPC 合并，玩家可按声纹分类
                   {stats, speech:[{start,end,speaker,text}]}
  game_sound.json  游戏轨场景音区间 {stats, zones:[{start,end,type}]}

中间数据全部落 <workdir>/tmp/（原始 wav / Demucs / ASR 临时 / 各子步 json）。
所有阈值/模型来自 cfg["phase3"]，不写死。
"""
import os
import re
import math
import wave
import argparse
import subprocess
import sys
import tempfile
import time
import gc
import json
import copy
import traceback
from datetime import datetime, timezone
import shutil
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
import numpy as np

from pipeline.common import write_json
from pipeline.checkpoints import fingerprint, identity, load_checkpoint, phase3_key
from pipeline.progress import progress
from pipeline.config import make_config, AUDIO_ANALYSIS_VERSION
from pipeline.audio_segments import energy_regions, merge_voiced_regions, plan_asr_chunks
from pipeline.asr_batch import transcribe_batch, is_out_of_memory, memory_snapshot
from pipeline.speech_script import simplified_converter, simplify_speech
from pipeline.speech_timing import aligned_sentence, shift_sentence, mark_merged
from pipeline.gpu import release_torch_cache, register_cuda_dlls
from pipeline.audio_cache import (file_identity, audio_info, cache_matches, cache_record,
                                  prepare_audio_outputs, preview_audio_args, preview_audio_dir, source_audio_path,
                                  analysis_audio_args, ANALYSIS_PCM_VERSION)
from pipeline.console import section, summary
from pipeline.resource_locks import resource_lock


# ===========================================================================
# 公共工具
# ===========================================================================
def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def _demucs_call(cmd, log_path, tag, device):
    """Run one Demucs attempt and persist its command and complete diagnostics."""
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    attempt_id = str(time.time_ns())

    def record(event, **fields):
        entry = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event,
                 "attempt_id": attempt_id, "tag": tag, "device": device,
                 "command": cmd, **fields}
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            f.flush()

    started = time.perf_counter()
    record("started", pid=os.getpid())
    try:
        result = sh(cmd)
    except Exception as exc:
        record("launch_error", elapsed_sec=round(time.perf_counter() - started, 3),
               error=repr(exc))
        raise
    record("finished", returncode=result.returncode,
           elapsed_sec=round(time.perf_counter() - started, 3),
           stdout=result.stdout, stderr=result.stderr)
    return result


# Leave room for headers and keep every resampled/stem WAV below RIFF's 4 GiB limit.
_WAV_SAFE_BYTES = 3500 * 1024 * 1024


def read_wav_mono(path):
    import soundfile as sf

    paths = path if isinstance(path, (list, tuple)) else [path]
    if not paths:
        raise ValueError("音频分段列表为空")
    infos = [sf.info(p) for p in paths]
    sr = infos[0].samplerate
    if any(info.subtype != "PCM_16" or info.samplerate != sr for info in infos):
        raise ValueError(f"需要采样率一致的 PCM16 WAV: {path}")
    arr = np.empty(sum(info.frames for info in infos), dtype=np.float32)
    offset = 0
    for part, info in zip(paths, infos):
        with sf.SoundFile(part) as w:
            remaining = info.frames
            while remaining:
                count = min(sr * 30, remaining)
                block = w.read(count, dtype="float32", always_2d=True)
                if len(block) != count:
                    raise ValueError(f"音频数据不完整: {part}")
                arr[offset:offset + count] = block.mean(axis=1) if info.channels > 1 else block[:, 0]
                offset += count
                remaining -= count
    return arr, sr


def write_wav(path, arr, sr):
    w = wave.open(path, "wb")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(sr)
    w.writeframes((np.clip(arr, -1.0, 1.0) * 32767.0).astype("<i2").tobytes())
    w.close()


def resample_to(data, sr, target):
    """把波形重采样到 target Hz（sr 已等于 target 时原样返回）。

    背景：mixed=True 时游戏音轨取自 Demucs 输出，而 Demucs 固定以 44.1k 工作
    （_demucs_separate 里 ffmpeg -ar 44100），其 no_vocals.wav 就是 44100Hz；
    但 AST 特征提取器只接受 cfg phase3.sr(=16000)，直接喂会抛
    "was trained using a sampling rate of 16000 ... not 44100"。
    分轨(mixed=False)路径因 ffmpeg -ar 16000 抽轨天然是 16k，故历史未暴露。
    """
    sr, target = int(sr), int(target)
    if sr == target:
        return data
    try:
        from scipy.signal import resample_poly
        g = math.gcd(sr, target)
        return resample_poly(data, target // g, sr // g).astype(np.float32)
    except Exception as e:  # scipy 不可用 / 非整数比 -> 退化线性插值
        print(f"[p3] resample_poly 不可用（{e}），退化线性插值")
        n = max(1, int(round(len(data) * float(target) / float(sr))))
        src = np.arange(len(data), dtype=np.float64)
        return np.interp(np.linspace(0, len(data) - 1, n), src, data).astype(np.float32)


def _register_nvidia_dlls():
    register_cuda_dlls()


def load_asr(model_name, device="cuda"):
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    _register_nvidia_dlls()
    from faster_whisper import WhisperModel
    last = None
    attempts = ([(device, "float16"), (device, "int8_float16"),
                 (device, "int8"), ("cpu", "int8")] if device != "cpu" else [("cpu", "int8")])
    for dev, ct in attempts:
        try:
            print(f"[p3-asr] 载入 {model_name} ({dev}/{ct}) ...", flush=True)
            m = WhisperModel(model_name, device=dev, compute_type=ct)
            print(f"[p3-asr] {model_name} 载入完成 ({dev}/{ct})", flush=True)
            return m
        except Exception as e:
            print(f"[p3-asr] {dev}/{ct} 失败: {e}", flush=True)
            last = e
    raise last


def transcribe_wav(model, wav_path, language, beam_size):
    """WAV 路径或 16kHz 单声道 numpy 波形 -> 相对时间句子。"""
    language = None if language == "auto" else language
    segs_out, _ = model.transcribe(wav_path, language=language, beam_size=beam_size,
                                   condition_on_previous_text=False, word_timestamps=True)
    out = []
    for s in segs_out:
        tx = s.text.strip().strip("-—–_~ 　")
        if tx:
            if isinstance(wav_path, (str, os.PathLike)):
                import soundfile as sf
                duration = sf.info(wav_path).duration
            else:
                duration = len(wav_path) / 16000
            row = aligned_sentence(s, 0, duration)
            if row:
                out.append(row)
    return out


# ===========================================================================
# 音轨解析（mixed -> 分离；split -> 指定 game/voice 轨）
# ===========================================================================
def _track_index(x):
    """把 game_track/voice_track 归一为 0-based 音频流下标。
    接受 int(0-based) 或 "track2"(1-based) 或 "1"。"""
    if x is None:
        return None
    if isinstance(x, int):
        return x
    s = str(x).strip().lower()
    if s.startswith("track"):
        return int(s[5:]) - 1
    return int(s)


def _copy_audio_frames(source, destination, count):
    """Copy exactly count PCM frames with a bounded buffer."""
    while count:
        block = source.read(min(count, 65536), dtype="int16")
        if not len(block):
            raise ValueError("音频提前结束，无法完成 Demucs 分段")
        destination.write(block)
        count -= len(block)


def _available_system_memory():
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
                (name, ctypes.c_uint64) for name in (
                    "total_phys", "avail_phys", "total_pagefile", "avail_pagefile",
                    "total_virtual", "avail_virtual", "avail_extended_virtual",
                )
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return min(status.avail_phys, status.avail_pagefile)
    elif sys.platform.startswith("linux"):
        try:
            with open("/proc/meminfo", encoding="ascii") as meminfo:
                for line in meminfo:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) * 1024
        except (OSError, ValueError):
            pass
    return None


def _demucs_chunk_limit(rate, channels, available):
    if available is None:
        return 600 * rate
    # HTDemucs holds four float32 stems before producing the two output tracks.
    # Allow for six buffers of that size and leave 40% of available RAM unused.
    bytes_per_frame = channels * 4 * 4 * 6
    budget_frames = (available * 3 // 5) // bytes_per_frame
    return max(60 * rate, min(1800 * rate, budget_frames))


def _demucs_is_silent(path):
    """Exact PCM silence has zero variance and cannot be normalized by Demucs."""
    import soundfile as sf

    with sf.SoundFile(path) as source:
        for block in source.blocks(blocksize=65536, dtype="int16", always_2d=True):
            if np.any(block):
                return False
    return True


def _demucs_chunks(inp, outputs, model_name, device, log_path, tag):
    import soundfile as sf

    # Keep successful inference chunks outside the assembly scratch directory.
    # The marker is committed last, so interrupted writes cannot become cache hits.
    chunk_cache = inp + ".demucs_chunks"
    os.makedirs(chunk_cache, exist_ok=True)
    cache_key = {"source": file_identity(inp), "model": model_name,
                 "two_stems": "vocals", "version": 1}
    with tempfile.TemporaryDirectory(prefix="demucs-", dir=os.path.dirname(inp)) as scratch:
        staged = [os.path.join(scratch, os.path.basename(path)) for path in outputs]
        with sf.SoundFile(inp) as source, ExitStack() as stack:
            rate, channels, total = source.samplerate, source.channels, source.frames
            overlap = 2 * rate
            from pipeline.audio_lifecycle import require_space, matches_outputs, remove_files
            output_bytes = total * channels * 2 * len(outputs)
            cached_frames = 0
            prior_end = 0
            for ledger in sorted(Path(chunk_cache).glob('chunk_*/cache.json')):
                try:
                    candidate=json.loads(ledger.read_text(encoding='utf8'))['key']
                    begin,core=candidate['start'],candidate['core']
                    extra=min(overlap,total-begin-core)
                    expected={**cache_key,'start':begin,'core':core,'extra':extra,'rate':rate,'channels':channels}
                    needed=[str(ledger.parent/Path(p).name) for p in outputs]
                    if (type(begin) is int and type(core) is int and begin>=prior_end and core>0
                            and begin+core<=total and matches_outputs(ledger,expected,needed,
                            duration=(core+extra)/rate,sr=rate,channels=channels)):
                        cached_frames+=core;prior_end=begin+core
                except (OSError,ValueError,KeyError,TypeError):pass
            scratch_frames = min(_demucs_chunk_limit(rate,channels,_available_system_memory()),total)+overlap
            scratch_bytes = 0 if cached_frames==total else scratch_frames*channels*2*3
            required = output_bytes + (total-cached_frames)*channels*2*len(outputs) + scratch_bytes
            require_space(os.path.dirname(inp), required, "Demucs 分块及拼接峰值")
            writers = [stack.enter_context(sf.SoundFile(
                path, "w", samplerate=rate, channels=channels, format="WAV", subtype="PCM_16"
            )) for path in staged]
            tails = [None] * len(writers)
            start, index = 0, 1
            retry_limit = 1800 * rate
            while start < total:
                cached_dir = os.path.join(chunk_cache, f"chunk_{start:016d}")
                manifest = os.path.join(cached_dir, "cache.json")
                stems = [os.path.join(cached_dir, os.path.basename(path)) for path in outputs]
                cached = None
                try:
                    with open(manifest, encoding="utf-8") as f:
                        candidate = json.load(f)["key"]
                    saved_core = candidate["core"]
                    saved_extra = min(overlap, total - start - saved_core)
                    expected = {**cache_key, "start": start, "core": saved_core,
                                "extra": saved_extra, "rate": rate, "channels": channels}
                    if (type(saved_core) is int and 0 < saved_core <= total - start
                            and candidate == expected
                            and matches_outputs(manifest, expected, stems,
                                              duration=(saved_core + saved_extra) / rate,
                                              sr=rate, channels=channels)):
                        cached = expected
                        # Commit the required role set before deleting an unused cached stem.
                        cache_record(manifest,expected,stems)
                        if len(outputs)==1 and os.path.basename(outputs[0])=='vocals.wav':
                            remove_files([os.path.join(cached_dir,'no_vocals.wav')],chunk_cache,stems)
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                available = _available_system_memory()
                limit = min(_demucs_chunk_limit(rate, channels, available), retry_limit)
                # Preserve previously completed boundaries even if free RAM changes.
                core = cached["core"] if cached else min(limit, total - start)
                extra = min(overlap, total - start - core)
                memory = "未知" if available is None else f"{available / 1024**3:.1f} GiB"
                action = "复用已保存的第" if cached else "分离第"
                print(f"[p3-demucs] {action} {index} 段（{device}，可用内存 {memory}，"
                      f"{start / rate:.1f}–{(start + core) / rate:.1f}s）", flush=True)
                if not cached:
                    key = {**cache_key, "start": start, "core": core, "extra": extra,
                           "rate": rate, "channels": channels}
                    cache_record(manifest, key, [])
                with tempfile.TemporaryDirectory(prefix="chunk-", dir=scratch) as chunk_dir:
                    chunk_input = inp
                    if not cached and core != total:
                        chunk_input = os.path.join(chunk_dir, "segment.wav")
                        source.seek(start)
                        with sf.SoundFile(chunk_input, "w", samplerate=rate, channels=channels,
                                          format="WAV", subtype="PCM_16") as clip:
                            _copy_audio_frames(source, clip, core + extra)
                    command = [sys.executable, "-m", "demucs", "--two-stems=vocals",
                               "-n", model_name, "--device", device, "-o", chunk_dir, chunk_input]
                    silent = not cached and _demucs_is_silent(chunk_input)
                    result = None if cached or silent else _demucs_call(
                        command, log_path, f"{tag} {index} ({core / rate:.1f}s)", device)
                    if result is not None and result.returncode != 0:
                        error = result.stderr.lower()
                        if (core > 60 * rate and "defaultcpuallocator" in error
                                and ("not enough memory" in error or "can't allocate memory" in error)):
                            retry_limit = max(60 * rate, core // 2)
                            print(f"[p3-demucs] 系统内存分配失败，第 {index} 段缩至 "
                                  f"{retry_limit / rate:.0f}s 后重试（{device}）", flush=True)
                            continue
                        raise RuntimeError(f"Demucs ({device}) 第 {index} 段失败。"
                                           f"详情见 {log_path}\n{result.stderr[-2000:]}")
                    stem_dir = os.path.join(chunk_dir, model_name,
                                            os.path.splitext(os.path.basename(chunk_input))[0])
                    if silent:
                        # Both stems of an all-zero input are all zero. Preserve exact
                        # frames and the overlap, then use the normal cache commit path.
                        os.makedirs(stem_dir, exist_ok=True)
                        for path in outputs:
                            shutil.copyfile(chunk_input, os.path.join(stem_dir, os.path.basename(path)))
                        print(f"[p3-demucs] 第 {index} 段为纯静音，跳过模型推理", flush=True)
                    if not cached:
                        generated = [os.path.join(stem_dir, os.path.basename(path)) for path in outputs]
                        # Validate both tracks before publishing either as reusable.
                        for stem in generated:
                            with sf.SoundFile(stem) as part:
                                if (part.frames, part.samplerate, part.channels, part.subtype) != (
                                        core + extra, rate, channels, "PCM_16"):
                                    raise ValueError(f"Demucs 第 {index} 段音频格式或长度不匹配: {stem}")
                            audio_info(stem)
                        for stem, target in zip(generated, stems):
                            os.replace(stem, target)
                        cache_record(manifest, key, stems)
                        print(f"[p3-demucs] 第 {index} 段已保存，可在重跑时复用", flush=True)
                    for i, (path, writer) in enumerate(zip(staged, writers)):
                        stem = stems[i]
                        with sf.SoundFile(stem) as part:
                            if (part.frames, part.samplerate, part.channels) != (core + extra, rate, channels):
                                raise ValueError(f"Demucs 第 {index} 段音频格式或长度不匹配: {stem}")
                            tail = tails[i]
                            blended = 0 if tail is None else len(tail)
                            # The saved tail covers the same timeline as this chunk's head.
                            if blended:
                                head = part.read(blended, dtype="int16", always_2d=True)
                                if len(head) != blended:
                                    raise ValueError(f"Demucs 第 {index} 段的重叠音频不完整")
                                weight = np.linspace(0, 1, blended, dtype=np.float32)[:, None]
                                writer.write(np.rint(tail * (1 - weight) + head * weight).astype(np.int16))
                            _copy_audio_frames(part, writer, core - blended)
                            tails[i] = part.read(extra, dtype="int16", always_2d=True)
                            if len(tails[i]) != extra:
                                raise ValueError(f"Demucs 第 {index} 段的重叠音频不完整")
                start += core
                print(f"[p3-demucs] 已完成 {index} 段（{start / total:.1%}）", flush=True)
                progress(3, '人声分离（分段已存档）', start, total)
                index += 1
            if any(writer.tell() != total for writer in writers):
                raise ValueError("Demucs 拼接后的采样数与输入音轨不一致")
        for stage, path in zip(staged, outputs):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            os.replace(stage, path)


def _demucs_split_source(src, sep, p3, tag, keep_background=True):
    """Split on exact source frames before resampling; cache each part independently."""
    import soundfile as sf

    identity = file_identity(src)
    folder = os.path.join(sep, tag + "_parts")
    os.makedirs(folder, exist_ok=True)
    vocals, backgrounds = [], []
    with sf.SoundFile(src) as source:
        rate, channels, total = source.samplerate, source.channels, source.frames
        # Whole seconds also map exactly to the 44.1 kHz output timeline.
        seconds = _WAV_SAFE_BYTES // max(44100 * 2 * 2, rate * channels * 2)
        frames_per_part = max(1, seconds) * rate
        for index, start in enumerate(range(0, total, frames_per_part), 1):
            count = min(frames_per_part, total - start)
            part = os.path.join(folder, f"source_{index:04d}.wav")
            manifest = part + ".cache.json"
            key = {"source": identity, "start_frame": start, "frames": count, "version": 1}
            if not cache_matches(manifest, key, [part], duration=count / rate,
                                 sr=rate, channels=channels):
                cache_record(manifest, key, [])
                source.seek(start)
                with sf.SoundFile(part, "w", samplerate=rate, channels=channels,
                                  format="WAV", subtype="PCM_16") as writer:
                    _copy_audio_frames(source, writer, count)
                cache_record(manifest, key, [part])
            print(f"[p3-demucs] WAV 容量分段 {index}：{start / rate:.1f}–"
                  f"{(start + count) / rate:.1f}s", flush=True)
            voice, background = _demucs_separate(part, folder, p3, f"part{index:04d}", keep_background=keep_background)
            vocals.append(voice)
            if keep_background:
                backgrounds.append(background)
    # Check the combined timeline before downstream VAD/ASR reads the parts.
    for outputs in ((vocals, backgrounds) if keep_background else (vocals,)):
        frames = sum(round(audio_info(p)["duration"] * 44100) for p in outputs)
        if abs(frames - round(total * 44100 / rate)) > len(outputs):
            raise RuntimeError("Demucs WAV 分段总长度与输入音轨不一致")
    return vocals, backgrounds if keep_background else None


def _cleanup_demucs_chunks(inp):
    """Remove inference checkpoints only after final outputs have been committed."""
    folder = os.path.abspath(inp + ".demucs_chunks")
    # Never recursively delete a redirected cache outside the input directory.
    parent = os.path.realpath(os.path.dirname(os.path.abspath(inp)))
    expected = os.path.join(parent, os.path.basename(folder))
    if os.path.normcase(os.path.realpath(folder)) != os.path.normcase(expected) or os.path.islink(folder):
        print(f"[p3-demucs] 跳过清理：小段缓存路径已重定向 {folder}", flush=True)
        return
    try:
        shutil.rmtree(folder)
        print("[p3-demucs] 拼接结果已保存，已清理计算小段缓存", flush=True)
    except FileNotFoundError:
        pass
    except OSError as exc:
        print(f"[p3-demucs] 拼接结果已保存，小段缓存清理未完成：{exc}", flush=True)


def _demucs_separate(src, sep, p3, tag, keep_background=True):
    """对 src(16k单声道wav) 跑 Demucs two-stems=vocals，返回 (vocals, no_vocals或None)。
    已分离过则复用。长音轨返回按时间排序的普通 WAV 路径列表。"""
    os.makedirs(sep, exist_ok=True)
    if audio_info(src)["duration"] * 44100 * 2 * 2 > _WAV_SAFE_BYTES:
        return _demucs_split_source(src, sep, p3, tag, keep_background=keep_background)
    inp = os.path.join(sep, f"{tag}_44k_stereo.wav")
    base = os.path.splitext(os.path.basename(inp))[0]
    model_name = p3["demucs"]["model"]
    log_path = os.path.join(os.path.dirname(sep), "logs", "demucs.jsonl")
    if p3["demucs"]["two_stems"] != "vocals":
        raise ValueError("音频分析需要 demucs.two_stems=vocals")
    vocals = os.path.join(sep, model_name, base, "vocals.wav")
    no_vocals = os.path.join(sep, model_name, base, "no_vocals.wav")
    source = file_identity(src)
    duration = audio_info(src)["duration"]
    key = {"source": source, "model": model_name, "two_stems": "vocals", "version": 1}
    manifest = inp + ".demucs.cache.json"
    required = [vocals, no_vocals] if keep_background else [vocals]
    from pipeline.audio_lifecycle import remove_files
    def cleanup_success():
        _cleanup_demucs_chunks(inp)
        remove_files([inp], sep, required)
        if not keep_background:
            remove_files([no_vocals], sep, required)
    # Adopt the old pair marker without rerunning inference when only vocals
    # are needed. Publish the reduced marker before removing its unused stem.
    hit = cache_matches(manifest, key, required, duration=duration,
                        sr=44100, channels=2, legacy=True,source_mtime_ns=source['mtime_ns'])
    if not hit and not keep_background:
        from pipeline.audio_lifecycle import matches_outputs
        hit=matches_outputs(manifest,key,required,duration=duration,sr=44100,channels=2)
        if hit:cache_record(manifest,key,required)
    if hit:
        print(f"[p3] 复用 Demucs 分离结果: {vocals}")
        cleanup_success()
        return vocals, no_vocals if keep_background else None
    cache_record(manifest, key, [])
    resample_key = {"source": source, "sr": 44100, "channels": 2, "version": 1}
    resample_manifest = inp + ".cache.json"
    if not cache_matches(resample_manifest, resample_key, [inp], duration=duration,
                         sr=44100, channels=2, legacy=True,
                         source_mtime_ns=source["mtime_ns"]):
        cache_record(resample_manifest, resample_key, [])
        from pipeline.audio_lifecycle import require_space
        require_space(sep, round(duration * 44100) * 4, "Demucs 重采样")
        rr = sh(["ffmpeg", "-y", "-i", src, "-ar", "44100", "-ac", "2", inp])
        if rr.returncode != 0:
            raise RuntimeError("重采样 44k 失败")
        info = audio_info(inp)
        if (abs(info["duration"] - duration) > 1.0
                or info["sr"] != 44100 or info["channels"] != 2):
            raise RuntimeError(f"Demucs 重采样音频格式或长度不匹配: {inp}")
        cache_record(resample_manifest, resample_key, [inp])
    else:
        print(f"[p3] 复用 Demucs 重采样音频: {inp}")
    _demucs_chunks(inp, required, model_name, p3["demucs"]["device"], log_path, tag)
    for output in required:
        info = audio_info(output)
        if (abs(info["duration"] - duration) > 1.0
                or info["sr"] != 44100 or info["channels"] != 2):
            raise RuntimeError(f"Demucs 输出音频不完整: {output}")
    cache_record(manifest, key, required)
    cleanup_success()
    return vocals, no_vocals if keep_background else None


def _audio_progress_logger(label):
    """Report long-running extraction progress without flooding the workbench log."""
    last_bucket = -1
    def report(percent):
        nonlocal last_bucket
        if percent is None:
            progress(3, label, state='waiting')
            print(f'[p3-audio] {label}：无法读取时长，正在处理（进度未知）', flush=True)
            return
        bucket = int(max(0, min(100, percent)) // 5)
        if bucket > last_bucket:
            last_bucket = bucket
            print(f'[p3-audio] {label}：{percent:.0f}%', flush=True)
            progress(3, label, round(percent), 100)
    return report


def _prepare_source_tracks(cfg, p3, *, preview_only=False):
    audio = p3["audio"]
    sr = p3["sr"]
    video = cfg["video"]
    raw = cfg["tmp"]["raw"]

    r = sh(["ffprobe", "-v", "error", "-select_streams", "a",
            "-show_entries", "stream=index,codec_name:format=duration", "-of", "json", video])
    if r.returncode != 0:
        raise RuntimeError(f"检测音轨失败: {r.stderr[-1000:]}")
    probe = json.loads(r.stdout)
    streams = probe.get("streams", [])
    n_tracks = len(streams)
    if cfg.get('phase2', {}).get('vlm', {}).get('video_type', 'game') == 'vlog' and n_tracks != 1:
        raise ValueError(f'Vlog 第三阶段要求恰好一条音轨，检测到 {n_tracks} 条，已终止阶段三')
    duration = float(probe["format"]["duration"])
    def validate_track(idx):
        if idx is None or not 0 <= idx < n_tracks:
            raise ValueError(f"音轨号 {idx} 无效：视频包含 {n_tracks} 条音轨（0-based）")
    print(f"[p3] 检测到 {n_tracks} 条音频轨；mixed={audio['mixed']} "
          f"voice.separate={p3['voice'].get('separate', True)}")

    if audio["mixed"]:
        idx = _track_index(audio.get("source_track"))
        idx = 0 if idx is None else idx
        validate_track(idx)
        if n_tracks > 1:
            # 防呆：多轨录像若游戏/人声已分轨，mixed 只会分析 source_track，
            # 其余轨（例如独立麦克风轨）完全不会进入转写，且 NPC 人声会被
            # Demucs 从游戏轨抹掉 -> 玩家对话丢失 + NPC 0 句。
            print(f"[p3][警告] 检测到 {n_tracks} 条音轨，但当前为 mixed=True："
                  f"仅分析 source_track={idx}，其余音轨不会被转写；"
                  f"且该轨人声会被 Demucs 从游戏音中剥离（NPC 可能为 0）。"
                  f"若游戏/人声已分轨，请改用 mixed=False 并指定 game_track/voice_track。")
        selected = [("track", idx, "混合音轨")]
    else:
        gi, vi = _track_index(audio.get("game_track")), _track_index(audio.get("voice_track"))
        if gi is None or vi is None:
            raise ValueError("mixed=False 时必须指定 audio.game_track 与 audio.voice_track")
        validate_track(gi)
        validate_track(vi)
        if gi == vi:
            raise ValueError("已分轨模式的游戏轨与人声轨不能相同；单条混音请使用 mixed=True")
        selected = [("game", gi, "游戏音"), ("voice", vi, "麦克风")]
        # Track3 in this recording layout contains the original game and microphone mix.
        if n_tracks >= 3 and 2 not in (gi, vi):
            selected.append((None, 2, "游戏音 + 麦克风"))

    source = file_identity(video)
    preview_dir = preview_audio_dir(video, cfg["tmp_dir"])
    tracks, source_files, wav_jobs, labels = {}, [], [], {}
    for role, idx, label in selected:
        stream = streams[idx]["index"]
        preview = source_audio_path(video, cfg["tmp_dir"], stream, streams[idx]["codec_name"])
        labels[str(stream)] = label
        source_files.append((preview, stream))
        if preview_only or role is None:
            continue
        prefix = f"track{idx}" if role == "track" else f"{role}_{idx}"
        wav = os.path.join(raw, f"{prefix}_16k_mono.wav")
        tracks[role] = (idx, wav)
        key = {"source": source, "track": idx, "sr": sr,
               "channels": 1, "codec": "pcm_s16le", "version": ANALYSIS_PCM_VERSION}
        manifest = wav + ".cache.json"
        if cache_matches(manifest, key, [wav], duration=duration, sr=sr, channels=1,
                         legacy=False, source_mtime_ns=source["mtime_ns"]):
            print(f"[p3] 复用已提取音轨 0:a:{idx}: {wav}")
        else:
            wav_jobs.append((preview, wav, manifest, key))

    # Hold the same per-output locks as the native preview and draft export. Recheck after
    # acquiring them because another process may have completed extraction.
    with ExitStack() as locks:
        for path, _ in sorted(source_files, key=lambda item: os.path.normcase(os.path.realpath(item[0]))):
            key = 'audio-cache:' + os.path.normcase(os.path.realpath(path))
            locks.enter_context(resource_lock(key))
        missing = [(path, preview_audio_args(stream)) for path, stream in source_files
                   if not path.is_file() or path.stat().st_size == 0]
        if missing:
            print(f"[p3] 一次扫描源视频，复制 {len(missing)} 条缺失的原始音轨。", flush=True)
            prepare_audio_outputs(video, missing, progress=_audio_progress_logger('复制原始音轨'))
        for source_audio, wav, manifest, key in wav_jobs:
            print(f"[p3] 从原始音轨生成分析用 WAV：{source_audio}", flush=True)
            prepare_audio_outputs(source_audio, [(wav, analysis_audio_args(sr))],
                                  progress=_audio_progress_logger(f'转换 {os.path.basename(wav)}'))
            cache_record(manifest, key, [wav])
    print(f"[p3] 原生预览 / 草稿共用原始音轨就绪: {preview_dir}", flush=True)
    write_json(str(preview_dir / "labels.json"), labels)
    return tracks


def resolve_tracks(cfg, p3, tracks=None):
    """返回分析用的 (voice_wav, game_wav)，必要时分离人声。"""
    cfg.pop("_aec_report", None)
    from pipeline.audio_lifecycle import load_tracks, track_values, record_tracks
    retained=load_tracks(cfg,p3)
    if retained is not None:
        print('[p3] 复用已验证的最终分析音轨，无需重建上游抽轨/AEC/Demucs输入',flush=True)
        return track_values(retained)
    sep = cfg["tmp"]["sep"]
    if tracks is None:
        tracks = _prepare_source_tracks(cfg, p3)
    if p3["audio"]["mixed"]:
        idx, src = tracks["track"]
        voice_wav, game_wav = _demucs_separate(src, sep, p3, f"track{idx}")
        upstream=[src]
        for value in (voice_wav,game_wav):
            for path in (value if isinstance(value,list) else [value]):
                base=os.path.basename(os.path.dirname(path))
                if re.fullmatch(r'part\d+_44k_stereo',base):
                    upstream.append(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(path))), 'source_'+base[4:8]+'.wav'))
        record_tracks(cfg,p3,voice_wav,game_wav,upstream)
        print(f"[p3] mixed→Demucs: 人声={voice_wav} 游戏={game_wav}")
        return voice_wav, game_wav

    gi, game_wav = tracks["game"]
    vi, voice_src = tracks["voice"]
    upstream=[voice_src,game_wav]
    voice_tag = f"voice{vi}"
    if p3.get("aec", {}).get("enabled", False):
        from pipeline.echo_cancel import cancel_files
        voice_src, aec_report = cancel_files(voice_src, game_wav, cfg["tmp"]["aec"], p3["aec"])
        cfg["_aec_report"] = aec_report
        upstream.append(voice_src)
        if aec_report["applied_blocks"]:
            # Different AEC settings/input stats must not reuse old Demucs vocals.
            voice_tag += f"_aec_{aec_report['signature'][:12]}"
    if p3["voice"].get("separate", True):
        vocals, _ = _demucs_separate(voice_src, sep, p3, voice_tag, keep_background=False)
        voice_wav = vocals
        print(f"[p3] split→人声轨先过 Demucs 提干声: {voice_wav}；游戏=0:a:{gi}(原始)")
    else:
        voice_wav = voice_src
        print(f"[p3] split→不过 Demucs: 人声={voice_wav} 游戏=0:a:{gi}(原始)")
    for path in (voice_wav if isinstance(voice_wav,list) else [voice_wav]):
        base=os.path.basename(os.path.dirname(path))
        if re.fullmatch(r'part\d+_44k_stereo',base):
            upstream.append(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(path))), 'source_'+base[4:8]+'.wav'))
    record_tracks(cfg,p3,voice_wav,game_wav,upstream)
    return voice_wav, game_wav


# ===========================================================================
# VAD -> 说话区间
# ===========================================================================
def voiced_segments(data, sr, vad_cfg):
    t0 = time.perf_counter()
    raw = energy_regions(data, sr, vad_cfg)
    out = merge_voiced_regions(raw, vad_cfg["merge_gap"], vad_cfg["min_dur"])
    print(f"[p3-vad] 能量区间 {len(raw)} → 说话候选 {len(out)}；"
          f"候选时长 {sum(e - s for s, e in out):.1f}s；CPU 耗时 {time.perf_counter()-t0:.2f}s",
          flush=True)
    return out


def dedup_sentences(sents, window=2.5, sim_thresh=0.8):
    """合并转写产生的"邻近重复句"（Whisper 循环幻听 / 区间边界重复转写）。

    按 start 顺序扫描，仅当与上一句的间隔（上一句 end -> 本句 start）
    <= window 时判定重复：
      - 规范化文本完全相同        -> 丢弃后者（循环重复，如"哎呀"x5）
      - 一句包含另一句            -> 保留较长者，时间取并集（碎片句被完整句吸收）
      - 字符重合度 >= sim_thresh  -> 保留较长者，时间取并集
    间隔更大的重复视为真实重复（玩家真的说了两次），保留。
    注意间隔按 end 算：Whisper 循环句的单句时长很长，按 start 算会漏掉。
    """
    def norm(t):
        return re.sub(r"[，。！？、,.!?\s~…\"'`]", "", t or "")

    out = []
    last_end = None
    for s in sorted(sents, key=lambda x: x["start"]):
        t = norm(s["text"])
        if (out and last_end is not None and (s["start"] - last_end) <= window
                and s.get("speaker") == out[-1].get("speaker")):
            p = out[-1]
            pt = norm(p["text"])
            if t and pt:
                if t == pt:
                    mark_merged(p, s)
                    last_end = max(last_end, s["end"])
                    continue
                if t in pt or pt in t:
                    mark_merged(p, s)
                    if len(t) > len(pt):
                        p["text"] = s["text"]
                    p["end"] = max(p["end"], s["end"])
                    last_end = max(last_end, s["end"])
                    continue
                common = sum((Counter(t) & Counter(pt)).values())
                if common / max(len(t), len(pt)) >= sim_thresh:
                    mark_merged(p, s)
                    if len(t) > len(pt):
                        p["text"] = s["text"]
                    p["end"] = max(p["end"], s["end"])
                    last_end = max(last_end, s["end"])
                    continue
        out.append(dict(s))
        last_end = s["end"]
    return out


def transcribe_segments(model, data, sr, segs, pad, language, beam_size,
                        asr_tmp, tag, max_chunk=30.0, dedup_window=2.5,
                        dedup_sim=0.8, pack_gap=5.0, batch_size=4, checkpoint_key=None):
    """打包邻近 [s,e] 区间（含 pad），内存转写并保留原音频绝对时间。

    长段先按 max_chunk（默认 30s，Whisper 原生窗口）切块再转写：
    VAD 在 Demucs 残留 BGM/噪声上会切出上百秒的"连续有声"段，
    整段送 Whisper 会逐窗幻听循环、慢到看似卡死；切块后有时限、可观测。
    原生批量最多同时处理 batch_size 块；显存不足时减半重试，1=逐块。
    """
    if hasattr(model, "transcribe_aligned"):
        batch_size = model.batch_size
    started = time.perf_counter()
    data = np.asarray(data, dtype=np.float32)
    if data.ndim != 1 or sr <= 0:
        raise ValueError("ASR 需要单声道波形和正采样率")
    if not isinstance(batch_size, int) or not 1 <= batch_size <= 32:
        raise ValueError("ASR batch_size 必须为 1~32 的整数；1=逐块模式")
    # numpy 输入按 Whisper 的 16kHz 约定；每路只重采样一次，免除逐块 WAV 编解码。
    if sr != 16000:
        data = resample_to(data, sr, 16000)
        sr = 16000
    dur = len(data) / sr
    all_sents = []
    # Native batching silently truncates clips longer than 30s; cap the planner.
    chunk_limit = min(max_chunk, 30.0) if batch_size > 1 else max_chunk
    chunks = plan_asr_chunks(segs, dur, pad, chunk_limit, pack_gap)
    lengths = [e - s for s, e in chunks]
    print(f"[p3-asr:{tag}] 计划 {len(segs)} 个区间 → {len(chunks)} 块，批大小 {batch_size}；"
          f"提交音频 {sum(lengths):.1f}s / 原音频 {dur:.1f}s；"
          f"短于3秒 {sum(x < 3 for x in lengths)} 块", flush=True)
    calls, fallbacks = [], []
    offset, effective_batch, attempts = 0, batch_size, 0
    checkpoint_path = os.path.join(asr_tmp, f'{tag}_checkpoint.json')
    error_path = os.path.join(asr_tmp, f'{tag}_errors.jsonl')
    key_parts = [checkpoint_key, AUDIO_ANALYSIS_VERSION, chunks, language, beam_size, batch_size]
    if hasattr(model, 'cache_version'):
        key_parts.append(model.cache_version)
    key = fingerprint(key_parts)
    saved = load_checkpoint(checkpoint_path, {}) if checkpoint_key else {}
    if saved.get('key') == key and 0 <= saved.get('offset', -1) <= len(chunks):
        offset, all_sents = saved['offset'], saved['sentences']
        calls = saved.get('calls', [])
        effective_batch = saved.get('effective_batch_size', batch_size)
        fallbacks = saved.get('fallbacks', [])
        print(f'[p3-asr:{tag}] 复用已存档 {offset}/{len(chunks)} 块', flush=True)
    progress(3, f'语音转写 {tag}', offset, len(chunks))
    while offset < len(chunks):
        group = chunks[offset:offset + effective_batch]
        call_started = time.perf_counter()
        attempts += 1
        try:
            if hasattr(model, "transcribe_aligned"):
                rows = model.transcribe_aligned(data, group, language)
            elif len(group) > 1:
                # Do not append partial generator results before the entire batch succeeds.
                rows = list(transcribe_batch(model, data, group, language, beam_size))
            else:
                s0, s1 = group[0]
                seg = data[int(s0 * sr):int(s1 * sr)]
                rows = []
                for snt in transcribe_wav(model, seg, language, beam_size):
                    row = shift_sentence(snt, s0, s0, s1)
                    if row['end'] > row['start']:
                        rows.append(row)
        except Exception as error:
            retry = is_out_of_memory(error) and len(group) > 1
            record = dict(time=datetime.now(timezone.utc).isoformat(), key=key,
                          chunk_offset=offset, source_intervals=group,
                          batch_size=len(group), retry=retry, error_type=type(error).__name__,
                          error=str(error), traceback=traceback.format_exc(), memory=memory_snapshot())
            print(f'[p3-asr:{tag}] 转写/词级对齐失败：块 {offset + 1}，区间 {group}；'
                  f'{type(error).__name__}: {error}；错误日志 {error_path}；'
                  f'已保存进度保留在 {checkpoint_path}', flush=True)
            try:
                os.makedirs(asr_tmp, exist_ok=True)
                with open(error_path, 'a', encoding='utf-8') as log:
                    log.write(json.dumps(record, ensure_ascii=False) + '\n')
                    log.flush()
            except OSError as log_error:
                print(f'[p3-asr:{tag}] 错误日志写入失败：{log_error}', flush=True)
            if not retry:
                raise
            smaller = max(1, len(group) // 2)
            fallbacks.append({"chunk_offset": offset, "from": len(group), "to": smaller,
                              "elapsed_sec": round(time.perf_counter() - call_started, 3)})
            print(f"[p3-asr:{tag}] 内存分配不足，批大小 {len(group)} → {smaller}；重试当前区间", flush=True)
            effective_batch = smaller
            if checkpoint_key:
                write_json(checkpoint_path, dict(key=key,offset=offset,sentences=all_sents,calls=calls,
                                                effective_batch_size=effective_batch,fallbacks=fallbacks))
            # Failed native generators retain features/encoder buffers through
            # their traceback. Release retired frames before allocating again.
            traceback.clear_frames(error.__traceback__)
            error.__traceback__ = None
            gc.collect()
            release_torch_cache("ASR 批量重试")
            continue
        all_sents.extend(rows)
        elapsed = time.perf_counter() - call_started
        calls.append({"start_chunk": offset + 1, "end_chunk": offset + len(group),
                      "batch_size": len(group), "mode": "batch" if len(group) > 1 else "serial",
                      "source_intervals": [[round(s, 3), round(e, 3)] for s, e in group],
                      "submitted_seconds": round(sum(e-s for s, e in group), 3),
                      "elapsed_sec": round(elapsed, 3)})
        offset += len(group)
        if checkpoint_key:
            write_json(checkpoint_path, dict(key=key, offset=offset, sentences=all_sents, calls=calls,
                                            effective_batch_size=effective_batch, fallbacks=fallbacks))
        progress(3, f'语音转写 {tag}（批次已存档）', offset, len(chunks))
        print(f"[p3-asr:{tag}] {offset}/{len(chunks)} 批次 {len(calls)}，"
              f"本批 {len(group)} 块，含词级对齐耗时 {elapsed:.2f}s；"
              f"待核验 {sum(r.get('timing', {}).get('status') == 'review' for r in rows)} 句；"
              f"保存点 {checkpoint_path if checkpoint_key else '未启用'}", flush=True)
    # Paraformer is non-autoregressive: adjacent repeated words can be genuine.
    # Whisper's substring/similarity suppression must not erase new short turns.
    if not hasattr(model, 'transcribe_aligned'):
        all_sents = dedup_sentences(all_sents, window=dedup_window, sim_thresh=dedup_sim)
    all_sents.sort(key=lambda x: x["start"])
    simplify_speech(all_sents, language)
    review = [dict(index=i, start=r['start'], end=r['end'], text=r['text'], timing=r['timing'])
              for i, r in enumerate(all_sents) if r.get('timing', {}).get('status') == 'review']
    write_json(os.path.join(asr_tmp, f'{tag}_timing_review.json'),
               dict(key=key, n_sentences=len(all_sents), n_review=len(review), sentences=review))
    metrics = {"version": AUDIO_ANALYSIS_VERSION, "tag": tag, "source_seconds": round(dur, 3),
               "n_chunks": len(chunks), "n_calls": len(calls), "n_attempts": attempts,
               "requested_batch_size": batch_size, "effective_batch_size": effective_batch,
               "fallbacks": fallbacks, "submitted_seconds": round(sum(lengths), 3),
               "word_timestamps": True, "timing_method": getattr(model, "timing_method", "whisper_words"), "n_timing_review": len(review),
               "elapsed_sec": round(time.perf_counter() - started, 3), "calls": calls}
    write_json(os.path.join(asr_tmp, f"{tag}_metrics.json"), metrics)
    print(f"[p3-asr:{tag}] 完成：{len(all_sents)} 句，总耗时 {metrics['elapsed_sec']:.2f}s", flush=True)
    return all_sents


# ===========================================================================


# ===========================================================================
# 游戏轨 · 场景音分析（FFT 区间 + AST 事件分类）
# ===========================================================================
def fft_zones(data, sr, gs):
    nwin = int((len(data) - int(gs["win"] * sr)) // int(gs["hop"] * sr)) + 1
    raw_z = []
    for i in range(max(0, nwin)):
        s = int(i * gs["hop"] * sr); e = s + int(gs["win"] * sr)
        seg = data[s:e]
        nfft = 2048
        if len(seg) < nfft:
            seg = np.pad(seg, (0, nfft - len(seg)))
        else:
            seg = seg[:nfft]
        seg = seg * np.hanning(nfft)
        P = np.abs(np.fft.rfft(seg)) ** 2
        f = np.fft.rfftfreq(nfft, 1.0 / sr)
        lo = P[f < gs["f_low"]].sum()
        mi = P[(f >= gs["f_low"]) & (f < gs["f_mid"])].sum()
        hi = P[f >= gs["f_mid"]].sum()
        tot = lo + mi + hi + 1e-9
        raw_z.append({"t0": i * gs["hop"], "lo": lo / tot, "mi": mi / tot,
                      "hi": hi / tot, "rms": float(np.sqrt(np.mean(seg ** 2)))})

    def smooth(arr):
        k = min(gs["smooth"], len(arr))
        return arr if k <= 1 else np.convolve(arr, np.ones(k) / k, mode="same").tolist()
    smi = smooth([r["mi"] for r in raw_z])
    shi = smooth([r["hi"] for r in raw_z])

    zones = []
    for i, r in enumerate(raw_z):
        if r["rms"] < gs["sil_energy"]:
            z = "silence"
        elif shi[i] >= gs["hi_thresh"]:
            z = "combat"
        elif smi[i] >= gs["mi_thresh"]:
            z = "dialogue"
        else:
            z = "travel"
        zones.append((round(r["t0"], 2), round(r["t0"] + gs["win"], 2), z, round(r["rms"], 4)))

    def _merge(zs):
        """合并同类相邻区；并保证输出区间两两不重叠。

        滑窗是 3s 窗 / 1s 步进——相邻窗必有 2s 时间重叠。只合并同类窗时，
        不同类型窗产生的区在时间上互相穿插重叠（如 [34,51] 与 [49,52]），
        AST 再重标成同类后同一段音频会被多个 zone 覆盖 -> 重复转写。
        故这里按"后窗覆盖前窗"裁掉前区尾部，边界落在窗起点（1s 粒度）。
        """
        merged = []
        for s, e, z, rms in zs:
            if merged and merged[-1][2] == z and s <= merged[-1][1] + 0.01:
                merged[-1] = (merged[-1][0], e, z, max(merged[-1][3], rms))
            else:
                if merged and s < merged[-1][1] - 1e-6:
                    merged[-1] = (merged[-1][0], round(s, 2), merged[-1][2],
                                  merged[-1][3])
                merged.append((s, e, z, rms))
        return [m for m in merged if m[1] - m[0] > 1e-6]
    merged = _merge(zones)
    cleaned = []
    for i, (s, e, z, rms) in enumerate(merged):
        if e - s < gs["min_dur"] and len(merged) > 1:
            left = merged[i - 1] if i > 0 else None
            right = merged[i + 1] if i + 1 < len(merged) else None
            target = left if (right is None or (left and (left[1] - left[0]) >= (right[1] - right[0]))) else right
            z = target[2] if target else z
        cleaned.append((s, e, z, rms))
    return _merge(cleaned)


def split_sound_zones(zones, max_seconds=3.):
    """Bound independently classified intervals; preserve gaps, labels and exact ends.

    FFT merging is only a coarse proposal, never a license to assign one AST
    detection to minutes of audio. Do not merge the resulting classifications.
    """
    if not math.isfinite(max_seconds) or max_seconds <= 0:
        raise ValueError('Sound analysis window must be positive and finite')
    result = []
    for start, end, label, rms in zones:
        count = math.ceil((end-start)/max_seconds)
        for i in range(count):
            a = start+i*max_seconds
            b = min(end, start+(i+1)*max_seconds)
            if b > a:
                result.append((a,b,label,rms))
    return result


def load_ast(model_dir, device="cuda"):
    import torch
    from transformers import ASTForAudioClassification, ASTFeatureExtractor
    m = ASTForAudioClassification.from_pretrained(model_dir)
    fe = ASTFeatureExtractor.from_pretrained(model_dir)
    m.eval()
    if device != "cpu" and torch.cuda.is_available():
        m = m.to(device)
    return m, fe, torch


def ast_classify(data, sr, zones, ast_cfg):
    """Long zones are tasks; each task retains independently classified chunks.

    No temporal max pooling or parent combat label. Single-chunk tasks also
    expose their chunk fields at top level for existing short-window callers.
    """
    window = min(float(ast_cfg.get('analysis_window_sec', 3.)), float(ast_cfg['chunk_sec']))
    task_windows = [split_sound_zones([row], window) for row in zones]
    directory = ast_cfg.get('_checkpoint_directory')
    key = fingerprint(['task-chunks-v3', ast_cfg.get('_checkpoint_source'), zones,
                       {k: v for k, v in ast_cfg.items() if not k.startswith('_') and k != 'batch_size'}])
    saved = load_checkpoint(os.path.join(directory, key + '.json'), {}) if directory else {}
    batch_dir = Path(directory, key) if directory else None
    chunks = {(int(i), j): chunk for i, task in saved.items()
              for j, chunk in enumerate(task['chunks'])}
    if batch_dir:
        for path in batch_dir.glob('*.json'):
            for i, j, chunk in load_checkpoint(path, []):
                chunks[i, j] = chunk
    pending = [(i, j, a, b, z) for i, windows in enumerate(task_windows)
               for j, (a, b, z, _) in enumerate(windows) if (i, j) not in chunks]

    def collect_tasks():
        res = {}
        for i, (start, end, _, _) in enumerate(zones):
            rows = [chunks[i, j] for j in range(len(task_windows[i]))]
            task = dict(start=start, end=end, chunks=rows, complete=True)
            if len(rows) == 1:
                task.update(rows[0])
            res[i] = task
        return res

    if not pending:
        progress(3, '场景音分类（复用）', len(zones), len(zones))
        return collect_tasks()
    progress(3, '加载场景音模型', state='waiting')
    try:
        if any(z != 'silence' for _, _, _, _, z in pending):
            m, fe, torch = load_ast(ast_cfg["model_dir"], ast_cfg.get("device", "cuda"))
        else:
            m = None
    except Exception as e:
        ast_cfg['_failed'] = True
        print(f"[p3-ast] AST 载入失败，声音任务保留未评状态: {e}")
        return {}
    id2label = {int(k): v for k, v in m.config.id2label.items()} if m is not None else {}
    speech_idx = [i for i, l in id2label.items() if l in ast_cfg["speech_labels"]]
    combat_idx = [i for i, l in id2label.items() if l in ast_cfg["combat_labels"]]
    music_idx = [i for i, l in id2label.items() if any(k in l.lower() for k in ast_cfg["music_keys"])]
    th = ast_cfg["thresholds"]

    def probabilities(waveforms):
        raw = waveforms[0] if len(waveforms) == 1 else waveforms
        inp = fe(raw, sampling_rate=sr, return_tensors="pt")
        inp = {k: v.to(m.device) for k, v in inp.items()}
        with torch.no_grad():
            return torch.sigmoid(m(**inp).logits.float()).cpu().numpy()

    def decide(p, old):
        sp = float(p[speech_idx].max()) if speech_idx else 0.0
        cp = float(p[combat_idx].max()) if combat_idx else 0.0
        mp = float(p[music_idx].max()) if music_idx else 0.0
        if ast_cfg.get('video_type') == 'vlog':
            if sp >= th['speech']:
                return 'speech'
            if mp >= th['music']:
                return 'music'
            return 'ambience'
        if cp >= th["combat"]:
            return "combat"
        if sp >= th["speech"]:
            return "speech"
        if mp >= th["music"]:
            return "music"
        return "ambience"

    keep_raw = ast_cfg.get("keep_raw", True)
    top_k = max(1, int(ast_cfg.get("top_k", 3)))
    batch_size = max(1, int(ast_cfg.get('batch_size', 1)))
    total_windows = sum(map(len, task_windows))
    offset = 0
    while offset < len(pending):
        group = pending[offset:offset + batch_size]
        waveforms = {}
        for i, j, a, b, z in group:
            start = max(0, int(a * sr))
            end = min(len(data), int(b * sr))
            if z != 'silence' and (end - start) / sr > 0.05:
                waveforms[i, j] = data[start:end]
        scores = {}
        retry = False
        if waveforms:
            try:
                scores = dict(zip(waveforms, probabilities(list(waveforms.values())), strict=True))
            except Exception as error:
                if len(waveforms) == 1 or not is_out_of_memory(error):
                    raise
                batch_size = max(1, len(group) // 2)
                retry = True
        if retry:
            release_torch_cache('AST 批量重试')
            print(f'[p3-ast] 显存不足，批大小降至 {batch_size}，重试当前窗口', flush=True)
            continue
        saved_batch = []
        for i, j, a, b, z in group:
            p = scores.get((i, j))
            if z == 'silence':
                info = dict(type='silence', has_speech=False, labels=['silence'],
                            status='energy_silence', category_confidences={}, category_thresholds={})
            elif p is None:
                info = dict(type='unknown', has_speech=False, labels=[], status='unassessed')
            else:
                confidence = dict(speech=float(p[speech_idx].max()) if speech_idx else 0.,
                                  combat=float(p[combat_idx].max()) if combat_idx else 0.,
                                  music=float(p[music_idx].max()) if music_idx else 0.)
                labels = [k for k in ('combat','speech','music') if confidence[k] >= th[k]] or ['ambience']
                info = dict(type=decide(p, z), has_speech=confidence['speech'] >= th['speech'],
                            speech_conf=round(confidence['speech'], 3), labels=labels, status='classified',
                            category_confidences=confidence,
                            category_thresholds={k: th[k] for k in ('combat','speech','music')})
                if keep_raw:
                    order = np.argsort(-p)[:top_k]
                    info.update(raw=id2label[int(order[0])], conf=round(float(p[order[0]]), 3),
                                top=[[id2label[int(k)], round(float(p[k]), 3)] for k in order])
            saved_batch.append((i, j, dict(start=a, end=b, **info)))
        if batch_dir:
            batch_key = fingerprint([(i, j) for i, j, _ in saved_batch])
            write_json(batch_dir / f'{batch_key}.json', saved_batch, separators=(',', ':'))
        chunks.update({(i, j): chunk for i, j, chunk in saved_batch})
        offset += len(group)
        progress(3, '场景音分类', len(chunks), total_windows)
    return collect_tasks()


def assemble_sound_tasks(fft_zones, ast_map):
    """Keep flat zones for consumers, with long-task ownership and distribution summaries."""
    tasks, zones = [], []
    for i, (s,e,fft_type,rms) in enumerate(fft_zones):
        task_id = f'sound-task-{i:05d}'
        result = ast_map.get(i, {})
        chunks = result.get('chunks')
        if chunks is None:
            chunks = [dict(start=s,end=e,**result)] if result else [dict(start=s,end=e,type='unknown',status='unassessed')]
        indices, seconds, combinations = [], {}, {}
        for chunk in chunks:
            row = dict(chunk, task_id=task_id, fft_type=fft_type)
            for old,new in (('raw','ast_raw'),('conf','ast_conf'),('top','ast_top')):
                if old in row:
                    row[new] = row.pop(old)
            indices.append(len(zones))
            zones.append(row)
            dt = row['end']-row['start']
            labels = row.get('labels', [row['type']])
            for label in labels:
                seconds[label] = seconds.get(label,0.)+dt
            combo = '+'.join(labels) or 'unknown'
            combinations[combo] = combinations.get(combo,0.)+dt
        tasks.append(dict(id=task_id,start=s,end=e,fft_type=fft_type,zone_indices=indices,
                          summary=dict(duration=e-s,category_seconds=seconds,
                                       category_shares={k:v/(e-s) for k,v in seconds.items()},
                                       combination_seconds=combinations)))
    return tasks, zones


# ===========================================================================
# 主流程
# ===========================================================================
def _phase3_config(cfg):
    p3 = copy.deepcopy(cfg['phase3'])
    if cfg.get('phase2', {}).get('vlm', {}).get('video_type', 'game') == 'vlog':
        p3['audio']['mixed'] = True
        p3['audio']['source_track'] = 0
    return p3


def prepare_phase3_inputs(cfg):
    """Read the source video and prepare audio before starting model work."""
    from pipeline.preflight import get_reuse, prepare_phase
    started = time.perf_counter()
    if cfg['phase3']['asr']['language'] == 'zh':
        simplified_converter()
    action, status = prepare_phase(cfg, 3)
    if get_reuse(cfg, 3) == "reuse" and status["voice_only"]:
        action = "voice_only"
    from pipeline.audio_lifecycle import load_tracks, finish_cleanup
    if action == 'skip':
        finish_cleanup(cfg,_phase3_config(cfg))
        return action,None,time.perf_counter()-started
    tracks = None if load_tracks(cfg,_phase3_config(cfg)) else _prepare_source_tracks(cfg, _phase3_config(cfg))
    return action, tracks, time.perf_counter() - started


def _read_player_track(voice_wav):
    audio, rate = read_wav_mono(voice_wav)
    if rate != 16000:
        audio = resample_to(audio, rate, 16000)
        print(f"[p3-voice] 人声 {rate}Hz → 16000Hz（仅重采样一次）")
    return audio


def _classify_players(p3, rows, audio, count, device, timings):
    from pipeline.player_voice import classify_player_voices, measure_dialogue_levels

    measure_dialogue_levels(rows, audio)
    if not count:
        for row in rows:
            row["speaker"] = "player"
        return None
    section('p3-speaker', f'玩家声纹分类（目标 {count} 人）')
    started = time.perf_counter()
    model = p3["player_voice_model"]
    details = {}
    if p3['asr'].get('backend', 'whisper') == 'paraformer':
        from pipeline.player_voice import classify_independent_voices
        groups, details = classify_independent_voices(
            rows, audio, count, model, p3['asr'].get('device', device))
        measure_dialogue_levels(rows, audio)
    else:
        groups = classify_player_voices(rows, audio, count, model, p3["asr"].get("device", device))
    timings["player_voice_sec"] = time.perf_counter() - started
    print(f"[p3-speaker] {groups} · {timings['player_voice_sec']:.2f}s")
    return {"count": count, "groups": groups, "model": model, **details}


def _refresh_player_voices(cfg, p3, tracks, count, device):
    from pipeline.dialogue_storage import is_voice_group, read_dialogue_storage, write_dialogue_storage
    state = read_dialogue_storage(cfg["result_dir"])
    speech = state["document"]
    simplify_speech(speech["speech"], p3['asr'].get('language', 'zh'))
    previously_grouped = bool(speech.get("player_voice", {}).get("count"))
    rows = [row for row in speech["speech"] if row.get("speaker") in ("player", "player_unknown")
            or is_voice_group(row.get("speaker"))]
    voice_wav, _ = resolve_tracks(cfg, p3, tracks)
    audio = _read_player_track(voice_wav)
    previous = speech.get('player_voice', {})
    if ((p3['asr'].get('backend', 'whisper') != 'paraformer' or not count or previous.get('method') == 'independent_vad')
            and previous.get('count', 0) == count
            and (not count or previous.get('model') == p3['player_voice_model'])):
        from pipeline.player_voice import measure_dialogue_levels
        measure_dialogue_levels(rows, audio)
        write_dialogue_storage(cfg['result_dir'], speech, state['revision'])
        from pipeline.audio_lifecycle import finish_cleanup
        finish_cleanup(cfg,p3)
        print('[p3-speaker] 已复用转写及声纹分组，仅补算对白 RMS/峰值音量（dBFS）。')
        return
    timings = {}
    result = _classify_players(p3, rows, audio, count, device, timings)
    speech.pop("voice_bindings", None)
    speech.pop("player_voice", None)
    speech.setdefault("timings", {}).pop("player_voice_sec", None)
    for row in rows:
        if result and not previously_grouped and row.get("player_id") is not None:
            row["manual_player_id"] = row["player_id"]
        manual_id = row.get("player_override_id", row.get("manual_player_id"))
        if manual_id is None:
            row.pop("player_id", None)
        else:
            row["player_id"] = manual_id
        if not result:
            row.pop("manual_player_id", None)
            row.pop("player_override_id", None)
    if result:
        speech["player_voice"] = result
        speech["timings"]["player_voice_sec"] = round(timings["player_voice_sec"], 3)
    write_dialogue_storage(cfg["result_dir"], speech, state["revision"])
    from pipeline.audio_lifecycle import finish_cleanup
    finish_cleanup(cfg,p3)
    print("[p3-speaker] 已复用对话转写和场景音，更新玩家声纹分类及对白 RMS/峰值音量（dBFS）。")


def run_phase3(cfg, device="cuda", prepared=None):
    from pipeline.player_voice import player_voice_count

    started = time.perf_counter()
    p3 = _phase3_config(cfg)
    voice_count = player_voice_count(cfg)
    section('p3', '1/4 音轨准备、回声消除与人声分离（检查缓存）')
    progress(3, '音轨准备与人声分离', state='waiting')
    action, tracks, prep_elapsed = prepare_phase3_inputs(cfg) if prepared is None else prepared
    if prepared is not None:
        started -= prep_elapsed
    if action == "voice_only":
        return _refresh_player_voices(cfg, p3, tracks, voice_count, device)
    if action == "skip":
        if p3['asr']['language'] == 'zh':
            from pipeline.dialogue_storage import read_dialogue_storage, write_dialogue_storage
            state = read_dialogue_storage(cfg['result_dir'])
            speech = state['document']
            if simplify_speech(speech['speech'], p3['asr']['language']):
                write_dialogue_storage(cfg['result_dir'], speech, state['revision'])
                print('[p3-asr] 已将复用的对白转为简体中文。')
        progress(3, '阶段三（复用）', 1, 1, state='complete')
        summary('p3', '阶段三完成（复用已有结果）', [
            ('本次音频分析', '未执行，使用已有结果'),
            ('对话结果', cfg['paths']['speech']), ('场景音结果', cfg['paths']['game_sound'])])
        return None
    timings = {}
    voice_wav, game_wav = resolve_tracks(cfg, p3, tracks)
    timings["tracks_and_separation_sec"] = time.perf_counter() - started

    # 2) 人声轨 -> 玩家语音（内容 + 时间；识别到的全部保留，不做过滤）
    section('p3-voice', '2/4 玩家语音转写')
    progress(3, '玩家语音检测与模型加载', state='waiting')
    step_started = time.perf_counter()
    vdata, vsr = _read_player_track(voice_wav), 16000
    vsegs = voiced_segments(vdata, vsr, p3["vad"])
    timings["voice_read_resample_vad_sec"] = time.perf_counter() - step_started
    print(f"[p3-voice] 说话区间 {len(vsegs)} 个")
    asr = p3["asr"]
    step_started = time.perf_counter()
    if asr.get("backend", "whisper") == "paraformer":
        from pipeline.paraformer_asr import ParaformerASR
        model = ParaformerASR(asr)
    else:
        model = load_asr(asr["model"], asr.get("device", device))
    timings["asr_model_load_sec"] = time.perf_counter() - step_started
    step_started = time.perf_counter()
    player = transcribe_segments(model, vdata, vsr, vsegs, asr["pad"], asr["language"],
                                 asr["beam_size"], cfg["tmp"]["asr_tmp"], "voice",
                                 max_chunk=asr.get("max_chunk", 30.0),
                                 dedup_window=asr.get("dedup_window", 2.5),
                                 dedup_sim=asr.get("dedup_sim", 0.8),
                                 pack_gap=asr.get("pack_gap", 5.0),
                                 batch_size=asr.get("batch_size", 4),
                                 checkpoint_key=fingerprint([identity(voice_wav), asr]))
    timings["player_asr_sec"] = time.perf_counter() - step_started
    voice_result = _classify_players(p3, player, vdata, voice_count, device, timings)
    del vdata
    print(f"[p3-voice] 玩家语音 {len(player)} 句（全部保留）")

    # 3a) 游戏轨 -> 场景音（FFT + AST）
    section('p3-game', '3/4 游戏场景音分析')
    progress(3, '游戏场景音预处理', state='waiting')
    step_started = time.perf_counter()
    gdata, gsr = read_wav_mono(game_wav)
    # Demucs 输出固定 44.1k；FFT/AST 统一按 phase3.sr(16k) 工作，先归一再分析。
    # 否则 AST 会抛 "sampling rate 16000 ... not 44100"（mixed=True 才触发）。
    target_sr = int(p3["sr"])
    if gsr != target_sr:
        gdata = resample_to(gdata, gsr, target_sr)
        print(f"[p3-game] 游戏轨 {gsr}Hz -> {target_sr}Hz（AST/FFT 统一采样率）")
        gsr = target_sr
    fft_z = fft_zones(gdata, gsr, p3["game_sound"])
    video_type = cfg.get('phase2', {}).get('vlm', {}).get('video_type', 'game')
    if video_type == 'vlog':
        fft_z = [(s, e, 'silence' if z == 'silence' else 'ambience', rms)
                 for s, e, z, rms in fft_z]
    ast_cfg = {"device": asr.get("device", device), **p3["ast"], "video_type": video_type}
    ast_cfg.update(_checkpoint_directory=os.path.join(cfg['tmp']['asr_tmp'], 'ast'),
                   _checkpoint_source=identity(game_wav))
    ast_map = ast_classify(gdata, gsr, fft_z, ast_cfg)
    analysis_tasks, zones = assemble_sound_tasks(fft_z, ast_map)
    zsec = {}
    for z in zones:
        zsec[z["type"]] = zsec.get(z["type"], 0.0) + (z["end"] - z["start"])
    game_sound = {"video": cfg["video"],
                  "segmentation": {"method": "task_chunks_v1",
                                   "max_seconds": min(p3['ast'].get('analysis_window_sec', 3.), p3['ast']['chunk_sec']),
                                   "fft_label_retention": False},
                  "analysis_tasks": analysis_tasks,
                  "stats": {"n_zones": len(zones),
                            "n_tasks": len(analysis_tasks),
                            "zone_seconds": {k: round(v, 1) for k, v in
                                             sorted(zsec.items(), key=lambda x: -x[1])}},
                  "zones": zones}
    if ast_cfg.get('_failed'):
        game_sound['incomplete'] = True
    write_json(cfg["paths"]["game_sound"], game_sound)
    if ast_cfg.get('_failed'):
        raise RuntimeError('场景音模型未成功加载；已保存转写和场景音中间结果，下次使用 reuse 继续。')
    print(f"[p3-game] 场景音 {len(zones)} 区，分布 {game_sound['stats']['zone_seconds']}")
    timings["game_fft_ast_sec"] = time.perf_counter() - step_started

    # 3b) 游戏轨 -> NPC 语音（语音/dialogue 区间 ASR）
    section('p3-npc', '4/4 NPC语音转写与结果合并')
    speech_types = {"dialogue", "speech"}
    npc_segs = [(z["start"], z["end"]) for z in zones
                if z.get("has_speech", z["type"] in speech_types)]
    step_started = time.perf_counter()
    npc = transcribe_segments(model, gdata, gsr, npc_segs, asr["pad"], asr["language"],
                              asr["beam_size"], cfg["tmp"]["asr_tmp"], "game",
                              max_chunk=asr.get("max_chunk", 30.0),
                              dedup_window=asr.get("dedup_window", 2.5),
                              dedup_sim=asr.get("dedup_sim", 0.8),
                              pack_gap=asr.get("pack_gap", 5.0),
                              batch_size=asr.get("batch_size", 4),
                              checkpoint_key=fingerprint([identity(game_wav), asr]))
    timings["npc_asr_sec"] = time.perf_counter() - step_started
    for s in npc:
        s["speaker"] = "npc"
    print(f"[p3-npc] NPC 语音 {len(npc)} 句（{len(npc_segs)} 个语音区间，全部保留）")

    # 4) 合并玩家 + NPC -> speech.json
    speech = sorted(player + npc, key=lambda x: x["start"])
    p_sec = sum(s["end"] - s["start"] for s in player)
    n_sec = sum(s["end"] - s["start"] for s in npc)
    timings["total_sec"] = time.perf_counter() - started
    speech_out = {"video": cfg["video"], "analysis_version": AUDIO_ANALYSIS_VERSION,
                  "analysis_signature": phase3_key(cfg),
                  "asr_batch_size": asr.get("batch_size", 4),
                  "timings": {key: round(value, 3) for key, value in timings.items()},
                  "stats": {"n_speech": len(speech),
                            "n_timing_review": sum(s.get('timing', {}).get('status') == 'review' for s in speech),
                            "n_player": len(player), "n_npc": len(npc),
                            "player_sec": round(p_sec, 1), "npc_sec": round(n_sec, 1)},
                  "speech": speech}
    if voice_result:
        speech_out["player_voice"] = voice_result
    from pipeline.echo_cancel import preprocessing_signature
    aec_report = cfg.get("_aec_report", {})
    speech_out["reference_aec"] = {
        "enabled": bool(p3.get("aec", {}).get("enabled") and not p3["audio"]["mixed"]),
        "signature": preprocessing_signature(cfg),
        "applied_blocks": aec_report.get("applied_blocks", 0),
        "diagnostics": os.path.splitext(aec_report["output"])[0] + ".json" if aec_report else None,
    }
    write_json(cfg["paths"]["speech"], speech_out)
    from pipeline.audio_lifecycle import finish_cleanup
    finish_cleanup(cfg,p3)
    progress(3, '阶段三', 1, 1, state='complete')
    summary('p3', '阶段三完成汇总', [
        ('玩家 / NPC对话', f'{len(player)} 句 / {len(npc)} 句'),
        ('玩家对白音量', '逐句 RMS / 峰值（dBFS），已写入 speech.json'),
        ('合并对话', f'{len(speech)} 句'), ('游戏场景音', f'{len(zones)} 个区间'),
        ('时间待核验', f"{speech_out['stats']['n_timing_review']} 句；详见 tmp/asr_tmp/*_timing_review.json"),
        ('音轨准备与预处理', f"{timings['tracks_and_separation_sec']:.2f}s"),
        ('人声读取、重采样与VAD', f"{timings.get('voice_read_resample_vad_sec', 0):.2f}s"),
        ('语音模型加载', f"{timings.get('asr_model_load_sec', 0):.2f}s"),
        ('玩家语音转写', f"{timings.get('player_asr_sec', 0):.2f}s"),
        *([('玩家声纹分类', f"{timings['player_voice_sec']:.2f}s")] if voice_result else []),
        ('游戏场景音分类', f"{timings.get('game_fft_ast_sec', 0):.2f}s"),
        ('NPC语音转写', f"{timings.get('npc_asr_sec', 0):.2f}s"),
        ('阶段三总耗时', f"{timings['total_sec']:.2f}s"),
        ('对话结果', cfg['paths']['speech']), ('场景音结果', cfg['paths']['game_sound'])])
    return speech_out, game_sound


def main_with_config(cfg, prepared=None):
    device = cfg.get("device", "cuda")
    run_phase3(cfg, device=device, prepared=prepared)
    print("\n[p3] 阶段 3 完成。")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--config", default=None)
    ap.add_argument("--device", default="cuda")
    args = ap.parse_args()
    cfg = make_config(args.video, override=args.config)
    cfg["phase3"]["asr"]["device"] = args.device
    run_phase3(cfg, device=args.device)
    print("\n[p3] 阶段 3 完成。")


if __name__ == "__main__":
    main()
