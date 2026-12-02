"""畫面沒人時的省電檢查：用縮小的灰階畫面相減判斷有沒有動靜，有動靜才交給 MediaPipe。

畫面相減的運算量遠小於 MediaPipe，所以沒人時幾乎不佔運算。人走進畫面、
倒下或掙扎都會造成畫面變化；看到動靜後 hold_s 秒內照常辨識，
避免倒地後不動、MediaPipe 又剛好沒辨識到時錯過。
另外每 max_idle_s 秒無論如何辨識一次，以防人在畫面裡靜止不動卻一直沒被辨識到。
"""
from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class MotionConfig:
    pixel_threshold: int = 25  # 灰階差超過多少算這個像素有變化（0～255）
    changed_ratio: float = 0.01  # 有變化的像素超過多少比例算有動靜
    hold_s: float = 15.0  # 看到動靜後持續辨識幾秒
    max_idle_s: float = 30.0  # 沒動靜時最久多少秒強制辨識一次
    width: int = 80  # 比對用的縮圖寬度（像素）


class MotionGate:
    def __init__(self, config: MotionConfig = MotionConfig(), idle_interval_s: float = 3.0):
        self.config = config
        self.idle_interval_s = idle_interval_s
        self._reference = None
        self._last_motion: Optional[float] = None

    def should_estimate(self, image: Any, timestamp: float, since_last_estimate: Optional[float]) -> bool:
        """回傳這張畫面是否需要做關節點辨識。

        since_last_estimate：距離上一次辨識幾秒（None 代表還沒辨識過）。
        剛看到動靜就立刻辨識；動靜後 hold_s 秒內每 idle_interval_s 秒辨識一次；
        其他時候只在 max_idle_s 到期時辨識。image 不是 numpy 影像時一律回傳 True。
        """
        return self.decide(self.observe(image, timestamp), timestamp, since_last_estimate)

    def observe(self, image: Any, timestamp: float) -> Optional[bool]:
        """和上一張畫面相減，回傳有沒有動靜；image 不是 numpy 影像時回傳 None。

        FallMonitorApp 每一格都呼叫，畫面上有人時也用來決定要不要加快辨識。
        """
        small = self._shrink(image)
        if small is None:
            return None
        moved = self._changed(small)
        self._reference = small
        if moved:
            self._last_motion = timestamp
        return moved

    def moved_within(self, timestamp: float, seconds: float) -> bool:
        """最近 seconds 秒內畫面有沒有動靜。"""
        return self._last_motion is not None and timestamp - self._last_motion <= seconds

    def decide(self, moved: Optional[bool], timestamp: float, since_last_estimate: Optional[float]) -> bool:
        """沒人時要不要辨識，moved 是 observe() 的結果。"""
        if moved is None or moved:
            return True
        recent = self._last_motion is not None and timestamp - self._last_motion <= self.config.hold_s
        if recent and (since_last_estimate is None or since_last_estimate >= self.idle_interval_s):
            return True
        if since_last_estimate is None or since_last_estimate >= self.config.max_idle_s:
            return True
        return False

    def _changed(self, small) -> bool:
        if self._reference is None or self._reference.shape != small.shape:
            return True
        import numpy as np

        diff = np.abs(small.astype(np.int16) - self._reference.astype(np.int16))
        return float((diff > self.config.pixel_threshold).mean()) >= self.config.changed_ratio

    def _shrink(self, image):
        shape = getattr(image, "shape", None)
        if shape is None or len(shape) < 2 or not hasattr(image, "mean"):
            return None
        step = max(1, shape[1] // self.config.width)
        small = image[::step, ::step]
        return small.mean(axis=2) if small.ndim == 3 else small
