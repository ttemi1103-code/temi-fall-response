"""躺地偵測（依老師建議）：主要看「人是不是躺在地上一段時間」，快速掉落只是加分。

判斷條件都放在 LyingConfig：

1. 躺著：符合下面任一種就算（lying_cues() 算出各項數值，畫面上會顯示）。
   - angle：軀幹接近水平（與鉛直夾角 >= lying_angle_deg）。
   - flat：身體外框偏寬（寬/高 >= flat_aspect），而且髖部不在身體最下面
     （hip_position <= hip_position_max）。腿伸直坐在地上時外框也很寬，但髖部在最下面，所以不算。
   - short：朝鏡頭方向躺（頭在遠處、腳在近處）時，從鏡頭看身體幾乎是直的，但軀幹被壓短，
     肩寬卻不變，所以「軀幹長度/肩寬 <= short_torso_ratio」且髖部不在最下面就算躺著。
   - ground（老師建議的「身體有多少比例在地上」）：肩、髖、膝、腳踝 8 個關節點中，
     有幾成貼近地面（離身體最低點不超過 ground_height 倍身體尺寸）。
     >= ground_ratio（預設 0.8，8 點中 7 點）就算躺著。坐著時兩個肩膀都離地面很高，所以不算；
     側躺用手肘撐起、只有一邊肩膀抬高時仍算躺著（這種姿勢髖部在最下面，flat 會漏掉）。
     只用已經算好的關節點座標，不會多跑 MediaPipe。
2. 在地上：髖部在地面區域內（由呼叫端依框選的區域判斷；沒有框選時整個畫面都算地面），
   躺在沙發、床上不算。
3. 時間：兩個條件連續成立 lying_seconds 秒（預設 5 秒）就判定。
   如果躺下前 drop_valid_s 秒內看到肩或髖快速往下掉（>= drop_speed 身體尺寸/秒），
   只要 fast_lying_seconds 秒（預設 2 秒）。量速度需要較密的取樣，由 FallMonitorApp
   在畫面有動靜時加快辨識（fast_interval_s）。

可以同時追蹤多個人（MediaPipe num_poses > 1），任何一個人符合條件就判定。
前後兩次辨識用髖部位置配對成同一個人。中間短暫看不到人不重新計時，
但超過 lost_reset_s 秒都看不到就重新計時。
"""
import math
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional, Sequence, Union

from .fall_detector import FallState, FallUpdate
from .models import FallEvent, LEFT_KNEE, LEFT_SHOULDER, MIN_VISIBILITY, RIGHT_KNEE, RIGHT_SHOULDER, TORSO_POINTS, Pose

LEFT_ANKLE, RIGHT_ANKLE = 27, 28
GROUND_POINTS = TORSO_POINTS + (LEFT_KNEE, RIGHT_KNEE, LEFT_ANKLE, RIGHT_ANKLE)


@dataclass(frozen=True)
class LyingConfig:
    lying_angle_deg: float = 60.0  # 坐著向後靠約 20～45 度，躺著接近 90 度
    flat_aspect: float = 1.0  # 身體外框寬/高 >= 這個值算「身體是橫的」
    hip_position_max: float = 0.75  # 髖部在身體外框中由上往下的位置（0 最上、1 最下）；坐在地上約 0.9 以上
    short_torso_ratio: float = 0.9  # 軀幹長度/肩寬 <= 這個值算「軀幹被壓短」（朝鏡頭方向躺）；站著約 1.3～1.5
    ground_ratio: float = 0.8  # 肩髖膝踝貼近地面的比例 >= 這個值算躺著；站著約 0.5、坐著約 0.75
    ground_height: float = 0.6  # 離身體最低點不超過幾倍身體尺寸算「貼近地面」；坐著時肩膀約 1 倍
    ground_min_joints: int = 6  # 肩髖膝踝至少看得到幾個點才計算比例
    lying_seconds: float = 5.0  # 躺在地上多久判定；可用 --lying-seconds 調整，之後要用實拍校正
    lost_reset_s: float = 15.0  # 躺地計時中看不到人超過多久就重新計時
    drop_speed: float = 1.5  # 肩或髖往下掉多快算快速掉落（身體尺寸/秒）
    drop_window_s: float = 1.0  # 用最近幾秒內的位置算掉落速度
    drop_valid_s: float = 3.0  # 快速掉落後幾秒內開始躺地，才縮短判定時間
    fast_lying_seconds: float = 2.0  # 有快速掉落時，躺地幾秒就判定
    moving_speed: float = 0.5  # 身體移動超過多快（身體尺寸/秒）算在動，FallMonitorApp 會加快辨識
    match_distance: float = 3.0  # 前後兩次髖部距離不超過幾倍身體尺寸，算同一個人


