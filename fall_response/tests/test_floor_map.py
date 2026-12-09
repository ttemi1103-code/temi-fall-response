import argparse
import math
import tempfile
import unittest
from pathlib import Path

from fall_response.floor_map import (
    CalibrationPoint,
    FloorMap,
    Homography,
    NearPersonDispatch,
    approach_targets,
    load_floor_map,
    send_to_pixel,
    save_floor_map,
    standoff_target,
)
from fall_response.models import FallEvent
from fall_response.temi_app import TemiAppError


def true_transform(u, v):
    """測試用的已知透視轉換：模擬斜拍的鏡頭，畫面上方（遠處）的一格代表的距離比下方（近處）長。"""
    w = 1.0 + 0.8 * v
    return (4.0 * u - 1.0) / w, 6.0 * (1.2 - v) / w


CORNERS = [(0.1, 0.4), (0.9, 0.4), (0.1, 0.95), (0.9, 0.95)]


def floor_map(points=CORNERS, standoff=1.0, approach=None):
    return FloorMap([CalibrationPoint(p, true_transform(*p)) for p in points], standoff, approach)


def event_at(u, v, frame_size=(1000, 800)):
    position = None if u is None else (u * frame_size[0], v * frame_size[1])
    return FallEvent(1.0, "2026-11-18T10:00:00", position, 2.0, False, frame_size=frame_size)


class Conversion(unittest.TestCase):
    def test_four_points_recover_the_transform(self):
        homography = floor_map().homography()
        for u, v in [(0.5, 0.7), (0.2, 0.5), (0.85, 0.9)]:
            x, y = homography.to_map(u, v)
            ex, ey = true_transform(u, v)
            self.assertAlmostEqual(x, ex, places=6)
            self.assertAlmostEqual(y, ey, places=6)

    def test_extra_points_are_fitted_and_report_small_error(self):
        fm = floor_map(CORNERS + [(0.5, 0.6), (0.3, 0.8)])
        self.assertLess(max(fm.errors()), 1e-6)

    def test_points_in_a_line_are_rejected(self):
        line = [(0.1, 0.5), (0.3, 0.5), (0.6, 0.5), (0.9, 0.5)]
        with self.assertRaises(ValueError):
            floor_map(line).homography()

    def test_needs_four_measured_points(self):
        fm = FloorMap([CalibrationPoint(p, true_transform(*p)) for p in CORNERS[:3]] + [CalibrationPoint((0.5, 0.5))])
        self.assertFalse(fm.complete)
        with self.assertRaises(ValueError):
            fm.homography()

    def test_covers_only_the_measured_area(self):
        fm = floor_map()
        self.assertTrue(fm.covers(0.5, 0.7))
        self.assertFalse(fm.covers(0.5, 0.1))


class Standoff(unittest.TestCase):
    def test_stops_short_of_the_person_and_faces_them(self):
        target = standoff_target(person=(3.0, 4.0), start=(0.0, 0.0), distance=1.0)
        self.assertAlmostEqual(math.hypot(target.x - 3.0, target.y - 4.0), 1.0)
        self.assertAlmostEqual((target.x, target.y), (2.4, 3.2))
        self.assertAlmostEqual(target.yaw, math.atan2(4.0, 3.0))

    def test_already_close_only_turns_to_face(self):
        target = standoff_target(person=(1.0, 0.0), start=(0.5, 0.0), distance=1.0)
        self.assertEqual((target.x, target.y), (0.5, 0.0))
        self.assertAlmostEqual(target.yaw, 0.0)

    def test_start_on_the_person_still_gives_a_valid_target(self):
        target = standoff_target(person=(1.0, 1.0), start=(1.0, 1.0), distance=1.0)
        self.assertAlmostEqual(math.hypot(target.x - 1.0, target.y - 1.0), 1.0)


class Approach(unittest.TestCase):
    def test_first_target_is_the_direct_approach(self):
        targets = approach_targets(person=(3.0, 4.0), start=(0.0, 0.0), distance=1.0)
        self.assertAlmostEqual((targets[0].x, targets[0].y), (2.4, 3.2))

    def test_other_targets_circle_the_person_and_face_them(self):
        targets = approach_targets(person=(3.0, 4.0), start=(0.0, 0.0), distance=1.0)
        self.assertEqual(len(targets), 3)
        for target in targets:
            self.assertAlmostEqual(math.hypot(target.x - 3.0, target.y - 4.0), 1.0)
            self.assertAlmostEqual(target.yaw, math.atan2(4.0 - target.y, 3.0 - target.x))
        self.assertEqual(len({(round(t.x, 3), round(t.y, 3)) for t in targets}), 3)

    def test_already_close_only_turns(self):
        self.assertEqual(len(approach_targets(person=(1.0, 0.0), start=(0.5, 0.0), distance=1.0)), 1)


