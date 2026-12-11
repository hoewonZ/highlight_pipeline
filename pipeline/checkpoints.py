"""Content-keyed checkpoints and bounded background result publication."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
from threading import Lock

from pipeline.common import read_json, write_json, error_guidance


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     default=str).encode('utf-8')).hexdigest()


def identity(path):
    if isinstance(path, (list, tuple)):
        # Long recordings use an ordered list of WAV parts on one timeline.
        return [identity(part) for part in path]
    path = Path(path).resolve()
    try:
        stat = path.stat()
        return [os.path.normcase(str(path)), stat.st_size, stat.st_mtime_ns]
    except OSError:
        return [os.path.normcase(str(path)), None]


def phase1_key(cfg):
    settings = {k: v for k, v in cfg['phase1']['scene'].items() if k != 'thumbnail_workers'}
    death = cfg.get('death_detect', {})
    death = death if death.get('enabled') else {'enabled': False}
    return fingerprint(['phase1-v2', identity(cfg['video']), settings, death,
                        cfg.get('phase2', {}).get('vlm', {}).get('video_type', 'game')])


def scene_scan_key(video, settings):
    scan_settings = {k: v for k, v in settings.items() if k not in
                     ('images_per_scene', 'include_midpoint', 'thumb_width', 'thumbnail_workers', 'max_scene_len_sec')}
    return fingerprint(['scan-v1', identity(video), scan_settings])


def scene_images_key(video, settings):
    return fingerprint([scene_scan_key(video, settings), settings.get('max_scene_len_sec'),
                        settings.get('images_per_scene'), settings.get('include_midpoint'), settings['thumb_width']])


def phase2_key(cfg):
    settings = dict(cfg['phase2']['vlm'])
    settings.pop('image_dedup_workers', None)
    model = Path(settings['model'])
    files = [identity(p) for p in sorted(model.glob('*')) if p.is_file()] if model.is_dir() else [identity(model)]
    prompts = [p.read_text(encoding='utf-8') for p in sorted(Path(__file__).with_name('prompts').glob('*.txt'))]
    return fingerprint(['phase2-v2', identity(cfg['video']), settings, files, prompts])


def phase2_images(cfg, scenes):
    return fingerprint([identity(Path(cfg['tmp']['frames']) / name) for sc in scenes
                        for name in sc.get('frames', [f"scene_{sc['idx']:03d}.jpg"])])


def phase3_key(cfg):
    from pipeline.config import AUDIO_ANALYSIS_VERSION
    settings = {k: v for k, v in cfg['phase3'].items() if not k.startswith('player_voice')}
    settings['ast'] = {k: v for k, v in settings['ast'].items() if k != 'batch_size'}
    parts = ['phase3-v2-word-timing', AUDIO_ANALYSIS_VERSION, identity(cfg['video']), settings,
             cfg.get('phase2', {}).get('vlm', {}).get('video_type', 'game')]
    if cfg['phase3']['asr'].get('backend', 'whisper') == 'paraformer':
        parts.append('fa-zh-sentence-v3')
    return fingerprint(parts)


def load_checkpoint(path, default=None):
    try:
        value = read_json(path)
        if default is not None and not isinstance(value, type(default)):
            print(f'[断点警告] 缓存结构不符合预期，忽略并重新计算：{path}', flush=True)
            return default
        return value
    except FileNotFoundError:
        return default  # First run: a missing checkpoint is expected.
    except (OSError, ValueError) as exc:
        print(f'[断点警告] 无法读取缓存，将重新计算该项：{path}。'
              f'{error_guidance(exc)} 原始错误：{exc}', flush=True)
        return default


class ResultPublisher:
    """One pending snapshot at most; propagate disk failures and join on exit."""
    def __init__(self, path):
        self.path = path
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='result-save')
        self.future = None
        self.pending = None
        self.lock = Lock()
        self.running = False
        self.error = None

    def submit(self, data):
        snapshot = deepcopy(data)
        with self.lock:
            if self.error:
                raise self.error
            self.pending = snapshot
            if not self.running:
                self.running = True
                self.future = self.pool.submit(self._drain)

    def _drain(self):
        try:
            while True:
                with self.lock:
                    data, self.pending = self.pending, None
                    if data is None:
                        self.running = False
                        return
                write_json(self.path, data)
        except BaseException as exc:
            with self.lock:
                self.error, self.running = exc, False
            print(f'[后台保存失败] 结果文件：{self.path}；停止接收后续快照。'
                  f'{error_guidance(exc)} 已落盘的断点可供下次reuse续跑，'
                  '最新内存进度可能尚未写入汇总文件。', flush=True)
            raise

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, tb):
        try:
            if self.future is not None:
                try:
                    self.future.result()
                except BaseException as save_error:
                    if exc_value is None:
                        raise
                    if save_error is not exc_value:
                        print(f'[退出警告] 等待后台保存时另有异常：{save_error}；'
                              '保留最先导致任务退出的异常。', flush=True)
        finally:
            self.pool.shutdown(wait=True)
