import unittest

from fall_response.app import FallMonitorApp
from fall_response.fall_detector import FallState
from fall_response.lying_detector import LyingConfig, LyingDetector
from fall_response.models import Frame
from fall_response.zones import Zone

from .helpers import make_pose

STEP = 1.5  # 每 1.5 秒取一張畫面
STANDING = make_pose(hip_y=400, angle_deg=0)
LYING = make_pose(hip_y=650, angle_deg=85)
SITTING_ON_FLOOR = make_pose(hip_y=650, angle_deg=10)  # 腿伸直坐在地上，外框很寬但軀幹直立
LEANING_BACK = make_pose(hip_y=650, angle_deg=40)  # 坐在地上向後靠


class Samples:
    """每 STEP 秒送一張畫面給偵測器。"""

    def __init__(self, detector=None, on_floor=None):
        self.detector = detector or LyingDetector()
        self.on_floor = on_floor
        self.time = 0.0
        self.events = []
        self.updates = []

    def hold(self, seconds: float, pose):
        for _ in range(round(seconds / STEP)):
            update = self.detector.update(pose, self.time, on_floor=self.on_floor)
            self.updates.append(update)
            if update.event is not None:
                self.events.append(update.event)
            self.time += STEP
        return self


class LyingOnFloor(unittest.TestCase):
    def test_lying_on_floor_is_detected_after_lying_seconds(self):
        s = Samples().hold(6.0, STANDING).hold(4.5, LYING)
        self.assertEqual(s.events, [], "還沒到 5 秒")
        s.hold(3.0, LYING)
        self.assertEqual(len(s.events), 1)
        event = s.events[0]
        self.assertGreaterEqual(event.onset_delay_s, 5.0)
        self.assertEqual(event.position_px[1], 650)
        self.assertFalse(event.occluded)

    def test_counting_state_is_shown_while_lying(self):
        s = Samples().hold(3.0, LYING)
        self.assertIs(s.updates[-1].state, FallState.CONFIRMING)
        self.assertGreater(s.updates[-1].floor_down_s, 0)

    def test_slow_collapse_is_detected_too(self):
        """只看躺地，不看下降速度，所以慢慢癱倒也會判定。"""
        s = Samples().hold(3.0, STANDING)
        for angle in (20, 40, 60, 75, 85):
            s.hold(STEP, make_pose(hip_y=650, angle_deg=angle))
        s.hold(12.0, LYING)
        self.assertEqual(len(s.events), 1)

    def test_getting_up_restarts_the_timer(self):
        s = Samples().hold(4.5, LYING).hold(3.0, STANDING).hold(4.5, LYING)
        self.assertEqual(s.events, [])

    def test_brief_occlusion_keeps_the_timer_and_marks_event(self):
        s = Samples().hold(4.5, LYING).hold(4.5, None).hold(3.0, LYING)
        self.assertEqual(len(s.events), 1)
        self.assertTrue(s.events[0].occluded)

    def test_long_absence_restarts_the_timer(self):
        detector = LyingDetector(LyingConfig(lying_seconds=10.0, lost_reset_s=5.0))
        s = Samples(detector).hold(3.0, LYING).hold(7.5, None)
        self.assertEqual(s.events, [], "看不到人超過 lost_reset_s，計時已取消")
        s.hold(7.5, LYING)
        self.assertEqual(s.events, [], "回來後要重新計時")
        s.hold(4.5, LYING)
        self.assertEqual(len(s.events), 1)

    def test_lying_then_hidden_still_alerts(self):
        """躺在地上後被家具擋住，短時間內仍繼續計時。"""
        s = Samples().hold(4.5, LYING).hold(7.5, None)
        self.assertEqual(len(s.events), 1)
        self.assertTrue(s.events[0].occluded)

    def test_no_repeated_alarm_while_still_lying_after_reset(self):
        s = Samples().hold(12.0, LYING)
        self.assertEqual(len(s.events), 1)
        s.detector.reset()
        s.hold(60.0, LYING)
        self.assertEqual(len(s.events), 1, "事件處理完人還躺著，不應重複警報")
        s.hold(3.0, STANDING).hold(12.0, LYING)
        self.assertEqual(len(s.events), 2, "起身後再躺下要能再次判定")

    def test_threshold_comes_from_config(self):
        s = Samples(LyingDetector(LyingConfig(lying_seconds=8.0))).hold(7.5, LYING)
        self.assertEqual(s.events, [], "預設 5 秒，但這裡設成 8 秒")
        s.hold(3.0, LYING)
        self.assertEqual(len(s.events), 1)


