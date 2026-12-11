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
# 以下用較接近真人的肩寬（約軀幹長度的 0.7 倍）
SHOULDERS = 0.35
# 頭朝遠處、腳朝鏡頭躺：從鏡頭看身體幾乎是直的，但沿身體方向被壓短，肩寬不變
TOWARD_CAMERA = make_pose(hip_y=650, angle_deg=0, foreshorten=0.45, shoulder_half=SHOULDERS)
TOWARD_CAMERA_TILTED = make_pose(hip_y=650, angle_deg=38, foreshorten=0.6, shoulder_half=SHOULDERS)
SIT_LEGS_OUT = make_pose(hip_y=650, angle_deg=10, legs_angle_deg=90, shoulder_half=SHOULDERS)
SIT_LEAN_BACK_LEGS_OUT = make_pose(hip_y=650, angle_deg=-40, legs_angle_deg=90, shoulder_half=SHOULDERS)
SIT_CROSS_LEGGED = make_pose(hip_y=650, angle_deg=5, legs_angle_deg=80, shoulder_half=SHOULDERS)
STANDING_REAL = make_pose(hip_y=400, angle_deg=0, shoulder_half=SHOULDERS)
STANDING_FAR = make_pose(hip_y=400, hip_x=1100, angle_deg=0, shoulder_half=SHOULDERS)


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


class LyingShapes(unittest.TestCase):
    """不只看軀幹角度：朝鏡頭方向躺時角度很小，要靠身形判斷。"""

    def test_lying_toward_camera_is_detected(self):
        self.assertLess(TOWARD_CAMERA.torso_angle_deg, 60)
        s = Samples().hold(7.5, TOWARD_CAMERA)
        self.assertEqual(len(s.events), 1)

    def test_tilted_toward_camera_like_the_lab_test_is_detected(self):
        """實測時朝鏡頭斜躺，軀幹角度只有 38 度。"""
        self.assertAlmostEqual(TOWARD_CAMERA_TILTED.torso_angle_deg, 38, delta=1)
        s = Samples().hold(7.5, TOWARD_CAMERA_TILTED)
        self.assertEqual(len(s.events), 1)

    def test_flat_body_with_hips_in_the_middle_is_lying(self):
        from fall_response.lying_detector import lying_cues

        # 斜躺 50 度、膝蓋微彎：角度不到 60 度，但身體是橫的，髖部在中間
        pose = make_pose(hip_y=650, angle_deg=50, legs_angle_deg=70, shoulder_half=SHOULDERS)
        cues = lying_cues(pose, LyingConfig())
        self.assertEqual(cues.reason, "flat")

    def test_standing_is_not_lying(self):
        self.assertFalse(LyingDetector().is_lying(STANDING_REAL))

    def test_sitting_with_legs_out_is_not_lying(self):
        """外框很寬，但髖部在身體最下面。"""
        for pose in (SIT_LEGS_OUT, SIT_LEAN_BACK_LEGS_OUT, SIT_CROSS_LEGGED):
            self.assertGreater(pose.aspect_ratio, 0.95)
            s = Samples().hold(30.0, pose)
            self.assertEqual(s.events, [])

    def test_toward_camera_on_sofa_is_not_a_fall(self):
        s = Samples(on_floor=False).hold(30.0, TOWARD_CAMERA)
        self.assertEqual(s.events, [])


# 側躺、用手肘撐起上半身：只有一邊肩膀抬高，腿往旁邊伸，髖部在身體最下面
PROPPED_ON_SIDE = make_pose(hip_y=650, angle_deg=50, legs_angle_deg=90, shoulder_half=SHOULDERS)


