# -*- coding: utf-8 -*-
"""为 Windows 原生工作台提供阶段产物、视频和预览轨道数据 API。

用法：python -m pipeline.preview --serve --dir <产物目录> [--video <视频路径>]
"""
import os
import json
import argparse
import re
import subprocess
import shutil
from pipeline.scene_storage import read_scene_storage, save_scene_storage, SceneRevisionConflict
from pipeline.dialogue_storage import read_dialogue_storage, save_dialogue_storage, save_preview_dialogue_text, DialogueRevisionConflict
from pipeline.emotion_mapping import emotion_map, match_emotion_asset
from pipeline.player_settings import expression_directory, load_player_settings
from pipeline.audio_cache import default_audio_index, ensure_source_audio, read_phase3_audio_labels, source_audio_format, probe_audio_codec
import tempfile
import threading
from array import array
from math import ceil, isfinite
from sys import byteorder

from pipeline.common import read_json
from pipeline.audio_sync import validate_audio_sync_points, validate_audio_sync_ranges
from pipeline.resource_locks import resource_lock
from pipeline.subtitle_override import validate_subtitle_override


def audio_waveform(path, start, end):
    """Return peak envelopes on the same clock as the preview audio file."""
    if not (isfinite(start) and isfinite(end) and 0 <= start < end and end - start <= 21):
        raise ValueError('波形时间区间无效')
    rate = 8_000
    block = max(1, ceil((end - start) * rate / 512))
    result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-ss', str(start), '-i', str(path),
                             '-t', str(end - start), '-vn', '-ac', '2', '-ar', str(rate),
                             '-f', 's16le', 'pipe:1'], capture_output=True, timeout=20,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError('音轨波形读取失败')
    samples = array('h', result.stdout)
    if byteorder != 'little':
        samples.byteswap()
    peaks = []
    for index in range(0, len(samples), block * 2):
        chunk = samples[index:index + block * 2]
        peaks.append([min(chunk) / 32768, max(chunk) / 32768])
    return {'start': start, 'end': start + len(samples) / (rate * 2), 'step': block / rate, 'peaks': peaks}


def audio_levels(path, start=None, end=None, stream_index=None, step=.1):
    """Measure RMS in fixed time windows on the selected audio clock."""
    filters = ('aresample=4000:async=1:first_pts=0:min_hard_comp=0.002,'
               f'asetnsamples=n={round(4000 * step)}:p=0,'
               'astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=RMS_level,'
               'ametadata=mode=print:key=lavfi.astats.Overall.RMS_level:file=-')
    seek = [] if start is None else ['-ss', f'{start:.6f}']
    limit = [] if end is None else ['-t', f'{end-start:.6f}']
    stream = [] if stream_index is None else ['-map', f'0:{stream_index}']
    result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', *seek, '-i', str(path),
                             *stream, '-vn', '-sn', '-dn', *limit,
                             '-af', filters, '-f', 'null', '-'], capture_output=True, timeout=90 if limit else 300,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError('无法测量音轨电平')
    values = re.findall(rb'^lavfi\.astats\.Overall\.RMS_level=(\S+)', result.stdout, re.M)
    return [max(-120, round(level)) if isfinite(level) else -120 for level in map(float, values)]


