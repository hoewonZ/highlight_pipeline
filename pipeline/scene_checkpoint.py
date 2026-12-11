"""Resume scene measurements without resetting adaptive/black temporal decisions."""
import json
import math
import time
from pathlib import Path

from pipeline.checkpoints import load_checkpoint
from pipeline.common import write_json
from pipeline.progress import progress


def scan_samples(video, directory, adaptive_args, scene_cfg, step):
    from scenedetect import SceneManager
    from scenedetect.detectors import AdaptiveDetector
    from scenedetect.scene_detector import SceneDetector
    from pipeline.black_frames import BlackFrameDetector

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    journal = directory / 'samples.jsonl'
    samples = []
    valid_bytes = 0
    if journal.exists():
        with journal.open('rb') as source:
            for line in source:
                try:
                    if not line.endswith(b'\n'):
                        break
                    frame, score, dark = json.loads(line)
                    if (not isinstance(frame, int) or frame < 0 or
                            (samples and frame != samples[-1][0] + step) or
                            not isinstance(score, (int, float)) or not math.isfinite(score) or not isinstance(dark, bool)):
                        break
                    samples.append((frame, score, dark))
                    valid_bytes += len(line)
                except (ValueError, TypeError):
                    break
        # A process killed during append may leave a partial final line.
        with journal.open('r+b') as source:
            source.truncate(valid_bytes)
    completed = load_checkpoint(directory / 'scan_complete.json', {})
    if samples and completed.get('last_sample') == samples[-1][0]:
        progress(1, '场景扫描（复用）', completed['end_frame'], completed['end_frame'])
        return samples, completed['end_frame']

    # OpenCV may stop a sequential MKV decode just before its reported duration.
    # Retry the unmeasured tail once from the durable sampling predecessor. Never
    # bless an early EOF or discard the journal merely because read() returned False.
    attempts = []
    for attempt in range(2):
        last = samples[-1][0] if samples else -1
        if last >= 0:
            # Decode the predecessor again to restore the HSV comparison state. All
            # temporal decisions are replayed from measurements after scanning.
            video.seek(last)
            print(f'[p1] 从已存档采样帧 {last} 继续扫描，复用 {len(samples)} 条测量', flush=True)
        detector = AdaptiveDetector(**adaptive_args)
        black = BlackFrameDetector(video.frame_rate, step, scene_cfg, record_samples=True) if scene_cfg.get('black_enabled', True) else None
        manager = SceneManager()
        manager.add_detector(detector)
        if black:
            manager.add_detector(black)
        total_frames = video.duration.get_frames()
        progress(1, '场景扫描', max(0, last), total_frames)
        with journal.open('a', encoding='utf-8', buffering=1) as output:
            class Recorder(SceneDetector):
                updated = 0.0

                def process_frame(self, frame_num, frame_img):
                    if frame_num <= last:
                        return []
                    row = (frame_num, float(detector._frame_score), bool(black.samples[frame_num]) if black else False)
                    output.write(json.dumps(row) + '\n')
                    samples.append(row)
                    if black:
                        black.samples.pop(frame_num, None)
                    now = time.monotonic()
                    if now - self.updated >= 1:
                        self.updated = now
                        progress(1, '场景扫描（测量已存档）', min(total_frames, frame_num + step), total_frames)
                    return []
            manager.add_detector(Recorder())
            decoded = manager.detect_scenes(video, show_progress=False, frame_skip=step-1)
        end = video.frame_number
        attempts.append(dict(start_sample=last, decoded_frames=decoded, end_frame=end,
                             last_sample=samples[-1][0] if samples else None))
        complete = (bool(samples) and decoded > 0 and end >= total_frames - step
                    and 0 <= end - samples[-1][0] <= step)
        if complete:
            break
        if attempt == 0:
            print(f'[p1] 扫描提前结束：解码到 {end}/{total_frames} 帧，'
                  f'最后采样 {samples[-1][0] if samples else "无"}；'
                  '保留测量，自动重定位并重试尾部一次', flush=True)
    else:
        write_json(directory / 'scan_incomplete.json', dict(expected_frames=total_frames,
                   sample_step=step, attempts=attempts))
        raise RuntimeError(f'场景扫描未到视频末尾，自动重试后仍仅解码到 {end}/{total_frames} 帧；'
                           '已保留测量存档及 scan_incomplete.json；请检查视频尾部解码，修复后用 reuse 继续')
    write_json(directory / 'scan_complete.json', dict(last_sample=samples[-1][0], end_frame=end, expected_frames=total_frames, attempts=attempts))
    progress(1, '场景扫描', end, total_frames)
    return samples, end