class BodyOnGround(unittest.TestCase):
    """老師建議的判斷：肩髖膝踝有多少比例貼近地面。"""

    def ratio(self, pose, config=LyingConfig()):
        from fall_response.lying_detector import ground_ratio

        return ground_ratio(pose, config)

    def test_standing_has_only_legs_near_the_ground(self):
        self.assertEqual(self.ratio(STANDING_REAL), 0.5)

    def test_sitting_on_floor_keeps_both_shoulders_up(self):
        for pose in (SIT_LEGS_OUT, SIT_LEAN_BACK_LEGS_OUT, SIT_CROSS_LEGGED):
            self.assertEqual(self.ratio(pose), 0.75)
            self.assertFalse(LyingDetector().is_lying(pose))

    def test_lying_flat_is_all_on_the_ground(self):
        self.assertEqual(self.ratio(LYING), 1.0)

    def test_propped_on_side_is_caught_by_ground_ratio(self):
        """角度不到 60 度、髖部在最下面，原本三種判斷都不算躺著。"""
        from fall_response.lying_detector import lying_cues

        self.assertLess(PROPPED_ON_SIDE.torso_angle_deg, 60)
        cues = lying_cues(PROPPED_ON_SIDE, LyingConfig())
        self.assertEqual(cues.reason, "ground")
        self.assertEqual(cues.ground_ratio, 0.875)
        s = Samples().hold(7.5, PROPPED_ON_SIDE)
        self.assertEqual(len(s.events), 1)

    def test_propped_on_side_on_sofa_is_not_a_fall(self):
        s = Samples(on_floor=False).hold(30.0, PROPPED_ON_SIDE)
        self.assertEqual(s.events, [])

    def test_too_few_visible_joints_are_not_used(self):
        from dataclasses import replace

        from fall_response.lying_detector import GROUND_POINTS

        hidden = list(PROPPED_ON_SIDE.landmarks)
        for index in GROUND_POINTS[4:7]:  # 膝蓋、一邊腳踝被擋住
            hidden[index] = replace(hidden[index], visibility=0.0)
        pose = replace(PROPPED_ON_SIDE, landmarks=tuple(hidden))
        self.assertIsNone(self.ratio(pose))

    def test_thresholds_come_from_config(self):
        self.assertEqual(self.ratio(SIT_LEGS_OUT, LyingConfig(ground_height=1.2)), 1.0)
        detector = LyingDetector(LyingConfig(ground_ratio=0.9))
        self.assertFalse(detector.is_lying(PROPPED_ON_SIDE))

    def test_command_line_flag(self):
        from fall_response.main import lying_config

        args = CommandLine.args(None, "--ground-ratio", "0.7")
        self.assertEqual(lying_config(args).ground_ratio, 0.7)


FAST = 0.2  # 有動靜時每 0.2 秒辨識一次


def fall_sequence(detector, drop_seconds=0.6, then=LYING, lying_for=6.0, on_floor=None):
    """站 2 秒 → drop_seconds 秒內倒下 → 躺 lying_for 秒；回傳 (事件, 開始躺地的時間)。"""
    t, events = 0.0, []

    def step(pose):
        nonlocal t
        update = detector.update(pose, t, on_floor=on_floor)
        if update.event is not None:
            events.append(update.event)
        t += FAST

    for _ in range(10):
        step(STANDING)
    n = max(1, round(drop_seconds / FAST))
    for i in range(1, n + 1):
        step(make_pose(hip_y=400 + 250 * i / n, angle_deg=85 * i / n))
    start = t
    for _ in range(round(lying_for / FAST)):
        step(then)
    return events, start


class FastDrop(unittest.TestCase):
    def test_fast_drop_then_lying_triggers_in_about_two_seconds(self):
        events, start = fall_sequence(LyingDetector())
        self.assertEqual(len(events), 1)
        self.assertLess(events[0].timestamp - start, 2.5)
        self.assertGreaterEqual(events[0].peak_descent_speed, 1.5)

    def test_slow_lying_down_still_needs_lying_seconds(self):
        events, start = fall_sequence(LyingDetector(), drop_seconds=6.0)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].peak_descent_speed, 0.0)
        self.assertGreaterEqual(events[0].onset_delay_s, 5.0)

    def test_fast_sit_down_is_not_a_fall(self):
        events, _ = fall_sequence(LyingDetector(), then=SITTING_ON_FLOOR, lying_for=30.0)
        self.assertEqual(events, [])

    def test_fast_drop_onto_sofa_is_not_a_fall(self):
        events, _ = fall_sequence(LyingDetector(), on_floor=False, lying_for=30.0)
        self.assertEqual(events, [])

    def test_fast_lying_seconds_comes_from_config(self):
        events, start = fall_sequence(LyingDetector(LyingConfig(fast_lying_seconds=4.0)))
        self.assertGreater(events[0].timestamp - start, 3.0)

    def test_moving_person_asks_for_fast_sampling(self):
        detector = LyingDetector()
        detector.update(make_pose(hip_x=300), 0.0)
        self.assertFalse(detector.wants_fast_sampling(0.0))
        detector.update(make_pose(hip_x=400), 1.5)  # 1.5 秒走了一個軀幹長度
        self.assertTrue(detector.wants_fast_sampling(1.5))
        detector.update(make_pose(hip_x=400), 3.0)
        self.assertFalse(detector.wants_fast_sampling(6.0), "停下來幾秒後恢復一般間隔")