def validate_preview_tracks(data, speech=None):
    """Validate the shared on-disk/import format before writing user selections."""
    import math
    if not isinstance(data, dict) or data.get('schema_version') != 1 or not isinstance(data.get('tracks'), list):
        raise ValueError('不支持的预览轨道格式')
    validate_audio_sync_ranges(data.get('audio_sync_ranges', []))
    validate_audio_sync_points(data.get('audio_sync_points', []))
    ids = set()
    for track in data['tracks']:
        if not isinstance(track, dict):
            raise ValueError('轨道记录无效')
        identity = track.get('id')
        if not isinstance(identity, str) or not identity.startswith('pv') or identity in ids:
            raise ValueError('轨道编号无效或重复')
        ids.add(identity)
        if track.get('cover') is not None:
            from pipeline.cover_assets import validate_cover_binding
            validate_cover_binding(track['cover'])
        if track.get('scoring') is not None:
            from pipeline.content_scoring import validate_scoring
            validate_scoring(track['scoring'])
        digest = track.get('dialogue_hash', '')
        if not isinstance(digest, str) or (digest and (len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest))):
            raise ValueError('对话哈希无效')
        if not isinstance(track.get('name'), str) or not track['name'].strip() or not isinstance(track.get('clips'), list):
            raise ValueError('轨道名称或片段列表无效')
        play_order = track.get('play_order')
        if play_order is not None and (
                not isinstance(play_order, list) or any(not isinstance(src, str) for src in play_order)
                or len(set(play_order)) != len(play_order)):
            raise ValueError('预览播放顺序无效')
        for field in ('hidden', 'expanded'):
            if not isinstance(track.get(field, []), list) or not all(isinstance(x, str) for x in track.get(field, [])):
                raise ValueError('轨道筛选或展开状态无效')
        for clip in track['clips']:
            if not isinstance(clip, dict) or clip.get('track') not in ('scenes', 'voice', 'zones'):
                raise ValueError('片段来源轨道无效')
            if not isinstance(clip.get('src'), str) or not isinstance(clip.get('sub'), str):
                raise ValueError('片段来源或分类无效')
            validate_subtitle_override(clip)
            player_id = clip.get('player_id')
            if player_id is not None and not (isinstance(player_id, str) or (type(player_id) is int and 0 < player_id <= 9007199254740991)):
                raise ValueError('片段玩家编号无效')
            if not isinstance(clip.get('player_name', ''), str):
                raise ValueError('片段玩家名称无效')
            if clip.get('virtual_scene', False) is True:
                if (clip.get('track') != 'scenes' or not isinstance(clip.get('virtual_voice_src'), str)
                        or not clip['virtual_voice_src']):
                    raise ValueError('虚拟场景来源无效')
            player_color = clip.get('player_color', '')
            if not isinstance(player_color, str) or (player_color and (len(player_color) != 7 or player_color[0] != '#'
                    or any(c.lower() not in '0123456789abcdef' for c in player_color[1:]))):
                raise ValueError('片段玩家颜色无效')
            if clip.get('emotion') is not None and clip['emotion'] not in emotion_map():
                raise ValueError('片段表情无效')
            alignment = clip.get('scene_alignment')
            if alignment is not None:
                if (clip.get('track') != 'scenes' or not isinstance(alignment, dict)
                        or type(alignment.get('original_start')) not in (int, float)
                        or type(alignment.get('original_end')) not in (int, float)
                        or not math.isfinite(alignment['original_start'])
                        or not math.isfinite(alignment['original_end'])
                        or alignment['original_start'] < 0
                        or alignment['original_end'] <= alignment['original_start']):
                    raise ValueError('场景对齐标记无效')
            start, end = clip.get('start'), clip.get('end')
            if (type(start) not in (int, float) or type(end) not in (int, float)
                    or not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start):
                raise ValueError('片段时间区间无效')
            split = clip.get('scene_split')
            if split is not None and (
                    clip['track'] != 'scenes' or not clip['src'].startswith('preview-split:')
                    or not isinstance(split, dict) or not isinstance(split.get('source'), str) or not split['source']
                    or type(split.get('start')) not in (int, float) or type(split.get('end')) not in (int, float)
                    or not math.isfinite(split['start']) or not math.isfinite(split['end'])
                    or not 0 <= split['start'] <= start < end <= split['end']):
                raise ValueError('预览分割场景无效')
            # Unreliable timing is retained for review. Draft generation omits
            # that row automatically; saving must not prevent later repair.
    return data


