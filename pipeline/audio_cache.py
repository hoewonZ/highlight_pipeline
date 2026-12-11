"""Small manifests for reusable audio preprocessing, independent of scene analysis."""
import hashlib
import json
import math
import os
import subprocess
import tempfile
from contextlib import ExitStack
from pathlib import Path


def file_identity(path):
    p = Path(path).resolve()
    stat = p.stat()
    return {"path": os.path.normcase(str(p)), "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns}


def audio_info(path):
    import soundfile as sf
    # Reading the final frame catches interrupted/truncated WAV writes too.
    with sf.SoundFile(str(path)) as f:
        if f.frames <= 0:
            raise ValueError("empty audio")
        result = {"duration": f.frames / f.samplerate,
                  "sr": f.samplerate, "channels": f.channels}
        f.seek(f.frames - 1)
        if len(f.read(1)) != 1:
            raise ValueError("incomplete audio")
        return result


def _audio_cache_dir(video, tmp_dir, version):
    key = {"source": file_identity(video), "format": version}
    fingerprint = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:20]
    return Path(tmp_dir) / "preview_audio" / fingerprint


def preview_audio_dir(video, tmp_dir):
    """The workspace owns its audio; moving the video does not invalidate it.

    Keep using old hash directories when present, without reconstructing their
    source identity. New workspaces store tracks directly in preview_audio.
    """
    root = Path(tmp_dir) / "preview_audio"
    for directory in _preview_audio_dirs(tmp_dir):
        if any(_cached_tracks(directory)):
            return directory
    return root


def _preview_audio_dirs(tmp_dir):
    root = Path(tmp_dir) / "preview_audio"
    return [root, *sorted(p for p in root.iterdir() if p.is_dir())] if root.is_dir() else [root]


def _cached_tracks(directory, stream_index=None):
    # Only completed named outputs qualify; FFmpeg temporary files do not.
    extensions = {'.m4a', '.mp3', '.ogg', '.flac', '.wav'}
    pattern = 'audio_*' if stream_index is None else f'audio_{stream_index}.*'
    return (p for p in sorted(directory.glob(pattern))
            if p.suffix in extensions and p.stem.removeprefix('audio_').isdigit()
            and p.is_file() and p.stat().st_size > 0)


def legacy_preview_audio_dir(video, tmp_dir):
    return _audio_cache_dir(video, tmp_dir, "aac-64k-v1")


def read_phase3_audio_labels(video, tmp_dir):
    """Read the stream labels published by stage 3, including the older cache location."""
    from pipeline.common import read_json

    path = preview_audio_dir(video, tmp_dir) / 'labels.json'
    try:
        labels = read_json(path)
    except (OSError, ValueError):
        try:
            labels = read_json(legacy_preview_audio_dir(video, tmp_dir) / 'labels.json')
        except (OSError, ValueError):
            return {}
    return labels if isinstance(labels, dict) else {}


def source_audio_format(codec):
    formats = {'aac': ('.m4a', 'audio/mp4'), 'mp3': ('.mp3', 'audio/mpeg'),
               'opus': ('.ogg', 'audio/ogg'), 'vorbis': ('.ogg', 'audio/ogg'),
               'flac': ('.flac', 'audio/flac'), 'pcm_s16le': ('.wav', 'audio/wav')}
    if codec not in formats:
        raise ValueError(f'音轨编码 {codec} 暂不支持免转码预览和草稿，请使用 AAC 等兼容编码录制。')
    return formats[codec]


def probe_audio_codec(video, stream_index):
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_entries',
                             'stream=index,codec_name', '-select_streams', 'a',
                             '-of', 'json', str(video)], capture_output=True,
                            text=True, encoding='utf-8', errors='replace')
    if result.returncode:
        raise RuntimeError('无法读取源音轨编码: ' + result.stderr[-1000:])
    for stream in json.loads(result.stdout).get('streams', []):
        if stream['index'] == stream_index:
            return stream['codec_name']
    raise ValueError(f'找不到音轨 {stream_index}')


def default_audio_index(streams):
    if streams:
        return next((s['index'] for s in streams if s.get('disposition', {}).get('default')),
                    streams[0]['index'])
    return None


def probe_default_audio(video):
    result = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a',
                             '-show_entries', 'stream=index:stream_disposition=default',
                             '-of', 'json', str(video)], capture_output=True, text=True,
                            encoding='utf-8', errors='replace', timeout=30)
    if result.returncode:
        raise RuntimeError('无法读取默认音轨: ' + result.stderr[-1000:])
    return default_audio_index(json.loads(result.stdout).get('streams', []))


def source_audio_path(video, tmp_dir, stream_index, codec=None):
    for directory in _preview_audio_dirs(tmp_dir):
        cached = next(_cached_tracks(directory, stream_index), None)
        if cached is not None:
            return cached
    codec = codec or probe_audio_codec(video, stream_index)
    extension, _ = source_audio_format(codec)
    return preview_audio_dir(video, tmp_dir) / f'audio_{stream_index}{extension}'


ANALYSIS_PCM_VERSION = 2


def analysis_audio_args(sr):
    """Keep packet timestamp gaps on the source media clock as PCM silence."""
    return ['-copyts', '-map', '0:a:0', '-ac', '1', '-af',
            f'aresample={sr}:async=1:first_pts=0:min_hard_comp=0.001',
            '-ar', str(sr), '-c:a', 'pcm_s16le']


