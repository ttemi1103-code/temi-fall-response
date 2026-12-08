"""人體關節點辨識：用 MediaPipe Pose Landmarker 取得 33 個人體關節點。"""
from pathlib import Path
from typing import Optional

from .models import Frame, Landmark, Pose


class PoseEstimator:
    def __init__(
        self,
        model_path: str,
        min_detection_confidence: float = 0.5,
        min_tracking_confidence: float = 0.5,
        num_poses: int = 1,
    ):
        """num_poses：最多同時辨識幾個人；人多的地方（例如沙發上有人）要設大於 1，才不會只鎖定別人。"""
        import cv2
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions, vision

        path = Path(model_path)
        if not path.exists():
            raise FileNotFoundError(f"找不到姿勢模型：{path}（下載方式請見 README）")

        self._cv2 = cv2
        self._mp = mp
        # 以位元組載入模型，避免 Windows 上路徑含中文時無法開檔
        options = vision.PoseLandmarkerOptions(
            base_options=BaseOptions(model_asset_buffer=path.read_bytes()),
            running_mode=vision.RunningMode.VIDEO,
            num_poses=max(1, num_poses),
            min_pose_detection_confidence=min_detection_confidence,
            min_tracking_confidence=min_tracking_confidence,
        )
        self._landmarker = vision.PoseLandmarker.create_from_options(options)
        self._last_ms = -1

    def estimate(self, frame: Frame) -> Optional[Pose]:
        """只回傳第一個人；沒看到人時回傳 None。"""
        poses = self.estimate_all(frame)
        return poses[0] if poses else None

    def estimate_all(self, frame: Frame) -> list[Pose]:
        """回傳畫面上所有人（最多 num_poses 個）。"""
        height, width = frame.image.shape[:2]
        rgb = self._cv2.cvtColor(frame.image, self._cv2.COLOR_BGR2RGB)
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)

        # VIDEO 模式要求時間戳嚴格遞增
        timestamp_ms = max(int(frame.timestamp * 1000), self._last_ms + 1)
        self._last_ms = timestamp_ms
        result = self._landmarker.detect_for_video(image, timestamp_ms)
        return [
            Pose(tuple(Landmark(point.x * width, point.y * height, point.visibility or 0.0) for point in person))
            for person in result.pose_landmarks or []
        ]

    def close(self) -> None:
        self._landmarker.close()
