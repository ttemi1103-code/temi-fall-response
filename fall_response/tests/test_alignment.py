import importlib.util
import tempfile
import unittest
from pathlib import Path

from fall_response.alignment import Alignment, check_frames, check_once, reference_for

HAS_CV2 = importlib.util.find_spec("cv2") is not None and importlib.util.find_spec("numpy") is not None


def alignment(dx=0.0, dy=0.0, rotation=0.0, scale=1.0):
    return Alignment(dx, dy, rotation, scale, matches=100)


class AlignedThresholds(unittest.TestCase):
    def test_small_offsets_count_as_aligned(self):
        self.assertTrue(alignment(dx=0.005, dy=-0.005, rotation=0.3, scale=1.005).aligned)
        self.assertEqual(alignment(dx=0.004).hints(), [])

    def test_each_kind_of_movement_breaks_alignment(self):
        for moved in (alignment(dx=0.02), alignment(dy=-0.02), alignment(rotation=1.0), alignment(scale=1.03)):
            self.assertFalse(moved.aligned, moved)

    def test_hints_point_back_toward_reference(self):
        self.assertIn("鏡頭往右轉", alignment(dx=0.03).hints())  # 景物往右偏 = 鏡頭往左轉過
        self.assertIn("鏡頭往左轉", alignment(dx=-0.03).hints())
        self.assertIn("鏡頭往下壓", alignment(dy=0.03).hints())
        self.assertIn("鏡頭往上抬", alignment(dy=-0.03).hints())
        self.assertIn("鏡頭逆時針轉正", alignment(rotation=2.0).hints())
        self.assertIn("鏡頭順時針轉正", alignment(rotation=-2.0).hints())
        self.assertIn("腳架往後移或升高", alignment(scale=1.05).hints())

    def test_describe_converts_shift_to_pixels(self):
        self.assertIn("平移 (+13, -6) 像素", alignment(dx=0.02, dy=-0.01).describe(640))


class ReferencePath(unittest.TestCase):
    def test_each_floor_map_has_its_own_reference(self):
        self.assertEqual(reference_for(Path("lab") / "floor_map.json"), Path("lab") / "floor_map_reference.jpg")
        self.assertEqual(reference_for("floor_map_客廳.json"), Path("floor_map_客廳_reference.jpg"))


class NoReference(unittest.TestCase):
    def test_frames_pass_through_unchanged_without_reference(self):
        frames = [object(), object()]
        missing = Path(tempfile.gettempdir()) / "no_such_reference.jpg"
        self.assertEqual(list(check_frames(frames, missing)), frames)
        self.assertIsNone(check_once(None, missing))


def scene(np, cv2, size=(480, 640)):
    """有門框、桌子、地上標記等固定物的合成畫面。"""
    rng = np.random.default_rng(1)
    image = np.full((*size, 3), 90, np.uint8)
    for _ in range(60):
        x, y = int(rng.integers(0, size[1] - 60)), int(rng.integers(0, size[0] - 60))
        w, h = int(rng.integers(10, 60)), int(rng.integers(10, 60))
        color = tuple(int(c) for c in rng.integers(0, 255, 3))
        cv2.rectangle(image, (x, y), (x + w, y + h), color, -1)
    for _ in range(30):
        center = (int(rng.integers(0, size[1])), int(rng.integers(0, size[0])))
        cv2.circle(image, center, int(rng.integers(4, 20)), tuple(int(c) for c in rng.integers(0, 255, 3)), 2)
    return image


@unittest.skipUnless(HAS_CV2, "需要 OpenCV")
class Measure(unittest.TestCase):
    def setUp(self):
        import cv2
        import numpy as np

        self.cv2, self.np = cv2, np
        self.reference = scene(np, cv2)

    def warp(self, angle=0.0, scale=1.0, dx=0, dy=0):
        height, width = self.reference.shape[:2]
        matrix = self.cv2.getRotationMatrix2D((width / 2, height / 2), angle, scale)
        matrix[0, 2] += dx
        matrix[1, 2] += dy
        return self.cv2.warpAffine(self.reference, matrix, (width, height), borderValue=(90, 90, 90))

    def test_same_view_is_aligned(self):
        from fall_response.alignment import measure

        result = measure(self.reference, self.reference.copy())
        self.assertTrue(result.aligned, result)

    def test_detects_shift_rotation_and_zoom(self):
        from fall_response.alignment import measure

        result = measure(self.reference, self.warp(angle=3.0, scale=1.04, dx=25, dy=-15))
        self.assertFalse(result.aligned)
        self.assertAlmostEqual(result.dx * 640, 25, delta=2)
        self.assertAlmostEqual(result.dy * 640, -15, delta=2)
        self.assertAlmostEqual(result.rotation_deg, 3.0, delta=0.3)  # getRotationMatrix2D 正角度 = 逆時針
        self.assertAlmostEqual(result.scale, 1.04, delta=0.01)

    def test_different_resolution_still_compares(self):
        from fall_response.alignment import measure

        live = self.cv2.resize(self.reference, (1280, 960))
        self.assertTrue(measure(self.reference, live).aligned)

    def test_blank_frame_cannot_be_compared(self):
        from fall_response.alignment import measure

        self.assertIsNone(measure(self.reference, self.np.zeros_like(self.reference)))

    def test_saved_reference_round_trip_and_overlay(self):
        from fall_response.alignment import load_reference, overlay, save_reference

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "參考畫面.jpg"  # 中文路徑
            save_reference(path, self.reference)
            loaded = load_reference(path)
            self.assertEqual(loaded.shape, self.reference.shape)
            self.assertTrue(check_once(self.reference, path).aligned)
            self.assertFalse(check_once(self.warp(dx=40), path).aligned)
        for mode in ("edges", "blend"):
            self.assertEqual(overlay(self.reference, loaded, mode).shape, self.reference.shape)


if __name__ == "__main__":
    unittest.main()
