"""Native faster-whisper batching with original-recording clip timestamps."""
from pipeline.speech_timing import aligned_sentence


def is_out_of_memory(error):
    """Native backends can report allocation failure as MemoryError or RuntimeError."""
    import errno
    if isinstance(error, MemoryError):
        return True
    if isinstance(error, OSError):
        return error.errno == errno.ENOMEM
    if not isinstance(error, RuntimeError):
        return False
    message = str(error).lower()
    return any(token in message for token in (
        "out of memory", "cuda_error_out_of_memory", "cublas_status_alloc_failed",
        "std::bad_alloc", "bad allocation", "not enough memory", "cannot allocate memory",
        "cuda error: memory allocation"))


def memory_snapshot():
    """Best-effort failure-time diagnostics, including native CUDA allocations."""
    import os
    import sys
    result = {}
    if os.name == 'nt':
        try:
            import ctypes
            from ctypes import wintypes
            class Status(ctypes.Structure):
                _fields_ = [('length',wintypes.DWORD),('load',wintypes.DWORD)] + [
                    (name,ctypes.c_uint64) for name in ('total_phys','avail_phys','total_pagefile',
                    'avail_pagefile','total_virtual','avail_virtual','avail_extended_virtual')]
            state=Status();state.length=ctypes.sizeof(state)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
                result.update(ram_available_bytes=state.avail_phys,ram_total_bytes=state.total_phys,
                              commit_available_bytes=state.avail_pagefile,commit_total_bytes=state.total_pagefile)
        except Exception:
            pass
    try:
        torch=sys.modules.get('torch')
        if torch is not None and torch.cuda.is_available():
            free,total=torch.cuda.mem_get_info()
            result.update(gpu_available_bytes=free,gpu_total_bytes=total)
    except Exception:
        pass
    return result


def transcribe_batch(model, data, clips, language, beam_size):
    """Decode independent clips together; results already use source timestamps.

    Explicit clips bypass the library's additional VAD/concatenation. All clips
    must fit Whisper's 30-second window, otherwise the library truncates them.
    The generator is exhausted here so callers can retry a failed batch atomically.
    """
    from faster_whisper import BatchedInferencePipeline

    if not clips:
        return []
    if any(end <= start or end - start > 30.00001 for start, end in clips):
        raise ValueError("Whisper 批量区间必须大于 0 且不超过 30 秒")
    pipeline = BatchedInferencePipeline(model=model)
    segments, _ = pipeline.transcribe(
        data, clip_timestamps=[{"start": s, "end": e} for s, e in clips],
        batch_size=len(clips), language=None if language == "auto" else language,
        beam_size=beam_size, vad_filter=False, without_timestamps=False,
        condition_on_previous_text=False, word_timestamps=True,
    )
    result = []
    for segment in segments:
        # Batched inference does not apply regular WhisperModel's silence gate.
        # Apply its default combined test instead of retaining silent hallucinations.
        if segment.no_speech_prob > 0.6 and segment.avg_logprob < -1.0:
            continue
        text = segment.text.strip().strip("-—–_~ 　")
        if not text:
            continue
        # seek identifies this clip's offset; start/end already include that offset.
        # Clamp to the matching source clip, never bridge an unsubmitted long gap.
        offset = segment.seek / model.frames_per_second
        clip_start, clip_end = min(clips, key=lambda clip: abs(clip[0] - offset))
        row = aligned_sentence(segment, clip_start, clip_end)
        if row:
            result.append(row)
    return result