class Files(unittest.TestCase):
    def test_round_trip_keeps_unmeasured_points(self):
        original = FloorMap(
            [CalibrationPoint((0.1, 0.2), (1.0, 2.0)), CalibrationPoint((0.3, 0.4))], 0.8, (0.0, -1.0)
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "floor_map.json"
            save_floor_map(path, original)
            loaded = load_floor_map(path)
        self.assertEqual(loaded, original)

    def test_missing_file_returns_none(self):
        self.assertIsNone(load_floor_map(Path(tempfile.gettempdir()) / "no_such_floor_map.json"))


class FakeApp:
    def __init__(self, position=(0.0, 0.0), position_result=True, position_error=None, failures=None):
        self._position = position
        self.position_result = position_result
        self.position_error = position_error
        self.failures = failures  # 前幾次依座標派遣丟出錯誤，之後成功
        self.calls = []
        self.dispatched = []

    def pose(self):
        x, y = self.position()
        return x, y, 0.0

    def dispatch_position(self, x, y, yaw):
        self.dispatched.append((x, y, yaw))
        return "1"

    def position(self):
        if self._position is None:
            raise TemiAppError("尚未收到 Temi 的位置")
        return self._position

    def go_to_position(self, x, y, yaw, timeout_s):
        self.calls.append(("position", round(x, 3), round(y, 3)))
        if self.failures:
            self.failures -= 1
            raise TemiAppError("Temi 導航中止：前方有障礙物")
        if self.position_error:
            raise self.position_error
        return self.position_result

    def go_to(self, location, timeout_s):
        self.calls.append(("location", location))
        return True

    def stop(self):
        self.calls.append(("stop",))

    def locations(self):
        return ["home base", "討論區1"]


class FixedPlanner:
    def choose(self, event):
        return "vr"


def dispatch(app, **kwargs):
    return NearPersonDispatch(floor_map(**kwargs), app, FixedPlanner())


class NearPerson(unittest.TestCase):
    def test_goes_next_to_the_person(self):
        app = FakeApp(position=(0.0, 0.0))
        d = dispatch(app)
        label = d.choose(event_at(0.5, 0.7))
        self.assertIn("傷患旁", label)
        self.assertTrue(d.go_to(label, 60))
        _, x, y = app.calls[0]
        px, py = true_transform(0.5, 0.7)
        self.assertAlmostEqual(math.hypot(px - x, py - y), 1.0, places=3)
        self.assertEqual(len(app.calls), 1)

    def test_blocked_path_falls_back_to_observation_point(self):
        app = FakeApp(position_error=TemiAppError("Temi 導航中止：前方有障礙物"))
        d = dispatch(app)
        self.assertTrue(d.go_to(d.choose(event_at(0.5, 0.7)), 60))
        self.assertEqual([call[0] for call in app.calls], ["position"] * 3 + ["location"])
        self.assertEqual(app.calls[-1], ("location", "vr"))

    def test_blocked_direct_path_tries_another_side(self):
        app = FakeApp(failures=1)
        d = dispatch(app)
        self.assertTrue(d.go_to(d.choose(event_at(0.5, 0.7)), 60))
        self.assertEqual([call[0] for call in app.calls], ["position", "position"])
        px, py = true_transform(0.5, 0.7)
        _, x, y = app.calls[1]
        self.assertAlmostEqual(math.hypot(px - x, py - y), 1.0, places=3)

    def test_timeout_does_not_try_other_targets(self):
        app = FakeApp(position_result=False)
        d = dispatch(app)
        self.assertFalse(d.go_to(d.choose(event_at(0.5, 0.7)), 60))
        self.assertEqual(len(app.calls), 1)

    def test_unknown_fall_position_uses_observation_point(self):
        app = FakeApp()
        d = dispatch(app)
        self.assertEqual(d.choose(event_at(None, None)), "vr")
        d.go_to("vr", 60)
        self.assertEqual(app.calls, [("location", "vr")])

    def test_unknown_robot_position_uses_approach_point(self):
        app = FakeApp(position=None)
        d = dispatch(app, approach=(0.0, 0.0))
        self.assertIn("傷患旁", d.choose(event_at(0.5, 0.7)))

    def test_unknown_robot_position_without_approach_comes_from_floor_center(self):
        app = FakeApp(position=None)
        d = dispatch(app)
        self.assertTrue(d.go_to(d.choose(event_at(0.5, 0.7)), 60))
        _, x, y = app.calls[0]
        cx, cy = floor_map().center()
        px, py = true_transform(0.5, 0.7)
        # 停靠點在傷患和地板中央的連線上
        self.assertAlmostEqual((x - px) * (cy - py) - (y - py) * (cx - px), 0.0, places=2)


class NoObservationPoint(unittest.TestCase):
    """座標模式下，區域的觀察點不在 Temi 上時不去觀察點，停在原地。"""

    def make(self, app):
        return NearPersonDispatch(floor_map(), app, FixedPlanner(), known_locations=app.locations())

    def test_blocked_path_stops_in_place(self):
        app = FakeApp(position_error=TemiAppError("Temi 導航中止：前方有障礙物"))
        d = self.make(app)
        self.assertFalse(d.go_to(d.choose(event_at(0.5, 0.7)), 60))
        self.assertEqual([call[0] for call in app.calls], ["position"] * 3 + ["stop"])

    def test_still_goes_next_to_the_person(self):
        app = FakeApp()
        d = self.make(app)
        self.assertTrue(d.go_to(d.choose(event_at(0.5, 0.7)), 60))
        self.assertEqual([call[0] for call in app.calls], ["position"])

    def test_unknown_fall_position_does_not_move(self):
        app = FakeApp()
        d = self.make(app)
        label = d.choose(event_at(None, None))
        self.assertFalse(d.go_to(label, 60))
        self.assertEqual(app.calls, [])

    def test_known_observation_point_is_still_used(self):
        app = FakeApp(position_error=TemiAppError("Temi 導航中止：前方有障礙物"))
        d = NearPersonDispatch(floor_map(), app, FixedPlanner(), known_locations=["VR"])
        self.assertTrue(d.go_to(d.choose(event_at(0.5, 0.7)), 60))
        self.assertEqual(app.calls[-1], ("location", "vr"))

    def test_startup_only_warns_about_missing_location(self):
        from fall_response.main import check_fallback_locations

        with self.assertLogs(level="WARNING") as logs:
            known = check_fallback_locations(FakeApp(), {"zone 1"})
        self.assertEqual(known, ["home base", "討論區1"])
        self.assertIn("zone 1", logs.output[0])


class ClickToGo(unittest.TestCase):
    def test_click_sends_temi_to_that_floor_point(self):
        app = FakeApp(position=(0.0, 0.0))
        self.assertTrue(send_to_pixel(app, floor_map(), 0.5, 0.7))
        x, y, yaw = app.dispatched[0]
        ex, ey = true_transform(0.5, 0.7)
        self.assertAlmostEqual(x, ex)
        self.assertAlmostEqual(y, ey)
        self.assertAlmostEqual(yaw, math.atan2(ey, ex))

    def test_unknown_robot_position_still_sends(self):
        app = FakeApp(position=None)
        self.assertTrue(send_to_pixel(app, floor_map(), 0.5, 0.7))
        self.assertEqual(app.dispatched[0][2], 0.0)

    def test_main_uses_near_person_dispatch_only_with_app(self):
        from fall_response.main import build_incidents, load_near_person_map

        args = argparse.Namespace(
            simulate_voice_response=False, language="zh-TW", robot="app", temi_app_url="http://temi:8080"
        )
        manager = build_incidents(args, (), FakeApp(), floor_map())
        self.assertIsInstance(manager._planner, NearPersonDispatch)
        self.assertIs(manager._planner, manager._robot)

        with self.assertRaises(ValueError):
            load_near_person_map(argparse.Namespace(robot="simulated", floor_map="floor_map.json"))

    def test_startup_rejects_old_app_but_allows_unknown_position(self):
        from fall_response.main import check_near_person_app

        class OldApp:
            def supports_position(self):
                return False

        with self.assertRaises(ValueError):
            check_near_person_app(OldApp(), floor_map())

        class NewApp(FakeApp):
            def supports_position(self):
                return True

        check_near_person_app(NewApp(position=None), floor_map())  # 查不到位置只警告，不中止


if __name__ == "__main__":
    unittest.main()
