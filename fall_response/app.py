"""主流程：影像 → 人體關節點 → 跌倒偵測 → 事件處理。"""
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from typing import Callable, Iterable, Optional

from .fall_detector import FallDetector, FallState, FallUpdate
from .incident import IncidentManager, IncidentRecord
from .models import Frame, Pose
from .zones import hips_on_floor

logger = logging.getLogger(__name__)

MonitorCallback = Callable[[Frame, Optional[Pose], FallUpdate], bool]


class FallMonitorApp:
    """事件處理放在背景執行緒，Temi 移動與對話期間影像仍持續處理。"""

    def __init__(
        self,
        estimator,
        detector: FallDetector,
        incidents: IncidentManager,
        floor_zones=(),
        sample_interval_s: float = 0.0,
        idle_interval_s: Optional[float] = None,
        motion_gate=None,
    ):
        """floor_zones：框選的跌倒區域，人在區域內倒地太久也會判定為疑似跌倒。

        sample_interval_s：每隔幾秒才做一次關節點辨識，0 代表每一格都做。
        idle_interval_s：上一次沒看到人時改用的間隔（較長），可再減少運算；None 代表和 sample_interval_s 相同。
        中間略過的畫面不做辨識，但仍會交給 on_frame 顯示，沿用上一次的結果。
        motion_gate：MotionGate；沒看到人時先用畫面相減檢查有沒有動靜，有動靜才做關節點辨識。
        只在偵測器還沒開始計時（MONITORING）時使用，躺地計時中照常辨識。
        """
        self._estimator = estimator
        self._sample_interval_s = sample_interval_s
        self._idle_interval_s = sample_interval_s if idle_interval_s is None else idle_interval_s
        self._motion_gate = motion_gate
        self.estimate_count = 0
        self._detector = detector
        self._incidents = incidents
        self._floor_zones = tuple(floor_zones)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="incident")
        self._active: Optional[Future] = None
        self.records: list[IncidentRecord] = []

    def run(self, frames: Iterable[Frame], on_frame: Optional[MonitorCallback] = None) -> None:
        """on_frame 回傳 False 時結束。"""
        last_sample: Optional[float] = None
        pose: Optional[Pose] = None
        update = FallUpdate(self._detector.state, 0.0)
        try:
            for frame in frames:
                if not self._should_estimate(frame, pose, last_sample):
                    self._collect_finished()
                    if on_frame is not None and on_frame(frame, pose, replace(update, event=None)) is False:
                        break
                    continue
                last_sample = frame.timestamp
                pose = self._estimator.estimate(frame)
                self.estimate_count += 1
                shape = getattr(frame.image, "shape", None)
                frame_size = (shape[1], shape[0]) if shape is not None else None
                # 沒有框選區域時傳 None：LyingDetector 視整個畫面為地面，FallDetector 視為不在地面
                on_floor = hips_on_floor(self._floor_zones, pose, frame_size) if self._floor_zones else None
                update = self._detector.update(pose, frame.timestamp, on_floor=on_floor)
                if update.event is not None:
                    event = update.event
                    if frame_size is not None:
                        # 偵測器只看得到關節點，畫面大小由這裡補上，才能換算跌倒區域
                        event = replace(event, frame_size=frame_size)
                    position = tuple(round(v) for v in event.position_px) if event.position_px else "未知"
                    logger.warning("疑似跌倒：位置=%s 遮擋=%s", position, event.occluded)
                    self._active = self._executor.submit(self._incidents.handle, event)
                self._collect_finished()
                if on_frame is not None and on_frame(frame, pose, update) is False:
                    break
        finally:
            self._executor.shutdown(wait=True)
            self._collect_finished()

    def _should_estimate(self, frame: Frame, pose: Optional[Pose], last_sample: Optional[float]) -> bool:
        since = None if last_sample is None else frame.timestamp - last_sample
        gated = self._motion_gate is not None and pose is None and self._detector.state is FallState.MONITORING
        if gated:
            # 沒人時每一格都做便宜的畫面相減，有動靜就立刻辨識
            return self._motion_gate.should_estimate(frame.image, frame.timestamp, since)
        interval = self._sample_interval_s if pose is not None else self._idle_interval_s
        return since is None or since >= interval

    def _collect_finished(self) -> None:
        if self._active is None or not self._active.done():
            return
        try:
            self.records.append(self._active.result())
        except Exception:
            logger.exception("事件處理發生未預期錯誤")
        self._active = None
        self._detector.reset()