class MultiplePeople(unittest.TestCase):
    def test_person_lying_on_floor_triggers_even_with_someone_on_sofa(self):
        detector = LyingDetector()
        on_sofa = make_pose(hip_y=650, hip_x=1100, angle_deg=85)
        on_floor = make_pose(hip_y=650, hip_x=300, angle_deg=85)
        events = []
        for i in range(5):
            update = detector.update_poses([on_sofa, on_floor], i * STEP, [False, True])
            events += [update.event] if update.event else []
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].position_px[0], 300)

    def test_order_from_mediapipe_does_not_matter(self):
        detector = LyingDetector()
        events = []
        for i in range(6):
            poses = [STANDING_FAR, LYING] if i % 2 else [LYING, STANDING_FAR]
            update = detector.update_poses(poses, i * STEP)
            events += [update.event] if update.event else []
        self.assertEqual(len(events), 1)

    def test_someone_standing_elsewhere_does_not_reset_the_timer(self):
        detector = LyingDetector()
        update = None
        for i in range(5):
            poses = [LYING] if i % 2 else [LYING, STANDING_FAR]
            update = detector.update_poses(poses, i * STEP)
            if update.event:
                break
        self.assertIsNotNone(update.event)

    def test_people_are_reported_for_display(self):
        update = LyingDetector().update_poses([LYING, STANDING_FAR], 0.0)
        self.assertEqual(len(update.people), 2)
        self.assertEqual([p.cues.lying for p in update.people], [True, False])

    def test_no_repeated_alarm_for_same_person_with_others_around(self):
        detector = LyingDetector()
        events = []
        t = 0.0
        for _ in range(5):
            update = detector.update_poses([LYING, STANDING_FAR], t)
            events += [update.event] if update.event else []
            t += STEP
        detector.reset()
        for _ in range(20):
            update = detector.update_poses([LYING, STANDING_FAR], t)
            events += [update.event] if update.event else []
            t += STEP
        self.assertEqual(len(events), 1)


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


class FakeMultiEstimator(FakeEstimator):
    def estimate_all(self, frame):
        self.calls.append(frame.timestamp)
        return self.pose_at(frame.timestamp)


