"""Offline CPU reference echo cancellation, before Demucs and ASR.

The game reference is never modified. Delay is estimated separately in bounded
blocks to tolerate clock drift. Unreliable blocks pass through unchanged.
"""
import argparse
import ctypes
import ctypes.util
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import time
import wave

import numpy as np
from scipy.signal import butter, correlate, correlation_lags, resample_poly, sosfilt

from pipeline.common import write_json

VERSION = 1
PACKAGE_URL = "https://mirror.msys2.org/mingw/mingw64/mingw-w64-x86_64-speexdsp-1.2.1-2-any.pkg.tar.zst"
PACKAGE_SHA256 = "c34c5a5f3b3a947fe3c5d0108346964b5ac026e6143f987bdd9e5726d890a29c"


def preprocessing_signature(cfg):
    from pipeline.audio_cache import ANALYSIS_PCM_VERSION
    p3 = cfg["phase3"]
    enabled = p3.get("aec", {}).get("enabled", False) and not p3["audio"]["mixed"]
    settings = {"version": VERSION, "analysis_pcm_version": ANALYSIS_PCM_VERSION,
                "audio": p3["audio"], "voice": p3["voice"],
                "aec": p3["aec"] if enabled else {"enabled": False}}
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


def load_library(path=None):
    candidate = path or ctypes.util.find_library("speexdsp")
    if not candidate:
        raise FileNotFoundError("缺少 SpeexDSP，请运行 python -m pipeline.echo_cancel --download")
    try:
        lib = ctypes.CDLL(str(candidate))
    except OSError as error:
        raise RuntimeError(f"无法载入 SpeexDSP {candidate}；请运行 python -m pipeline.echo_cancel --download") from error
    ptr = ctypes.POINTER(ctypes.c_int16)
    lib.speex_echo_state_init.argtypes = [ctypes.c_int, ctypes.c_int]
    lib.speex_echo_state_init.restype = ctypes.c_void_p
    lib.speex_echo_state_destroy.argtypes = [ctypes.c_void_p]
    lib.speex_echo_state_destroy.restype = None
    lib.speex_echo_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    lib.speex_echo_ctl.restype = ctypes.c_int
    lib.speex_echo_cancellation.argtypes = [ctypes.c_void_p, ptr, ptr, ptr]
    lib.speex_echo_cancellation.restype = None
    return lib