@dataclass(frozen=True)
class LyingCues:
    """畫面上顯示的數值，方便現場調門檻。"""

    angle_deg: float
    aspect: float
    hip_position: float  # 0 最上、1 最下；腿看不到時不採用
    torso_ratio: float  # 軀幹長度/肩寬
    legs_visible: bool
    reason: str  # "angle"、"flat"、"short"、"ground"，不是躺著時為 ""
    ground_ratio: Optional[float] = None  # 肩髖膝踝貼近地面的比例；看得到的點太少時為 None

    @property
    def lying(self) -> bool:
        return bool(self.reason)


@dataclass(frozen=True)
class PersonStatus:
    """每個人目前的判斷結果，放在 FallUpdate.people 給畫面顯示。"""

    pose: Pose
    cues: LyingCues
    on_floor: Optional[bool]
    drop_speed: float  # 目前的掉落速度（身體尺寸/秒）
    fast_drop: bool  # 這次躺地前有快速掉落，判定時間縮短
    lying_s: float  # 已躺地幾秒（0 代表沒有在計時）
    required_s: float  # 要躺地幾秒才判定


def shoulder_width(pose: Pose) -> float:
    left, right = pose.landmarks[LEFT_SHOULDER], pose.landmarks[RIGHT_SHOULDER]
    return math.hypot(left.x - right.x, left.y - right.y)


def body_scale(pose: Pose) -> float:
    """身體尺寸（像素）：朝鏡頭方向躺時軀幹會被壓短，但肩寬不變，所以取較大者。"""
    return max(pose.torso_length, shoulder_width(pose), 1.0)


def hip_position(pose: Pose) -> float:
    """髖部在可見關節點外框中由上往下的位置：站著、躺著約在中間，坐在地上在最下面。"""
    ys = [lm.y for lm in pose.landmarks if lm.visibility >= MIN_VISIBILITY]
    top, bottom = min(ys), max(ys)
    return (pose.hip_mid[1] - top) / max(bottom - top, 1.0)


def ground_ratio(pose: Pose, config: "LyingConfig") -> Optional[float]:
    """肩、髖、膝、腳踝中有幾成貼近地面（老師建議的「身體跌落在地上的比例」）。

    鏡頭看不出真正的離地高度，所以用畫面上身體最低的關節點當地面，
    離它不超過 ground_height 倍身體尺寸的點算貼近地面。身體尺寸用 body_scale()，
    不受遠近影響。看得到的點少於 ground_min_joints 時回傳 None（不採用）。
    """
    ys = [pose.landmarks[i].y for i in GROUND_POINTS if pose.visible(i)]
    if len(ys) < config.ground_min_joints:
        return None
    ground = max(ys)  # 畫面 y 往下增加，最大的就是最低點
    limit = config.ground_height * body_scale(pose)
    return sum(1 for y in ys if ground - y <= limit) / len(ys)


def lying_cues(pose: Pose, config: "LyingConfig") -> LyingCues:
    angle = pose.torso_angle_deg
    aspect = pose.aspect_ratio
    hips = hip_position(pose)
    width = shoulder_width(pose)
    ratio = pose.torso_length / max(width, 1.0)
    legs = pose.legs_visible
    hips_not_lowest = legs and hips <= config.hip_position_max
    ground = ground_ratio(pose, config)
    if angle >= config.lying_angle_deg:
        reason = "angle"
    elif hips_not_lowest and aspect >= config.flat_aspect:
        reason = "flat"
    elif hips_not_lowest and ratio <= config.short_torso_ratio and angle < 120:
        reason = "short"
    elif ground is not None and ground >= config.ground_ratio:
        reason = "ground"
    else:
        reason = ""
    return LyingCues(angle, aspect, hips, ratio, legs, reason, ground)


@dataclass
class _Track:
    """同一個人在前後幾次辨識的狀態。"""

    position: tuple[float, float]
    scale: float
    last_seen: float
    rearm_needed: bool = False
    lying_since: Optional[float] = None
    occluded: bool = False
    last_drop: Optional[float] = None
    last_move: Optional[float] = None
    peak_drop: float = 0.0
    history: deque = field(default_factory=deque)  # (時間, 髖部 y, 肩膀 y, 身體尺寸, 髖部位置)
    status: Optional[PersonStatus] = None

    def restart(self) -> None:
        self.lying_since = None
        self.occluded = False