class NotLyingOnFloor(unittest.TestCase):
    def test_sitting_on_floor_with_legs_out_is_not_a_fall(self):
        self.assertGreater(SITTING_ON_FLOOR.aspect_ratio, 0.0)
        s = Samples().hold(60.0, SITTING_ON_FLOOR)
        self.assertEqual(s.events, [])

    def test_sitting_and_leaning_back_is_not_a_fall(self):
        s = Samples().hold(60.0, LEANING_BACK)
        self.assertEqual(s.events, [])

    def test_lying_on_sofa_is_not_a_fall(self):
        s = Samples(on_floor=False).hold(60.0, LYING)
        self.assertEqual(s.events, [])

    def test_standing_and_nobody_in_view(self):
        s = Samples().hold(30.0, STANDING).hold(30.0, None)
        self.assertEqual(s.events, [])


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


class Sampling(unittest.TestCase):
    """依老師建議每 1～2 秒才辨識一次關節點，減少 MediaPipe 運算量。"""

    def frames(self, seconds: float, fps: int = 15):
        return [Frame(None, i / fps, i) for i in range(int(seconds * fps))]

    def test_pose_is_estimated_only_every_interval(self):
        estimator = FakeEstimator(lambda t: STANDING)
        app = FallMonitorApp(estimator, LyingDetector(), FakeIncidents(), sample_interval_s=1.5)
        shown = []
        app.run(self.frames(15.0), lambda frame, pose, update: shown.append(pose) or True)
        self.assertEqual(len(estimator.calls), 10, "15 秒內只辨識 10 次")
        self.assertEqual(len(shown), 225, "每一格畫面仍會顯示")
        self.assertTrue(all(pose is STANDING for pose in shown))

    def test_slower_sampling_when_nobody_is_seen(self):
        estimator = FakeEstimator(lambda t: None)
        app = FallMonitorApp(estimator, LyingDetector(), FakeIncidents(), sample_interval_s=1.5, idle_interval_s=3.0)
        app.run(self.frames(15.0))
        self.assertEqual(len(estimator.calls), 5)

    def test_lying_person_triggers_one_incident_with_frame_size(self):
        class Image:
            shape = (720, 1280, 3)

        frames = [Frame(Image(), i / 15, i) for i in range(15 * 30)]
        estimator = FakeEstimator(lambda t: STANDING if t < 5 else LYING)
        incidents = FakeIncidents()
        app = FallMonitorApp(estimator, LyingDetector(), incidents, sample_interval_s=1.5)
        app.run(frames)
        self.assertEqual(len(incidents.events), 1)
        self.assertEqual(incidents.events[0].frame_size, (1280, 720))

    def test_lying_outside_floor_zones_is_ignored(self):
        bed = Zone("床", "", (0.0, 0.0, 1.0, 1.0), floor=False)

        class Image:
            shape = (720, 1280, 3)

        frames = [Frame(Image(), i / 15, i) for i in range(15 * 30)]
        incidents = FakeIncidents()
        app = FallMonitorApp(
            FakeEstimator(lambda t: LYING), LyingDetector(), incidents, floor_zones=[bed], sample_interval_s=1.5
        )
        app.run(frames)
        self.assertEqual(incidents.events, [])


class CommandLine(unittest.TestCase):
    def args(self, *argv):
        import sys
        from unittest import mock

        from fall_response.main import parse_args

        with mock.patch.object(sys, "argv", ["main", *argv]):
            return parse_args()

    def test_lying_detector_is_default_with_sampling(self):
        from fall_response.main import build_detector

        detector, interval, idle = build_detector(self.args())
        self.assertIsInstance(detector, LyingDetector)
        self.assertEqual((interval, idle), (1.5, 3.0))
        self.assertEqual(detector.config.lying_seconds, 5.0)

    def test_lying_seconds_can_be_set_from_command_line(self):
        from fall_response.main import build_detector

        detector, _, _ = build_detector(self.args("--lying-seconds", "8"))
        self.assertEqual(detector.config.lying_seconds, 8.0)

    def test_motion_gate_is_default_only_for_lying(self):
        from fall_response.main import build_motion_gate
        from fall_response.motion_gate import MotionGate

        self.assertIsInstance(build_motion_gate(self.args(), 3.0), MotionGate)
        self.assertIsNone(build_motion_gate(self.args("--no-motion-gate"), 3.0))
        self.assertIsNone(build_motion_gate(self.args("--detector", "motion"), None))

    def test_motion_detector_still_processes_every_frame(self):
        from fall_response.fall_detector import FallDetector
        from fall_response.main import build_detector

        detector, interval, _ = build_detector(self.args("--detector", "motion"))
        self.assertIsInstance(detector, FallDetector)
        self.assertEqual(interval, 0.0)

    def test_screen_shows_lying_thresholds_from_config(self):
        from fall_response.fall_detector import FallUpdate
        from fall_response.main import monitor_lines

        detector = LyingDetector(LyingConfig(lying_angle_deg=65, lying_seconds=12))
        lines = monitor_lines(LYING, FallUpdate(FallState.CONFIRMING, 0.0, floor_down_s=4.0), detector)
        self.assertIn("angle: 85 (lying >= 65)", lines)
        self.assertIn("on floor: 4s (fall >= 12)", lines)


if __name__ == "__main__":
    unittest.main()