class MultiAndFastSampling(unittest.TestCase):
    def test_app_checks_everyone_in_view(self):
        class Image:
            shape = (720, 1280, 3)

        frames = [Frame(Image(), i / 15, i) for i in range(15 * 20)]
        estimator = FakeMultiEstimator(lambda t: [STANDING_FAR, LYING])
        incidents = FakeIncidents()
        shown = []
        app = FallMonitorApp(estimator, LyingDetector(), incidents, sample_interval_s=1.5)
        app.run(frames, lambda frame, pose, update: shown.append(pose) or True)
        self.assertEqual(len(incidents.events), 1)
        self.assertIs(shown[-1], LYING, "畫面文字顯示躺著的人")

    def test_samples_faster_while_someone_moves(self):
        def walking(t):
            return make_pose(hip_x=100 + 100 * t) if t < 10 else make_pose(hip_x=1100)

        estimator = FakeEstimator(walking)
        app = FallMonitorApp(estimator, LyingDetector(), FakeIncidents(), sample_interval_s=1.5, fast_interval_s=0.2)
        app.run([Frame(None, i / 15, i) for i in range(15 * 30)])
        moving = [t for t in estimator.calls if t < 10]
        still = [t for t in estimator.calls if t >= 15]
        self.assertGreater(len(moving), 30, "走動時每秒辨識好幾次")
        self.assertLessEqual(len(still), 11, "停下來後回到每 1.5 秒一次")

    def test_fast_fall_is_detected_in_about_two_seconds_through_the_app(self):
        def pose_at(t):
            if t < 2.0:
                return make_pose(hip_x=100 + 100 * t)  # 走路
            if t < 2.6:
                k = (t - 2.0) / 0.6
                return make_pose(hip_y=400 + 250 * k, angle_deg=85 * k)
            return make_pose(hip_y=650, hip_x=300, angle_deg=85)

        incidents = FakeIncidents()
        app = FallMonitorApp(
            FakeEstimator(pose_at), LyingDetector(), incidents, sample_interval_s=1.5, fast_interval_s=0.2
        )
        app.run([Frame(None, i / 15, i) for i in range(15 * 15)])
        self.assertEqual(len(incidents.events), 1)
        self.assertLess(incidents.events[0].timestamp, 5.5, "倒下約 2 秒後判定，不用等 5 秒")

    def test_frame_motion_wakes_fast_sampling(self):
        import numpy as np

        from fall_response.motion_gate import MotionGate

        still = np.full((48, 64, 3), 100, dtype=np.uint8)
        moving = still.copy()
        moving[10:40, 10:30] = 220
        images = [moving if (i // 3) % 2 and i < 150 else still for i in range(15 * 20)]
        frames = [Frame(images[i], i / 15, i) for i in range(len(images))]
        estimator = FakeEstimator(lambda t: STANDING)
        app = FallMonitorApp(
            estimator, LyingDetector(), FakeIncidents(), sample_interval_s=1.5,
            motion_gate=MotionGate(), fast_interval_s=0.2,
        )
        app.run(frames)
        busy = [t for t in estimator.calls if t < 10]
        quiet = [t for t in estimator.calls if t >= 13]
        self.assertGreater(len(busy), 30)
        self.assertLessEqual(len(quiet), 5)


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

    def test_lying_thresholds_can_be_set_from_command_line(self):
        from fall_response.main import build_detector

        detector, _, _ = build_detector(
            self.args(
                "--lying-angle", "55", "--flat-aspect", "1.2", "--hip-position", "0.7",
                "--short-torso", "0.8", "--drop-speed", "2", "--fast-lying-seconds", "3",
            )
        )
        config = detector.config
        self.assertEqual(
            (config.lying_angle_deg, config.flat_aspect, config.hip_position_max),
            (55.0, 1.2, 0.7),
        )
        self.assertEqual((config.short_torso_ratio, config.drop_speed, config.fast_lying_seconds), (0.8, 2.0, 3.0))
        self.assertEqual(config.lying_seconds, 5.0, "沒給的門檻維持預設")

    def test_fast_interval_defaults_and_can_be_disabled(self):
        from fall_response.main import build_fast_interval

        self.assertEqual(build_fast_interval(self.args()), 0.2)
        self.assertIsNone(build_fast_interval(self.args("--fast-interval", "0")))
        self.assertIsNone(build_fast_interval(self.args("--detector", "motion")))
        self.assertEqual(self.args().max_people, 3)

    def test_screen_shows_new_values(self):
        from fall_response.main import monitor_lines

        detector = LyingDetector()
        update = detector.update_poses([TOWARD_CAMERA, STANDING_FAR], 0.0)
        lines = monitor_lines(TOWARD_CAMERA, update, detector)
        self.assertIn("people: 2", lines)
        self.assertIn("lying: YES (short)", lines)
        self.assertTrue(any(line.startswith("torso/shoulder: 0.64 (short <= 0.90)") for line in lines))
        self.assertTrue(any(line.startswith("drop: 0.00 (fast >= 1.50)") for line in lines))
        self.assertIn("on ground: 0.50 (ground >= 0.80)", lines)

    def test_screen_shows_lying_thresholds_from_config(self):
        from fall_response.fall_detector import FallUpdate
        from fall_response.main import monitor_lines

        detector = LyingDetector(LyingConfig(lying_angle_deg=65, lying_seconds=12))
        lines = monitor_lines(LYING, FallUpdate(FallState.CONFIRMING, 0.0, floor_down_s=4.0), detector)
        self.assertIn("angle: 85 (lying >= 65)", lines)
        self.assertIn("on floor: 4s (fall >= 12)", lines)


if __name__ == "__main__":
    unittest.main()