def estimate_delay(mic, reference, sr, max_delay_ms=1000, probe_seconds=8):
    """Pick the strongest normalized band-limited correlation from three probes.

    Positive delay means microphone echo arrives after the game reference.
    """
    if len(mic) == 0 or len(reference) == 0:
        return 0, 0.0
    n = min(len(mic), len(reference))
    probe = min(n, max(1, int(probe_seconds * sr)))
    best = (0, 0.0)
    sos = butter(3, [200, 3000], fs=8000, btype="bandpass", output="sos")
    divisor = math.gcd(int(sr), 8000)
    for start in np.unique(np.linspace(0, n - probe, 3, dtype=int)):
        m = resample_poly(mic[start:start + probe], 8000 // divisor, int(sr) // divisor)
        x = resample_poly(reference[start:start + probe], 8000 // divisor, int(sr) // divisor)
        m, x = sosfilt(sos, m), sosfilt(sos, x)
        m, x = m - m.mean(), x - x.mean()
        norm = float(np.linalg.norm(m) * np.linalg.norm(x))
        if norm < 1e-12:
            continue
        correlation = correlate(m, x, mode="full", method="fft")
        lags = correlation_lags(len(m), len(x))
        allowed = np.abs(lags) <= int(max_delay_ms * 8)
        selected = np.flatnonzero(allowed)
        index = selected[np.argmax(np.abs(correlation[allowed]))]
        confidence = float(abs(correlation[index]) / norm)
        if confidence > best[1]:
            best = (int(round(lags[index] * sr / 8000)), confidence)
    return best


def cancel_block(mic, aligned_reference, sr, cfg, library=None):
    """Native Speex AEC; same input/output length and no blanket muting."""
    if len(mic) != len(aligned_reference):
        raise ValueError("AEC 麦克风与已对齐参考必须等长")
    lib = library if library is not None else load_library(cfg.get("library"))
    frame = int(sr * 0.02)
    tail = int(sr * cfg.get("filter_ms", 200) / 1000)
    if frame < 1 or tail < frame:
        raise ValueError("AEC filter_ms 必须至少为 20ms")
    strength = float(cfg.get("strength", 0.9))
    if not 0 <= strength <= 1:
        raise ValueError("AEC strength 必须在 0~1 之间")
    if strength == 0 or len(mic) == 0:
        return np.array(mic, dtype=np.float32, copy=True)
    state = lib.speex_echo_state_init(frame, tail)
    if not state:
        raise MemoryError("SpeexDSP 状态分配失败")
    sample_rate = ctypes.c_int(sr)
    ptr = ctypes.POINTER(ctypes.c_int16)
    result = np.empty(len(mic), dtype=np.float32)
    try:
        if lib.speex_echo_ctl(state, 24, ctypes.byref(sample_rate)) != 0:
            raise RuntimeError("SpeexDSP 采样率设置失败")
        rec = np.rint(np.clip(mic, -1, 32767/32768) * 32768).astype(np.int16)
        play = np.rint(np.clip(aligned_reference, -1, 32767/32768) * 32768).astype(np.int16)
        rec_frame, play_frame, out_frame = (np.zeros(frame, dtype=np.int16) for _ in range(3))
        rec_ptr, play_ptr, out_ptr = (a.ctypes.data_as(ptr) for a in (rec_frame, play_frame, out_frame))
        for start in range(0, len(mic), frame):
            count = min(frame, len(mic) - start)
            rec_frame.fill(0)
            play_frame.fill(0)
            rec_frame[:count] = rec[start:start + count]
            play_frame[:count] = play[start:start + count]
            lib.speex_echo_cancellation(state, rec_ptr, play_ptr, out_ptr)
            clean = out_frame[:count].astype(np.float32) / 32768
            result[start:start + count] = (1 - strength) * mic[start:start + count] + strength * clean
    finally:
        lib.speex_echo_state_destroy(state)
    return result


def _read_range(reader, start, count):
    """Zero-pad reference edges instead of shifting or trimming microphone time."""
    result = np.zeros(count, dtype=np.float32)
    a, b = max(0, start), min(reader.getnframes(), start + count)
    if b > a:
        reader.setpos(a)
        block = np.frombuffer(reader.readframes(b - a), dtype="<i2").astype(np.float32)
        result[a-start:b-start] = block / 32768
    return result


def cancel_files(microphone, reference, output_dir, cfg):
    """Stream two extracted mono WAVs; cache by input stats and AEC settings."""
    started = time.perf_counter()
    block_seconds = float(cfg.get("block_seconds", 30))
    numeric = {name: float(cfg.get(name, default)) for name, default in
               (("filter_ms", 200), ("lead_ms", 20), ("warmup_seconds", 2),
                ("probe_seconds", 8), ("strength", 0.9), ("max_delay_ms", 1000))}
    if not all(math.isfinite(value) for value in [block_seconds, *numeric.values()]):
        raise ValueError("AEC 参数必须是有限数字")
    if not 2 <= block_seconds <= 120 or not 0 <= numeric["max_delay_ms"] <= 5000:
        raise ValueError("AEC block_seconds 需在2~120秒，max_delay_ms 需在0~5000毫秒")
    if (not 20 <= numeric["filter_ms"] <= 1000 or not 0 <= numeric["lead_ms"] < numeric["filter_ms"]
            or not 0 <= numeric["warmup_seconds"] <= 10 or numeric["probe_seconds"] <= 0
            or not 0 <= numeric["strength"] <= 1):
        raise ValueError("AEC 滤波长度/预留延迟/预热长度/探测长度/强度设置无效")
    if not 0 <= float(cfg.get("min_correlation", 0.08)) <= 1:
        raise ValueError("AEC min_correlation 必须在 0~1 之间")
    inputs = []
    for path in (microphone, reference):
        stat = Path(path).stat()
        inputs.append({"path": str(Path(path).resolve()), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns})
    key = hashlib.sha256(json.dumps({"version": VERSION, "inputs": inputs, "settings": cfg},
                                    sort_keys=True).encode()).hexdigest()
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"voice_aec_{key[:16]}.wav"
    report_path = target.with_suffix(".json")
    if target.is_file() and report_path.is_file():
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
            with wave.open(str(target), "rb") as cached:
                valid = cached.getnframes() == report["output_samples"]
            if report["signature"] == key and valid:
                print(f"[p3-aec] 复用参考回声消除结果: {target}", flush=True)
                return (str(target) if report["applied_blocks"] else microphone), report
        except (OSError, ValueError, KeyError, wave.Error):
            pass
    lib = load_library(cfg.get("library"))
    part = target.with_suffix(".partial.wav")
    blocks = []
    with wave.open(str(microphone), "rb") as mic, wave.open(str(reference), "rb") as ref:
        sr, samples = mic.getframerate(), mic.getnframes()
        if (mic.getnchannels() != 1 or ref.getnchannels() != 1
                or mic.getsampwidth() != 2 or ref.getsampwidth() != 2 or ref.getframerate() != sr):
            raise ValueError("AEC 需要相同采样率的单声道 PCM16 WAV")
        if abs(ref.getnframes() - samples) > sr:
            raise ValueError("AEC 两轨时长相差超过1秒，请检查所选游戏轨和麦克风轨")
        block_size = int(block_seconds * sr)
        warmup = int(cfg.get("warmup_seconds", 2) * sr)
        lead = int(cfg.get("lead_ms", 20) * sr / 1000)
        with wave.open(str(part), "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(sr)
            for start in range(0, samples, block_size):
                count = min(block_size, samples - start)
                recorded = _read_range(mic, start, count)
                game = _read_range(ref, start, count)
                delay, score = estimate_delay(recorded, game, sr, cfg.get("max_delay_ms", 1000),
                                              cfg.get("probe_seconds", 8))
                manual = cfg.get("delay_ms")
                if manual is not None:
                    delay = int(round(float(manual) * sr / 1000))
                applied = score >= cfg.get("min_correlation", 0.08)
                status = "cancelled" if applied else "bypass_low_correlation"
                if applied:
                    prefix = min(start, warmup)
                    training_mic = _read_range(mic, start - prefix, count + prefix)
                    training_ref = _read_range(ref, start - prefix - (delay - lead), count + prefix)
                    clean = cancel_block(training_mic, training_ref, sr, cfg, lib)[prefix:]
                else:
                    clean = recorded
                writer.writeframes(np.rint(np.clip(clean, -1, 32767/32768) * 32768).astype("<i2").tobytes())
                before = float(np.mean(recorded.astype(np.float64) ** 2))
                after = float(np.mean(clean.astype(np.float64) ** 2))
                blocks.append({"start": round(start/sr, 3), "end": round((start+count)/sr, 3),
                               "status": status, "delay_ms": round(delay*1000/sr, 3),
                               "correlation": round(score, 4),
                               "mixture_reduction_db": round(10*math.log10((before+1e-15)/(after+1e-15)), 3)})
                print(f"[p3-aec] [{len(blocks)}/{math.ceil(samples/block_size)}] "
                      f"{start/sr:.0f}~{(start+count)/sr:.0f}s 延迟 {delay*1000/sr:.1f}ms "
                      f"相关度 {score:.3f} {'消除' if applied else '低相关，保留原声'}", flush=True)
    os.replace(part, target)
    report = {"version": VERSION, "signature": key, "inputs": inputs, "settings": cfg,
              "output": str(target), "output_samples": samples, "sample_rate": sr,
              "applied_blocks": sum(b["status"] == "cancelled" for b in blocks), "blocks": blocks,
              "elapsed_sec": round(time.perf_counter()-started, 3),
              "note": "mixture_reduction_db is not an echo-only ERLE or player-preservation score"}
    write_json(str(report_path), report)
    print(f"[p3-aec] 完成：{report['applied_blocks']}/{len(blocks)} 块处理，"
          f"CPU 耗时 {report['elapsed_sec']:.2f}s；诊断 {report_path}", flush=True)
    return (str(target) if report["applied_blocks"] else microphone), report


def download_library():
    if os.name != "nt" or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise RuntimeError("自动下载支持 Windows x64；其他系统请安装 SpeexDSP 并配置 aec.library")
    import requests
    from pipeline.runtime_settings import PROGRAM_ROOT, directory as resolve_directory
    directory = resolve_directory(os.environ.get("HIGHLIGHT_MODEL_ROOT"), PROGRAM_ROOT / "models") / "speexdsp"
    directory.mkdir(parents=True, exist_ok=True)
    archive = directory / "speexdsp.pkg.tar.zst"
    if not archive.is_file() or hashlib.sha256(archive.read_bytes()).hexdigest() != PACKAGE_SHA256:
        response = requests.get(PACKAGE_URL, timeout=60)
        response.raise_for_status()
        if hashlib.sha256(response.content).hexdigest() != PACKAGE_SHA256:
            raise RuntimeError("SpeexDSP 下载校验失败")
        archive.write_bytes(response.content)
    for member, name in (("mingw64/bin/libspeexdsp-1.dll", "libspeexdsp-1.dll"),
                         ("mingw64/share/licenses/speexdsp/LICENSE", "LICENSE")):
        result = subprocess.run(["tar", "-xOf", str(archive), member], capture_output=True, check=True)
        (directory / name).write_bytes(result.stdout)
    load_library(directory / "libspeexdsp-1.dll")
    write_json(str(directory / "source.json"), {"url": PACKAGE_URL, "sha256": PACKAGE_SHA256,
                                               "upstream": "https://www.speex.org/", "license": "BSD-3-Clause"})
    print(f"SpeexDSP CPU AEC 已安装: {directory}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--download", action="store_true", required=True)
    if parser.parse_args().download:
        download_library()
