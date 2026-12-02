"""躺地偵測（依老師建議）：不偵測跌倒的動作，只看「人是不是躺在地上一段時間」。

每 1～2 秒取一張畫面就夠用，MediaPipe 的運算量比逐格偵測少很多。
判斷只有兩個條件，都放在 LyingConfig：

1. 躺著：軀幹接近水平（與鉛直夾角 >= lying_angle_deg）。只看軀幹角度、不看身體外框比例，
   所以腿伸直坐在地上（軀幹仍直立）不會被當成躺著。
2. 在地上：髖部在地面區域內（由呼叫端依框選的區域判斷；沒有框選時整個畫面都算地面），
   躺在沙發、床上不算。

兩個條件連續成立 lying_seconds 秒就判定。中間短暫看不到人不重新計時，
但超過 lost_reset_s 秒都看不到人就重新計時。
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from .fall_detector import FallState, FallUpdate
from .models import FallEvent, Pose


@dataclass(frozen=True)
class LyingConfig:
    lying_angle_deg: float = 60.0  # 坐著向後靠約 20～45 度，躺著接近 90 度
    lying_seconds: float = 5.0  # 躺在地上多久判定；可用 --lying-seconds 調整，之後要用實拍校正
    lost_reset_s: float = 15.0  # 躺地計時中看不到人超過多久就重新計時


class LyingDetector:
    """介面和 FallDetector 相同：update() 回傳 FallUpdate，事件處理完呼叫 reset()。"""

    def __init__(self, config: LyingConfig = LyingConfig()):
        self.config = config
        # 判定後人通常還躺著，要先看到他不是躺著，才會再次計時，避免重複警報
        self._rearm_needed = False
        self.reset()

    def reset(self) -> None:
        self.state = FallState.MONITORING
        self._lying_since: Optional[float] = None
        self._last_seen = 0.0
        self._occluded = False
        self._position: Optional[tuple[float, float]] = None

    def update(self, pose: Optional[Pose], timestamp: float, on_floor: Optional[bool] = None) -> FallUpdate:
        """on_floor：髖部是否在地面上；None 代表沒有框選區域，整個畫面都算地面。"""
        if self.state is FallState.FALLEN:
            return FallUpdate(self.state, 0.0)

        tracked = pose if pose is not None and pose.torso_reliable else None
        if tracked is None:
            if self._lying_since is not None:
                self._occluded = True  # 被家具擋住很常見，短時間內不取消
                if timestamp - self._last_seen > self.config.lost_reset_s:
                    self._restart()
        elif self.is_lying(tracked) and on_floor is not False:
            self._last_seen = timestamp
            self._position = tracked.hip_mid
            if self._lying_since is None and not self._rearm_needed:
                self._lying_since = timestamp
                self._occluded = False
        else:
            self._rearm_needed = False
            self._restart()

        lying_s = 0.0 if self._lying_since is None else timestamp - self._lying_since
        if self._lying_since is not None and lying_s >= self.config.lying_seconds:
            self.state = FallState.FALLEN
            self._rearm_needed = True
            return FallUpdate(self.state, 0.0, self._build_event(timestamp, lying_s), floor_down_s=lying_s)
        self.state = FallState.CONFIRMING if self._lying_since is not None else FallState.MONITORING
        return FallUpdate(self.state, 0.0, floor_down_s=lying_s)

    def is_lying(self, pose: Pose) -> bool:
        return pose.torso_angle_deg >= self.config.lying_angle_deg

    def _restart(self) -> None:
        self._lying_since = None
        self._occluded = False

    def _build_event(self, timestamp: float, lying_s: float) -> FallEvent:
        return FallEvent(
            timestamp=timestamp,
            wall_time=(datetime.now() - timedelta(seconds=lying_s)).isoformat(timespec="seconds"),
            position_px=self._position,
            peak_descent_speed=0.0,  # 只取樣，不量下降速度
            occluded=self._occluded,
            onset_delay_s=lying_s,
        )