def serve(result_dir, video_path=None, port=8011):
    """为原生工作台提供当前项目的数据与媒体。"""
    import http.server
    import socketserver
    result_dir = os.path.abspath(result_dir)
    video_path = os.path.abspath(video_path) if video_path else ""
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    work_dir = os.path.dirname(result_dir)
    preview_path = os.path.join(work_dir, 'preview_tracks.json')
    preview_lock = threading.Lock()
    scene_lock = threading.Lock()
    dialogue_lock = threading.Lock()

    def document_lock(path):
        # Multiple native workbench sessions may read the same task data.
        return resource_lock('preview-document:' + os.path.normcase(os.path.realpath(path)))

    def read_previews():
        try:
            return validate_preview_tracks(read_json(preview_path))
        except FileNotFoundError:
            return {'schema_version': 1, 'revision': '', 'tracks': [], 'video': video_path}
    audio_streams = []
    default_stream_index = None
    audio_probe_done = False
    audio_probe_lock = threading.Lock()

    def probe_audio():
        nonlocal audio_probe_done, default_stream_index
        with audio_probe_lock:
            if audio_probe_done:
                return
            if video_path and os.path.isfile(video_path) and shutil.which("ffprobe"):
                try:
                    probe = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-select_streams", "a",
                                            "-show_entries", "stream=index:stream_tags=language,title:stream_disposition=default",
                                            "-of", "json", video_path], capture_output=True, text=True,
                                           encoding="utf-8", errors="replace", timeout=30)
                    if probe.returncode == 0:
                        streams = json.loads(probe.stdout).get("streams", [])
                        default_stream_index = default_audio_index(streams)
                        for number, stream in enumerate(streams):
                            tags = {key.lower(): value for key, value in stream.get("tags", {}).items()}
                            label = tags.get("title") or tags.get("language") or ("音轨 %d" % (number + 1))
                            audio_streams.append({"index": stream["index"], "label": label})
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
            audio_probe_done = True
    tmp_dir = os.path.join(work_dir, 'tmp')
    audio_lock = threading.Lock()

    def audio_file(stream_index):
        probe_audio()
        with audio_lock:
            return ensure_source_audio(video_path, tmp_dir, stream_index)

    def resolve_audio_stream(choice):
        probe_audio()
        if choice.startswith('native:'):
            native = int(choice[7:])
            if 0 <= native < len(audio_streams):
                return audio_streams[native]['index']
            raise ValueError('未找到所选音轨')
        index = default_stream_index if choice == 'default' else int(choice)
        if index is not None and not any(track['index'] == index for track in audio_streams):
            raise ValueError('未找到所选音轨')
        return index

    def audio_choices():
        probe_audio()
        labels = read_phase3_audio_labels(video_path, tmp_dir)
        by_index = {str(track["index"]): track for track in audio_streams}
        selected = [dict(by_index[index], label=label)
                    for index, label in labels.items() if index in by_index] if isinstance(labels, dict) else []
        return {"tracks": selected or audio_streams, "configured": bool(selected), "source_tracks": audio_streams}

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=root_dir, **kwargs)

        def log_message(self, *_args):
            pass

        def send_json(self, status, data):
            payload = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            from urllib.parse import urlsplit
            import uuid
            route = urlsplit(self.path).path
            if route not in ('/preview-tracks', '/preview-tracks/validate', '/scene-document', '/speech-document'):
                self.send_error(404)
                return
            origin = self.headers.get('Origin')
            if origin and origin != 'http://' + self.headers.get('Host', ''):
                self.send_json(403, {'error': '仅允许当前页面保存'})
                return
            if route == '/speech-document':
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 32*1024*1024:
                        raise ValueError('对话文件大小需在32 MB以内')
                    request = json.loads(self.rfile.read(size).decode('utf-8'))
                    if not isinstance(request, dict):
                        raise ValueError('保存请求必须为对象')
                    with dialogue_lock, document_lock(os.path.join(result_dir, 'speech.json')):
                        if 'text_updates' in request:
                            result = save_preview_dialogue_text(result_dir, request['text_updates'], request.get('revision'))
                        else:
                            result = save_dialogue_storage(result_dir, request.get('document'), request.get('revision'))
                    self.send_json(200, result)
                except DialogueRevisionConflict as exc:
                    self.send_json(409, {'error': str(exc)})
                except (OSError, ValueError, TypeError) as exc:
                    self.send_json(400, {'error': str(exc)})
                return
            if route == '/scene-document':
                try:
                    size = int(self.headers.get('Content-Length','0'))
                    if not 0 < size <= 32*1024*1024:
                        raise ValueError('场景文件大小需在32 MB以内')
                    request = json.loads(self.rfile.read(size).decode('utf-8'))
                    if not isinstance(request,dict):
                        raise ValueError('保存请求必须为对象')
                    with scene_lock, document_lock(os.path.join(result_dir, 'scenes.json')):
                        result = save_scene_storage(result_dir,request.get('document'),request.get('revision'))
                    self.send_json(200,result)
                except SceneRevisionConflict as exc:
                    self.send_json(409,{'error':str(exc)})
                except (OSError,ValueError,TypeError) as exc:
                    self.send_json(400,{'error':str(exc)})
                return
            staging_path = None
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 10 * 1024 * 1024:
                    raise ValueError('预览文件大小需在 10 MB 以内')
                data = validate_preview_tracks(json.loads(self.rfile.read(size).decode('utf-8')))
                source_path = os.path.join(result_dir, 'speech.json')
                source_speech = read_json(source_path).get('speech', []) if os.path.isfile(source_path) else []
                validate_preview_tracks(data, source_speech)
                if route == '/preview-tracks/validate':
                    self.send_json(200, {'valid': True})
                    return
                with preview_lock, document_lock(preview_path):
                    previous = read_previews()
                    if data.get('revision', '') != previous.get('revision', ''):
                        self.send_json(409, {'error': '文件已被其他页面修改，请先导出当前版本，再重新加载'})
                        return
                    data['revision'] = uuid.uuid4().hex
                    data['video'] = video_path
                    os.makedirs(work_dir, exist_ok=True)
                    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=work_dir,
                                                     suffix='.json.tmp', delete=False) as staging:
                        staging_path = staging.name
                        json.dump(data, staging, ensure_ascii=False, indent=2, allow_nan=False)
                    os.replace(staging_path, preview_path)
                self.send_json(200, {'revision': data['revision']})
            except (ValueError, OSError, TypeError) as exc:
                self.send_json(400, {'error': str(exc)})
            finally:
                if staging_path and os.path.isfile(staging_path):
                    os.unlink(staging_path)

        def send_head(self):
            from urllib.parse import urlsplit, unquote
            route = unquote(urlsplit(self.path).path)
            name = os.path.basename(route)
            suffix = os.path.splitext(name)[1].lower()
            if (route == f"/data/{name}" and suffix == ".json"
                    or route == f"/frames/{name}" and suffix in (".jpg", ".jpeg", ".png", ".webp")):
                return super().send_head()
            self.send_error(404)
            return None

        def translate_path(self, path):
            from urllib.parse import urlsplit, unquote
            route = unquote(urlsplit(path).path)
            folder = result_dir if route.startswith("/data/") else os.path.join(tmp_dir, "frames")
            return os.path.join(folder, os.path.basename(route))

        def do_GET(self):
            from urllib.parse import parse_qs, unquote, urlsplit
            url = urlsplit(self.path)
            route = url.path
            if route == '/player-settings':
                try:
                    from pipeline.build_jianying import classic_layout_positions

                    from pipeline.player_profiles import load_profiles, default_profile_slot, selected_profile
                    query = parse_qs(url.query)
                    slot = query.get('profile', [''])[0] or default_profile_slot()
                    settings = dict(selected_profile(slot))
                    settings['profile_slot'] = slot
                    settings['default_slot'] = default_profile_slot()
                    settings['profiles'] = [{'slot': key, 'name': value['name']} for key, value in load_profiles().items()]
                    positions = classic_layout_positions({}, {})
                    settings['preview_expression_layout'] = {
                        side: positions[f'gif_{side}'] for side in ('left', 'right')
                    }
                    self.send_json(200, settings)
                except (OSError, ValueError) as exc:
                    self.send_json(400, {'error': str(exc)})
                return
            if route == '/player-expression':
                query = parse_qs(url.query)
                name = query.get('player', [''])[0]
                emotion = query.get('emotion', ['playing'])[0]
                try:
                    from pipeline.player_profiles import selected_profile
                    folder = expression_directory(selected_profile(query.get('profile', [''])[0]), name)
                    image = match_emotion_asset(folder, emotion)
                    if image is None or image.resolve().parent != image.parent.resolve():
                        self.send_error(404)
                        return
                    self._send_media(image, 'image/png')
                except (OSError, ValueError):
                    self.send_error(404)
                return
            if route == '/event-catalog':
                try:
                    path = os.path.join(work_dir, 'event_catalog.json')
                    self.send_json(200, read_json(path) if os.path.isfile(path) else {'events': []})
                except (OSError, ValueError, TypeError) as exc:
                    self.send_json(400, {'error': str(exc)})
                return
            if route == '/speech-document':
                try:
                    with dialogue_lock:
                        data = read_dialogue_storage(result_dir)
                    self.send_json(200, data)
                except (OSError, ValueError, TypeError) as exc:
                    self.send_json(400, {'error': str(exc)})
                return
            if route == '/scene-document':
                try:
                    with scene_lock:
                        data = read_scene_storage(result_dir)
                    self.send_json(200,data)
                except (OSError,ValueError) as exc:
                    self.send_json(400,{'error':str(exc)})
                return
            if route == '/preview-tracks':
                try:
                    with preview_lock:
                        data = read_previews()
                    self.send_json(200, data)
                except (ValueError, OSError) as exc:
                    self.send_json(400, {'error': str(exc)})
                return
            if route.startswith("/prepare-audio/"):
                try:
                    probe_audio()
                    choice = route.rsplit("/", 1)[1]
                    index = default_stream_index if choice == 'default' else int(choice)
                    if choice == 'default' and index is None:
                        self.send_json(200, {'url': None})
                        return
                    if not any(t["index"] == index for t in audio_streams):
                        raise ValueError("未找到所选音轨")
                    audio_file(index)
                    status, data = 200, {"url": "/audio/%d" % index}
                except (ValueError, RuntimeError, OSError) as exc:
                    status, data = 500, {"error": str(exc)}
                payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if route.startswith(('/audio-waveform/', '/audio-levels/')):
                try:
                    index = resolve_audio_stream(unquote(route.rsplit('/', 1)[1]))
                    if route.startswith('/audio-levels/'):
                        data = {'levels': audio_levels(audio_file(index)) if index is not None else []}
                    else:
                        query = parse_qs(url.query)
                        start, end = (float(query.get(key, ['nan'])[0]) for key in ('start', 'end'))
                        if not (0 <= start < end and end - start <= 21 and isfinite(end)):
                            raise ValueError('波形时间区间无效')
                        data = (audio_waveform(audio_file(index), start, end) if index is not None else
                                {'start': start, 'end': start, 'step': 1, 'peaks': []})
                    status = 200
                except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                    status, data = 400, {'error': str(exc)}
                try:
                    self.send_json(status, data)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # The waveform view changed while FFmpeg was reading.
                return
            if route == "/audio-info":
                payload = json.dumps(audio_choices(), ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if route.startswith("/audio/"):
                try:
                    index = int(route.rsplit("/", 1)[1])
                    if not any(t["index"] == index for t in audio_streams):
                        raise ValueError("未找到音轨")
                    path = audio_file(index)
                    mime = "audio/mp4" if path.suffix == ".m4a" else source_audio_format(probe_audio_codec(video_path, index))[1]
                    self._send_media(path, mime)
                except (ValueError, RuntimeError, OSError) as exc:
                    self.send_error(404 if isinstance(exc, ValueError) else 500, str(exc))
                return
            if route == "/video":
                self._send_video()
                return
            if route == "/":
                self.send_error(404, "原生工作台通过 API 访问此服务")
                return
            return super().do_GET()

        def _send_video(self):
            if not video_path or not os.path.isfile(video_path):
                self.send_error(404, "Video not found")
                return
            content_type = "video/x-matroska" if video_path.lower().endswith(".mkv") else "video/mp4"
            self._send_media(video_path, content_type)

        def _send_media(self, path, content_type):
            size = os.path.getsize(path)
            start, end, status = 0, size - 1, 200
            header = self.headers.get("Range", "")
            if header.startswith("bytes="):
                try:
                    a, b = header[6:].split("-", 1)
                    if a:
                        start = int(a)
                        end = min(int(b), size - 1) if b else size - 1
                    else:
                        start, end = max(0, size - int(b)), size - 1
                    if start > end or start >= size:
                        raise ValueError
                    status = 206
                except ValueError:
                    self.send_error(416, "Invalid range")
                    return
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            with open(path, "rb") as f:
                f.seek(start)
                remaining = end - start + 1
                while remaining:
                    chunk = f.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def do_HEAD(self):
            from urllib.parse import urlsplit
            if urlsplit(self.path).path == "/video":
                if not video_path or not os.path.isfile(video_path):
                    self.send_error(404, "Video not found")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/x-matroska" if video_path.lower().endswith(".mkv") else "video/mp4")
                self.send_header("Content-Length", str(os.path.getsize(video_path)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                return
            return super().do_HEAD()

    class ReusableTCPServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with ReusableTCPServer(("127.0.0.1", port), Handler) as httpd:
        print("http://127.0.0.1:%d/" % httpd.server_address[1], flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n[preview] 已停止服务")


def main():
    ap = argparse.ArgumentParser(description="启动原生工作台的本地数据服务")
    ap.add_argument("--dir", required=True, help="阶段产物目录")
    ap.add_argument("--video", default=None, help="视频路径（可省略）")
    ap.add_argument("--serve", action="store_true", help="启动预览服务")
    ap.add_argument("--port", type=int, default=8011)
    args = ap.parse_args()
    if not args.serve:
        ap.error("请使用 --serve 启动预览服务")
    serve(args.dir, args.video, args.port)


if __name__ == "__main__":
    main()
