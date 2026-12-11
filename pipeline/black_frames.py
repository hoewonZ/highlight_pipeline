"""Track sustained near-black intervals on frames already decoded by SceneManager."""
import cv2
from scenedetect.scene_detector import SceneDetector


class BlackFrameDetector(SceneDetector):
    def __init__(self, fps, sample_step, config, record_samples=False):
        self.fps, self.step = fps, sample_step
        self.mean_max = float(config.get('black_mean_max', 8.0))
        self.pixel_max = float(config.get('black_pixel_max', 24))
        self.ratio_min = float(config.get('black_ratio_min', .98))
        self.minimum = max(float(config.get('black_min_sec', .6)),
                           float(config.get('min_scene_len_sec', .5)))
        self.exit_hold = float(config.get('black_exit_sec', .4))
        if not (0 <= self.mean_max <= 255 and 0 <= self.pixel_max <= 255
                and 0 < self.ratio_min <= 1 and self.minimum > 0 and self.exit_hold > 0):
            raise ValueError('黑屏检测阈值或持续时间无效')
        self.start = self.light = self.last = None
        self.intervals = []
        self.samples = {} if record_samples else None

    def _close(self, end):
        if self.start is not None and (end-self.start)/self.fps >= self.minimum:
            self.intervals.append((self.start, end))
        self.start = self.light = None

    def process_frame(self, frame_num, frame_img):
        gray = cv2.cvtColor(cv2.resize(frame_img, (160, 90), interpolation=cv2.INTER_AREA),
                            cv2.COLOR_BGR2GRAY)
        dark = float(gray.mean()) <= self.mean_max and float((gray <= self.pixel_max).mean()) >= self.ratio_min
        if self.samples is not None:
            self.samples[frame_num] = dark
        return self.process_sample(frame_num, dark)

    def process_sample(self, frame_num, dark):
        """Apply the same temporal rule to a previously measured black-frame flag."""
        self.last = frame_num
        if dark:
            if self.start is None:
                self.start = frame_num
            self.light = None
        elif self.start is not None:
            if self.light is None:
                self.light = frame_num
            if (frame_num-self.light+self.step)/self.fps >= self.exit_hold:
                self._close(self.light)
        return []  # Merge after detection, so adaptive cuts cannot fragment a black interval.

    def finish(self, end):
        if self.start is not None:
            self._close(self.light if self.light is not None else end)


def merge_black_intervals(scene_list, detector, fps):
    """Retain scene coverage, replace nearby/inside cuts with black entry and exit."""
    from scenedetect import FrameTimecode
    if not scene_list:
        return scene_list
    first, last = scene_list[0][0].get_frames(), scene_list[-1][1].get_frames()
    detector.finish(last)
    spans = [(max(first, a), min(last, b)) for a, b in detector.intervals if a < last and b > first]
    points = {first, last}
    for start, end in scene_list:
        for t in (start.get_frames(), end.get_frames()):
            if t in (first, last) or not any(a-detector.step <= t <= b+detector.step for a,b in spans):
                points.add(t)
    for a,b in spans:
        points.update((a,b))
    points = sorted(points)
    return [(FrameTimecode(a, fps), FrameTimecode(b, fps)) for a,b in zip(points, points[1:]) if b>a]