def preview_audio_args(stream_index):
    return ['-map', f'0:{stream_index}', '-vn', '-c:a', 'copy']


def ensure_source_audio(video, tmp_dir, stream_index, codec=None, progress=None):
    from pipeline.resource_locks import resource_lock
    output = source_audio_path(video, tmp_dir, stream_index, codec)
    if progress:
        progress(None)
    with resource_lock('audio-cache:' + os.path.normcase(os.path.realpath(output))):
        if not output.is_file() or output.stat().st_size == 0:
            if progress:
                prepare_audio_outputs(video, [(output, preview_audio_args(stream_index))], progress=progress)
            else:
                prepare_audio_outputs(video, [(output, preview_audio_args(stream_index))])
        elif progress:
            progress(100.0)
    return output


def ensure_source_audios(video, tmp_dir, stream_indexes, progress=None):
    """Reuse cached tracks and copy all missing tracks in one source scan."""
    from pipeline.resource_locks import resource_lock
    indexes = list(stream_indexes)
    if len(set(indexes)) != len(indexes):
        raise ValueError('音轨编号不能重复')
    outputs = [(source_audio_path(video, tmp_dir, index), index) for index in indexes]
    if progress:
        progress(None)
    with ExitStack() as locks:
        for path, _ in sorted(outputs, key=lambda item: os.path.normcase(os.path.realpath(item[0]))):
            locks.enter_context(resource_lock('audio-cache:' + os.path.normcase(os.path.realpath(path))))
        missing = [(path, preview_audio_args(index)) for path, index in outputs
                   if not path.is_file() or path.stat().st_size == 0]
        if missing:
            if progress:
                prepare_audio_outputs(video, missing, progress=progress)
            else:
                prepare_audio_outputs(video, missing)
        elif progress:
            progress(100.0)
    return [path for path, _ in outputs]


def prepare_audio_outputs(video, outputs, progress=None):
    """Create the missing WAV/M4A outputs in a single pass over the source."""
    if not outputs:
        return
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if progress:
        cmd += ['-nostats', '-progress', 'pipe:1']
    cmd += ["-i", str(video)]
    with ExitStack() as stack:
        staged = []
        for output, args in outputs:
            output = Path(output)
            output.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=output.parent, suffix=output.suffix, delete=False) as f:
                part = Path(f.name)
            stack.callback(part.unlink, missing_ok=True)
            cmd.extend([*args, str(part)])
            staged.append((part, output))
        if progress:
            duration = None
            try:
                probe = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                                        '-of', 'default=noprint_wrappers=1:nokey=1', str(video)],
                                       capture_output=True, text=True, timeout=30, check=True)
                duration = float(probe.stdout.strip())
                if not math.isfinite(duration) or duration <= 0:
                    duration = None
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
            if duration is None:
                progress(None)
            with tempfile.TemporaryFile(mode='w+t', encoding='utf-8') as errors:
                process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errors,
                                           text=True, encoding='utf-8', errors='replace')
                try:
                    for line in process.stdout:
                        key, _, value = line.strip().partition('=')
                        if key == 'out_time_us' and duration:
                            try:
                                progress(max(0.0, min(99.0, float(value) / 1_000_000 / duration * 100)))
                            except ValueError:
                                pass
                    process.stdout.close()
                    code = process.wait()
                except BaseException:
                    process.kill()
                    process.wait()
                    raise
                if code:
                    errors.seek(0)
                    raise RuntimeError(errors.read()[-2000:] or 'FFmpeg 音轨提取失败')
        else:
            result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if result.returncode:
                raise RuntimeError(result.stderr[-2000:] or "FFmpeg 音轨提取失败")
        for part, output in staged:
            if output.suffix == ".wav":
                audio_info(part)
            elif not part.stat().st_size:
                raise RuntimeError(f"FFmpeg 未生成预览音轨: {output}")
        for part, output in staged:
            os.replace(part, output)
        if progress:
            progress(100.0)


def cache_record(path, key, outputs):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(target.suffix + ".part")
    part.write_text(json.dumps({"version": 1, "key": key,
                               "outputs": [file_identity(p) for p in outputs]},
                              ensure_ascii=False), encoding="utf-8")
    os.replace(part, target)


def cache_matches(path, key, outputs, *, duration, sr=None, channels=None,
                  legacy=False, source_mtime_ns=0):
    try:
        for output in outputs:
            info = audio_info(output)
            if (abs(info["duration"] - duration) > 1.0
                    or (sr is not None and info["sr"] != sr)
                    or (channels is not None and info["channels"] != channels)):
                return False
        if Path(path).exists():
            record = json.loads(Path(path).read_text(encoding="utf-8"))
            return (record.get("version") == 1 and record.get("key") == key
                    and record.get("outputs") == [file_identity(p) for p in outputs])
        # Older runs have no manifests. Only adopt complete outputs when the caller
        # can establish source provenance and they were written after the input.
        if legacy and all(Path(p).stat().st_mtime_ns >= source_mtime_ns for p in outputs):
            cache_record(path, key, outputs)
            return True
    except (OSError, ValueError, RuntimeError, KeyError):
        pass
    return False
