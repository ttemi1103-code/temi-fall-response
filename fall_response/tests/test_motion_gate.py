import unittest

import numpy as np

from fall_response.app import FallMonitorApp
from fall_response.lying_detector import LyingDetector
from fall_response.models import Frame
from fall_response.motion_gate import MotionConfig, MotionGate

from .helpers import make_pose

LYING = make_pose(hip_y=650, angle_deg=85)
FPS = 15
EMPTY_ROOM = np.full((480, 640, 3), 100, dtype=np.uint8)


def with_person(x: int) -> np.ndarray:
    image = EMPTY_ROOM.copy()
    image[100:400, x : x + 80] = 220  # 一塊亮色區域代表人
    return image


class FakeEstimator:
    def __init__(self, pose_at):
        self.pose_at = pose_at
        self.calls = []

    def estimate(self, frame):
        self.calls.append(frame.timestamp)
        return self.pose_at(frame.timestamp)


class FakeIncidents:
    def __init__(self):
        self.events = []

    def handle(self, event):
        self.events.append(event)
        return event


def frames(seconds: float, image_at):
    return [Frame(image_at(i / FPS), i / FPS, i) for i in range(int(seconds * FPS))]


class Gate(unittest.TestCase):
    def test_still_empty_room_only_checks_every_max_idle(self):
        gate = MotionGate(MotionConfig(max_idle_s=30.0), idle_interval_s=3.0)
        last = None
        estimated = []
        for frame in frames(90.0, lambda t: EMPTY_ROOM):
            since = None if last is None else frame.timestamp - last
            if gate.should_estimate(frame.image, frame.timestamp, since):
                last = frame.timestamp
                estimated.append(frame.timestamp)
        # 開機第一張畫面沒有參考畫面算有動靜，之後 15 秒內每 3 秒一次，再來每 30 秒一次
        self.assertLess(len(estimated), 12)
        self.assertEqual(estimated[0], 0.0)

    def test_person_walking_in_wakes_up_immediately(self):
        gate = MotionGate()
        gate.should_estimate(EMPTY_ROOM, 0.0, None)
        self.assertFalse(gate.should_estimate(EMPTY_ROOM, 1.0, 1.0))
        self.assertTrue(gate.should_estimate(with_person(100), 1.1, 1.1))

    def test_small_noise_is_not_motion(self):
        gate = MotionGate()
        gate.should_estimate(EMPTY_ROOM, 0.0, None)
        noisy = EMPTY_ROOM.copy()
        noisy[::7, ::7] += 10  # 鏡頭雜訊：差異小於 pixel_threshold
        self.assertFalse(gate.should_estimate(noisy, 1.0, 1.0))

    def test_non_image_frames_always_estimate(self):
        self.assertTrue(MotionGate().should_estimate(None, 0.0, 5.0))


class WithApp(unittest.TestCase):
    def test_empty_room_skips_most_mediapipe_runs(self):
        estimator = FakeEstimator(lambda t: None)
        gate = MotionGate(idle_interval_s=3.0)
        app = FallMonitorApp(
            estimator, LyingDetector(), FakeIncidents(), sample_interval_s=1.5, idle_interval_s=3.0, motion_gate=gate
        )
        app.run(frames(120.0, lambda t: EMPTY_ROOM))
        ungated = FakeEstimator(lambda t: None)
        FallMonitorApp(ungated, LyingDetector(), FakeIncidents(), sample_interval_s=1.5, idle_interval_s=3.0).run(
            frames(120.0, lambda t: EMPTY_ROOM)
        )
        self.assertLess(len(estimator.calls), len(ungated.calls) / 3)

    def test_person_who_walks_in_and_lies_down_is_still_detected(self):
        def image_at(t):
            if t < 20:
                return EMPTY_ROOM
            if t < 25:
                return with_person(int(100 + (t - 20) * 60))  # 走進來
            return with_person(400)  # 躺著不動

        estimator = FakeEstimator(lambda t: LYING if t >= 20 else None)
        incidents = FakeIncidents()
        app = FallMonitorApp(
            estimator,
            LyingDetector(),
            incidents,
            sample_interval_s=1.5,
            idle_interval_s=3.0,
            motion_gate=MotionGate(idle_interval_s=3.0),
        )
        app.run(frames(40.0, image_at))
        self.assertEqual(len(incidents.events), 1)
        self.assertLess(incidents.events[0].timestamp, 28.0, "走進來就開始辨識，約 5 秒後判定")
        self.assertTrue(any(20 <= t < 21 for t in estimator.calls), "有動靜就立刻辨識，不等到 max_idle_s")


if __name__ == "__main__":
    unittest.main()