OnFloor = Union[None, bool, Sequence[Optional[bool]]]


class LyingDetector:
    """介面和 FallDetector 相同：update() 回傳 FallUpdate，事件處理完呼叫 reset()。

    update_poses() 可一次傳入多個人；FallUpdate.people 是每個人的判斷結果。
    """

    def __init__(self, config: LyingConfig = LyingConfig()):
        self.config = config
        self._tracks: list[_Track] = []
        # 判定後人通常還躺著，要先看到他不是躺著，才會再次計時，避免重複警報；reset() 不會清掉
        self._alerted: list[tuple[float, float, float]] = []  # (x, y, 身體尺寸)
        self.reset()

    def reset(self) -> None:
        self.state = FallState.MONITORING
        for track in self._tracks:
            track.restart()
            track.last_drop = None
            track.peak_drop = 0.0

    def update(self, pose: Optional[Pose], timestamp: float, on_floor: Optional[bool] = None) -> FallUpdate:
        """on_floor：髖部是否在地面上；None 代表沒有框選區域，整個畫面都算地面。"""
        return self.update_poses([] if pose is None else [pose], timestamp, on_floor)

    def update_poses(self, poses: Sequence[Pose], timestamp: float, on_floor: OnFloor = None) -> FallUpdate:
        """on_floor 可以是 None、一個布林值（所有人都一樣），或每個人各一個值。"""
        if self.state is FallState.FALLEN:
            return FallUpdate(self.state, 0.0)

        if on_floor is None or isinstance(on_floor, bool):
            floors = [on_floor] * len(poses)
        else:
            floors = list(on_floor)
        people = [(pose, floor) for pose, floor in zip(poses, floors) if pose is not None and pose.torso_reliable]

        seen = set()
        for track, (pose, floor) in self._match(people):
            self._observe(track, pose, floor, timestamp)
            seen.add(id(track))
        for track in self._tracks:
            if id(track) not in seen:
                self._missing(track, timestamp)
        self._tracks = [t for t in self._tracks if timestamp - t.last_seen <= self.config.lost_reset_s]

        ready = [t for t in self._tracks if t.lying_since is not None and self._lying_s(t, timestamp) >= self._required_s(t)]
        statuses = tuple(t.status for t in self._tracks if t.status is not None and t.last_seen == timestamp)
        floor_down = max((self._lying_s(t, timestamp) for t in self._tracks), default=0.0)
        drop = max((s.drop_speed for s in statuses), default=0.0)
        if ready:
            track = max(ready, key=lambda t: self._lying_s(t, timestamp))
            lying_s = self._lying_s(track, timestamp)
            self.state = FallState.FALLEN
            track.rearm_needed = True
            self._alerted.append((*track.position, track.scale))
            event = self._build_event(track, timestamp, lying_s)
            return FallUpdate(self.state, drop, event, floor_down_s=lying_s, people=statuses)
        counting = any(t.lying_since is not None for t in self._tracks)
        self.state = FallState.CONFIRMING if counting else FallState.MONITORING
        return FallUpdate(self.state, drop, floor_down_s=floor_down, people=statuses)

    def wants_fast_sampling(self, timestamp: float) -> bool:
        """有人在動，或快速掉落後正在躺地計時：FallMonitorApp 會改用較短的取樣間隔。"""
        hold = self.config.drop_valid_s
        for track in self._tracks:
            if track.last_move is not None and timestamp - track.last_move <= hold:
                return True
            if self._fast(track):
                return True
        return False

    def is_lying(self, pose: Pose) -> bool:
        return lying_cues(pose, self.config).lying

    def _match(self, people):
        """貪婪配對：距離最近的先配，超過 match_distance 倍身體尺寸就當成新的人。"""
        pairs = []
        for ti, track in enumerate(self._tracks):
            for pi, (pose, _) in enumerate(people):
                x, y = pose.hip_mid
                distance = math.hypot(x - track.position[0], y - track.position[1])
                limit = self.config.match_distance * max(track.scale, body_scale(pose))
                if distance <= limit:
                    pairs.append((distance, ti, pi))
        used_tracks, used_people, result = set(), set(), []
        for _, ti, pi in sorted(pairs):
            if ti in used_tracks or pi in used_people:
                continue
            used_tracks.add(ti)
            used_people.add(pi)
            result.append((self._tracks[ti], people[pi]))
        for pi, person in enumerate(people):
            if pi not in used_people:
                pose = person[0]
                track = _Track(pose.hip_mid, body_scale(pose), last_seen=float("-inf"))
                track.rearm_needed = self._near_alerted(pose)
                self._tracks.append(track)
                result.append((track, person))
        return result

    def _near_alerted(self, pose: Pose) -> bool:
        x, y = pose.hip_mid
        return any(
            math.hypot(x - ax, y - ay) <= self.config.match_distance * max(scale, body_scale(pose))
            for ax, ay, scale in self._alerted
        )

    def _observe(self, track: _Track, pose: Pose, floor: Optional[bool], timestamp: float) -> None:
        config = self.config
        cues = lying_cues(pose, config)
        scale = body_scale(pose)
        hip_y, shoulder_y = pose.hip_mid[1], pose.shoulder_mid[1]
        speed, moved = self._speeds(track, timestamp, pose, scale)
        track.history.append((timestamp, hip_y, shoulder_y, scale, pose.hip_mid))
        while track.history and timestamp - track.history[0][0] > config.drop_valid_s:
            track.history.popleft()
        if speed >= config.drop_speed:
            track.last_drop = timestamp
            track.peak_drop = max(track.peak_drop, speed)
        if moved >= config.moving_speed:
            track.last_move = timestamp
        track.last_seen = timestamp
        track.position = pose.hip_mid
        track.scale = scale

        lying = cues.lying and floor is not False
        if lying:
            if track.lying_since is None and not track.rearm_needed:
                track.lying_since = timestamp
                track.occluded = False
        else:
            track.rearm_needed = False
            self._forget_alerted_near(pose)
            track.restart()
        track.status = PersonStatus(
            pose=pose,
            cues=cues,
            on_floor=floor,
            drop_speed=speed,
            fast_drop=self._fast(track),
            lying_s=self._lying_s(track, timestamp),
            required_s=self._required_s(track),
        )

    def _speeds(self, track: _Track, timestamp: float, pose: Pose, scale: float) -> tuple[float, float]:
        """回傳 (往下掉的速度, 移動速度)，單位是身體尺寸/秒，只用 drop_window_s 內的紀錄。"""
        drop, moved = 0.0, 0.0
        hip_y, shoulder_y = pose.hip_mid[1], pose.shoulder_mid[1]
        for then, old_hip, old_shoulder, old_scale, _ in track.history:
            dt = timestamp - then
            if dt <= 0.1 or dt > self.config.drop_window_s:
                continue
            # 跌倒時軀幹看起來會變短，用站著時較大的尺寸當基準
            reference = max(old_scale, scale)
            drop = max(drop, max(hip_y - old_hip, shoulder_y - old_shoulder) / dt / reference)
        if track.history:
            # 移動速度只和上一次比；取樣慢（每 1.5 秒）時也算得出來，用來決定要不要加快辨識
            then, _, _, old_scale, old_mid = track.history[-1]
            dt = timestamp - then
            if dt > 0:
                distance = math.hypot(pose.hip_mid[0] - old_mid[0], pose.hip_mid[1] - old_mid[1])
                moved = distance / dt / max(old_scale, scale)
        return drop, moved

    def _forget_alerted_near(self, pose: Pose) -> None:
        x, y = pose.hip_mid
        self._alerted = [
            (ax, ay, scale)
            for ax, ay, scale in self._alerted
            if math.hypot(x - ax, y - ay) > self.config.match_distance * max(scale, body_scale(pose))
        ]

    def _missing(self, track: _Track, timestamp: float) -> None:
        if track.lying_since is not None:
            track.occluded = True  # 被家具擋住很常見，短時間內不取消
            if timestamp - track.last_seen > self.config.lost_reset_s:
                track.restart()

    def _fast(self, track: _Track) -> bool:
        if track.lying_since is None or track.last_drop is None:
            return False
        return track.last_drop >= track.lying_since - self.config.drop_valid_s

    def _required_s(self, track: _Track) -> float:
        return self.config.fast_lying_seconds if self._fast(track) else self.config.lying_seconds

    @staticmethod
    def _lying_s(track: _Track, timestamp: float) -> float:
        return 0.0 if track.lying_since is None else timestamp - track.lying_since

    def _build_event(self, track: _Track, timestamp: float, lying_s: float) -> FallEvent:
        return FallEvent(
            timestamp=timestamp,
            wall_time=(datetime.now() - timedelta(seconds=lying_s)).isoformat(timespec="seconds"),
            position_px=track.position,
            peak_descent_speed=track.peak_drop if self._fast(track) else 0.0,
            occluded=track.occluded,
            onset_delay_s=lying_s,
        )
