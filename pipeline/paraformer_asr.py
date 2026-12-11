"""CPU INT8 ONNX transcription followed by batched FunASR alignment."""
import math
import os
from pathlib import Path


class ParaformerASR:
    timing_method = 'fa_zh'
    cache_version = 'fa-zh-sentence-v3'

    def __init__(self, config):
        from pipeline.gpu import register_cuda_dlls
        register_cuda_dlls()
        # Load the matching ORT before another installed runtime is discovered.
        import ctypes
        from importlib.metadata import distribution
        core = distribution('sherpa-onnx-core')
        self._dll_handles = []
        if os.name == 'nt':
            candidates = [Path(core.locate_file(f)) for f in core.files or []
                          if f.name == 'onnxruntime.dll']
            candidates.extend(Path(core.locate_file(f)) for f in
                              ('Scripts/onnxruntime.dll', 'sherpa_onnx/lib/onnxruntime.dll'))
            for path in candidates:
                if path.is_file():
                    self._dll_handles.append(ctypes.WinDLL(str(path.resolve())))
                    break
        import sherpa_onnx
        from funasr import AutoModel
        self.batch_size = int(config.get('fa_batch_size', 4))
        device = config.get('fa_device', 'cpu')
        if device not in ('cpu', 'cuda') or not 1 <= self.batch_size <= 32:
            raise ValueError('fa-zh device 必须为 cpu/cuda，批大小必须为 1~32')
        model = Path(config['paraformer_model'])
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_paraformer(
            paraformer=str(model / 'model.int8.onnx'), tokens=str(model / 'tokens.txt'),
            provider='cpu', num_threads=int(config.get('paraformer_threads', 4)))
        self.aligner = AutoModel(model=config['fa_model'], device=device,
            ncpu=int(config.get('fa_threads', 4)), disable_update=True,
            disable_pbar=True, frontend_conf={'dither': 0.0})
        print(f'[p3-asr] Paraformer CPU INT8 ONNX + fa-zh {device}，对齐批大小 {self.batch_size}', flush=True)

    def transcribe_aligned(self, data, clips, language='zh'):
        if language not in ('zh', 'auto', 'en', None):
            raise ValueError('当前 Paraformer 模型仅支持中文/英文，fa-zh 主要用于中文对齐')
        pending = []
        for start, end in clips:
            audio = data[int(start * 16000):int(end * 16000)]
            stream = self.recognizer.create_stream()
            stream.accept_waveform(16000, audio)
            self.recognizer.decode_stream(stream)
            text = stream.result.text.strip()
            if text:
                pending.append((start, end, audio, text))
        rows = []
        from funasr.utils.postprocess_utils import sentence_postprocess
        tokenizer = self.aligner.kwargs['tokenizer']
        for offset in range(0, len(pending), self.batch_size):
            group = pending[offset:offset + self.batch_size]
            # Parallel lists are the documented multi-input batch layout.
            outputs = self.aligner.generate(
                input=([r[2] for r in group], [r[3] for r in group]),
                data_type=('sound', 'text'), fs=16000, batch_size=len(group), disable_pbar=True)
            if len(outputs) != len(group):
                raise ValueError('fa-zh 返回数量与输入音频块数量不一致')
            for (start, end, _, text), result in zip(group, outputs):
                tokens = tokenizer.ids2tokens(tokenizer.encode(text))
                words = sentence_postprocess(tokens)[-1]
                rows.extend(aligned_rows(text, words, result.get('timestamp', []),
                                         start, end, '<unk>' in tokens))
        return rows


def aligned_rows(text, words, timestamps, start, end, unknown=False):
    """Validate alignment, keep uncertain text, and split at acoustic pauses."""
    reasons, aligned = [], []
    if unknown:
        reasons.append('unknown_input_token')
    if len(words) != len(timestamps):
        reasons.append('word_text_mismatch')
    previous = start
    for word, stamp in zip(words, timestamps):
        if len(stamp) != 2 or not all(math.isfinite(t) for t in stamp):
            reasons.append('invalid_word_bounds')
            continue
        a, b = (start + t / 1000 for t in stamp)
        if a < start or b > end or a < previous - .02 or b <= a:
            reasons.append('invalid_word_bounds')
        a, b = max(start, a), min(end, b)
        if b <= a:
            continue
        if b - a > 2.5:
            reasons.append('long_word')
        aligned.append(dict(word=word, start=round(a, 3), end=round(b, 3), probability=None))
        previous = b
    if not aligned:
        reasons.append('missing_words')
    # Keep original text when tokenizer drops unknown tokens or timestamps fail.
    if reasons:
        return [dict(start=start, end=end, text=text,
                     timing=dict(method='fa_zh', status='review', reasons=sorted(set(reasons)),
                                 range_kind='review_only',
                                 words=aligned, review_range=[start, end], source_segment=[start, end]))]
    groups = [[]]
    for word in aligned:
        current = groups[-1]
        if current and (word['start'] - current[-1]['end'] > .5 or
                        word['end'] - current[0]['start'] > 6 or
                        sum(len(w['word']) for w in current) + len(word['word']) > 28):
            groups.append([])
        groups[-1].append(word)
    return [dict(start=g[0]['start'], end=g[-1]['end'],
                 text=''.join(w['word'] for w in g),
                 timing=dict(method='fa_zh', status='aligned', reasons=[], words=g,
                             review_range=[start, end], source_segment=[start, end])) for g in groups]
