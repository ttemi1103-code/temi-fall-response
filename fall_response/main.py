"""命令列入口。

監測跌倒：python -m fall_response.main --source 0
"""
import argparse
import logging
import time
from collections import deque
from pathlib import Path

from .app import FallMonitorApp
from .fall_detector import FallDetector, FallState
from .lying_detector import LyingConfig, LyingDetector, lying_cues
from .motion_gate import MotionGate
from .incident import IncidentManager, SimulatedLayer, SimulatedNotifier, SimulatedPlanner, SimulatedRobot
from .models import LEFT_HIP, LEFT_SHOULDER, RIGHT_HIP, RIGHT_SHOULDER
from .overlay import CHINESE_FONT, draw_zones
from .pose_estimator import PoseEstimator
from .response_layers import LANGUAGES, MANDARIN, SimulatedVoiceClient, VoiceLayer
from .temi_app import TemiAppController, TemiAppError
from .video_input import VideoSource, parse_source
from .floor_map import DEFAULT_FLOOR_MAP, NearPersonDispatch, load_floor_map
from .zones import DEFAULT_ZONES, ZonePlanner, load_zones, locate, observation_zones

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_MODEL = BASE_DIR / "models" / "pose_landmarker_full.task"
DEFAULT_LOG = BASE_DIR / "logs" / "incidents.jsonl"
WINDOW_TITLE = "Temi Fall Response (q to quit)"
# 顏色為 BGR；最後一項是找不到中文字型時改顯示的英文
# 鏡頭只能判斷「疑似」跌倒，要等 Temi 到場二次確認
FALL_BANNER = ("疑似跌倒，派遣 Temi 確認", (0, 0, 220), "SUSPECTED FALL")
CONFIRM_BANNER = ("偵測中……", (0, 140, 230), "CHECKING")

SKELETON = [(11, 12), (11, 13), (13, 15), (12, 14), (14, 16), (11, 23), (12, 24),
            (23, 24), (23, 25), (25, 27), (24, 26), (26, 28)]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Temi 跌倒應變系統：跌倒偵測與派遣 Temi")
    parser.add_argument("--source", default="0", help="鏡頭編號、手機串流網址或影片檔路徑")
    parser.add_argument("--model", default=str(DEFAULT_MODEL), help="Pose Landmarker 模型路徑")
    parser.add_argument(
        "--detector",
        choices=["lying", "motion"],
        default="lying",
        help="lying：每隔幾秒取一張畫面，看人是否躺在地上（預設，運算量小）；motion：逐格偵測跌倒動作（舊版）",
    )
    parser.add_argument(
        "--interval", type=float, help="每隔幾秒做一次關節點辨識；預設 lying 為 1.5 秒，motion 為 0（每一格都做）"
    )
    parser.add_argument("--idle-interval", type=float, help="畫面上沒看到人時的取樣間隔；預設 lying 為 3 秒")
    parser.add_argument("--lying-seconds", type=float, help="躺在地上幾秒判定為跌倒；預設 5 秒")
    parser.add_argument(
        "--fast-lying-seconds", type=float, help="躺下前有快速掉落時，躺地幾秒就判定；預設 2 秒"
    )
    parser.add_argument("--lying-angle", type=float, help="軀幹與垂直線夾角超過幾度算躺著；預設 60")
    parser.add_argument("--flat-aspect", type=float, help="身體外框寬/高超過多少算身體是橫的；預設 1.0")
    parser.add_argument(
        "--hip-position", type=float, help="髖部在身體外框由上往下的位置不超過多少才算躺著（坐著約 0.9）；預設 0.75"
    )
    parser.add_argument(
        "--short-torso", type=float, help="軀幹長度/肩寬低於多少算朝鏡頭方向躺；預設 0.9"
    )
    parser.add_argument(
        "--ground-ratio", type=float, help="肩髖膝踝有幾成貼近地面算躺著（老師建議的身體在地上比例）；預設 0.8"
    )
    parser.add_argument("--drop-speed", type=float, help="肩或髖往下掉多快算快速掉落（身體尺寸/秒）；預設 1.5")
    parser.add_argument(
        "--fast-interval",
        type=float,
        help="畫面有動靜時改成每隔幾秒辨識一次，用來量掉落速度；預設 0.2（每秒 5 次），0 代表不加快",
    )
    parser.add_argument("--max-people", type=int, default=3, help="最多同時辨識幾個人；預設 3（舊版固定 1）")
    parser.add_argument(
        "--no-motion-gate",
        action="store_true",
        help="畫面沒人時也照常做關節點辨識（預設 lying 模式下沒人時只做畫面相減，有動靜才辨識）",
    )
    parser.add_argument("--no-display", action="store_true", help="不開啟預覽視窗")
    parser.add_argument("--language", choices=LANGUAGES, default=MANDARIN, help="互動語言：zh-TW 國語、nan-TW 台語")
    parser.add_argument("--simulate-voice-response", action="store_true", help="模擬長者有語音回應")
    parser.add_argument(
        "--robot",
        choices=["simulated", "app"],
        default="simulated",
        help="simulated：不連 Temi，只寫紀錄；app：透過 Temi 上的 Java App 派遣（Temi 會移動）",
    )
    parser.add_argument("--temi-app-url", help="Temi Java App 的網址，例如 http://192.168.50.20:8080（app 使用）")
    parser.add_argument("--zones", default=str(DEFAULT_ZONES), help="跌倒區域設定檔，建立方式見 README")
    parser.add_argument(
        "--near-person",
        action="store_true",
        help="派 Temi 停到傷患旁（依地圖座標）；到不了時，Temi 上有區域的觀察點就改去那裡，沒有就停在原地。只能搭配 --robot app，需要先量測地板座標",
    )
    parser.add_argument("--floor-map", default=str(DEFAULT_FLOOR_MAP), help="地板座標設定檔（--near-person 使用）")
    return parser.parse_args()


def build_incidents(
    args: argparse.Namespace, zones=(), robot=None, floor_map=None, known_locations=None
) -> IncidentManager:
    """組裝事件流程。語音、肢體、通知完成後，在這裡替換掉模擬版本。

    robot 可傳入已在啟動時檢查過的 TemiAppController。
    floor_map 有值且使用 --robot app 時，改為派 Temi 停到傷患旁；known_locations 是 Temi 上
    實際存在的地點，不在其中的觀察點不會去，到不了傷患旁時 Temi 停在原地。
    """
    observation = observation_zones(zones)
    voice = VoiceLayer(SimulatedVoiceClient(args.simulate_voice_response), args.language)
    body = SimulatedLayer("肢體")  # 肢體確認由其他組員負責
    planner = SimulatedPlanner()
    fallback = "home base"
    if args.robot == "app":
        robot = robot or TemiAppController(args.temi_app_url)
        if observation:
            fallback = observation[0].location  # 位置不明時前往第一個框選區域的觀察點
    robot = robot or SimulatedRobot()
    if observation:
        planner = ZonePlanner(zones, fallback)
    if floor_map is not None and args.robot == "app":
        # 同一個物件同時負責選位置和派遣：算出傷患旁的座標，到不了時改去上面選的觀察點
        planner = robot = NearPersonDispatch(floor_map, robot, planner, known_locations=known_locations)
    return IncidentManager(planner, robot, voice, body, SimulatedNotifier(), log_path=DEFAULT_LOG)


def load_near_person_map(args: argparse.Namespace):
    """--near-person 的前置檢查：只能用 Java App 派遣，且地板座標要先量好。"""
    if args.robot != "app":
        raise ValueError("--near-person 只能搭配 --robot app")
    floor_map = load_floor_map(args.floor_map)
    if floor_map is None or not floor_map.complete:
        raise ValueError(f"地板座標尚未量好（{args.floor_map}），請先執行 python -m fall_response.floor_map")
    floor_map.homography()  # 點排成一直線等問題在這裡就會報錯
    return floor_map


def check_fallback_locations(robot, locations) -> list:
    """--near-person 用：觀察點只是備用，Temi 上沒有也只警告。回傳 Temi 上實際存在的地點。"""
    available = robot.locations()  # 連不上 App 時在這裡報錯
    known = {name.lower() for name in available}
    missing = [name for name in sorted(locations) if name.lower() not in known]
    if missing:
        logging.warning(
            "Temi 上沒有地點：%s。派到傷患旁失敗時不會改去觀察點，Temi 會停在原地並回報無法到場",
            "、".join(missing),
        )
    return available


def check_near_person_app(robot, floor_map) -> None:
    """確認 Temi 上裝的是支援座標派遣的 App（有 /position 的新版）。"""
    if not robot.supports_position():
        raise ValueError("Temi 上的 App 不支援依座標移動，請重新安裝 temi_app/FallResponseServer.java 的新版")
    try:
        x, y = robot.position()
        logging.info("派到傷患旁模式：Temi 目前在 (%.2f, %.2f)，停在傷患 %.1f 公尺外", x, y, floor_map.standoff_m)
    except TemiAppError:
        # App 剛開啟、Temi 還沒動過時查不到位置；跌倒時會改用地板中央判斷從哪個方向靠近
        logging.warning("Temi 還沒回報目前位置（App 剛開啟時常見），讓 Temi 移動一下就會有")


def build_detector(args: argparse.Namespace):
    """回傳 (偵測器, 取樣間隔, 沒看到人時的取樣間隔)。"""
    if args.detector == "motion":
        # 跌倒動作要靠連續畫面算下降速度，預設每一格都辨識
        interval = 0.0 if args.interval is None else args.interval
        return FallDetector(), interval, args.idle_interval
    interval = 1.5 if args.interval is None else args.interval
    idle = max(interval, 3.0) if args.idle_interval is None else args.idle_interval
    return LyingDetector(lying_config(args)), interval, idle


LYING_FLAGS = {
    "lying_seconds": "lying_seconds",
    "fast_lying_seconds": "fast_lying_seconds",
    "lying_angle": "lying_angle_deg",
    "flat_aspect": "flat_aspect",
    "hip_position": "hip_position_max",
    "short_torso": "short_torso_ratio",
    "ground_ratio": "ground_ratio",
    "drop_speed": "drop_speed",
}


def lying_config(args: argparse.Namespace) -> LyingConfig:
    """命令列有給的門檻才覆蓋 LyingConfig 的預設值。"""
    values = {field: getattr(args, flag) for flag, field in LYING_FLAGS.items() if getattr(args, flag, None) is not None}
    return LyingConfig(**values)


def build_fast_interval(args: argparse.Namespace):
    """lying 模式畫面有動靜時的辨識間隔；None 代表不加快（舊版 motion 本來就每一格都辨識）。"""
    if args.detector != "lying":
        return None
    value = 0.2 if args.fast_interval is None else args.fast_interval
    return value if value > 0 else None


def build_motion_gate(args: argparse.Namespace, idle_interval):
    """lying 模式預設啟用：畫面沒人時只做畫面相減，有動靜才交給 MediaPipe。"""
    if args.detector != "lying" or args.no_motion_gate:
        return None
    return MotionGate(idle_interval_s=idle_interval or 0.0)


def person_status(pose, update):
    """找出這個人在 update.people 裡的判斷結果；找不到時回傳 None。"""
    return next((person for person in update.people if person.pose is pose), None)


def monitor_lines(pose, update, detector=None) -> list[str]:
    if isinstance(detector, LyingDetector):
        config = detector.config
        lines = [f"state: {update.state.value}"]
        if len(update.people) > 1:
            lines.append(f"people: {len(update.people)}")
        if pose is None:
            return lines + ["body: NOT DETECTED"]
        if not pose.torso_reliable:
            return lines + ["body: shoulders/hips NOT VISIBLE"]
        status = person_status(pose, update)
        cues = status.cues if status is not None else lying_cues(pose, config)
        drop = status.drop_speed if status is not None else update.descent_speed
        legs = f"{cues.hip_position:.2f}" if cues.legs_visible else "no legs"
        ground = f"{cues.ground_ratio:.2f}" if cues.ground_ratio is not None else "too few joints"
        required = f"fall >= {config.lying_seconds:.0f}"
        if status is not None and status.fast_drop:
            required = f"fall >= {config.fast_lying_seconds:.0f}, fast drop"
        return lines + [
            f"lying: {'YES (' + cues.reason + ')' if cues.lying else 'no'}",
            f"angle: {cues.angle_deg:.0f} (lying >= {config.lying_angle_deg:.0f})",
            f"aspect: {cues.aspect:.2f} (flat >= {config.flat_aspect:.2f})",
            f"hip pos: {legs} (lying <= {config.hip_position_max:.2f})",
            f"torso/shoulder: {cues.torso_ratio:.2f} (short <= {config.short_torso_ratio:.2f})",
            f"on ground: {ground} (ground >= {config.ground_ratio:.2f})",
            f"drop: {drop:.2f} (fast >= {config.drop_speed:.2f})",
            f"on floor: {update.floor_down_s:.0f}s ({required})",
        ]
    lines = [f"state: {update.state.value}", f"descent: {update.descent_speed:.2f} (fall >= 1.50)"]
    if pose is None:
        return lines + ["body: NOT DETECTED"]
    if not pose.torso_reliable:
        return lines + ["body: shoulders/hips NOT VISIBLE"]
    return lines + [
        f"angle: {pose.torso_angle_deg:.0f} (down >= 55)",
        f"ratio: {pose.aspect_ratio:.2f} (down >= 1.30)",
    ]


def current_zone(zones, pose, frame):
    """目前人所在的跌倒區域，用來在畫面上標示；不在任何區域內時回傳 None。"""
    shape = getattr(frame.image, "shape", None)
    if not zones or pose is None or shape is None:
        return None
    if pose.visible(LEFT_HIP) and pose.visible(RIGHT_HIP):
        x, y = pose.hip_mid
    elif pose.visible(LEFT_SHOULDER) and pose.visible(RIGHT_SHOULDER):
        x, y = pose.shoulder_mid
    else:
        return None
    zone, inside = locate(zones, x / shape[1], y / shape[0])
    return zone if inside else None


def make_monitor_callback(show=None, alert_seconds: float = 5.0, peak_seconds: float = 5.0, zones=(), detector=None):
    """模擬流程會瞬間跑完，fallen 狀態只有一格畫面，所以另外讓提示停留幾秒。"""
    show = show or show_frame
    alert_until = float("-inf")
    speeds: deque = deque()
    frame_times: deque = deque(maxlen=30)

    def callback(frame, pose, update) -> bool:
        nonlocal alert_until
        if update.event is not None:
            alert_until = frame.timestamp + alert_seconds

        frame_times.append(time.monotonic())
        speeds.append((frame.timestamp, update.descent_speed))
        while frame.timestamp - speeds[0][0] > peak_seconds:
            speeds.popleft()
        elapsed = frame_times[-1] - frame_times[0]
        fps = (len(frame_times) - 1) / elapsed if elapsed > 0 else 0.0

        lines = monitor_lines(pose, update, detector)
        if not isinstance(detector, LyingDetector):
            lines.append(f"peak descent ({peak_seconds:.0f}s): {max(s for _, s in speeds):.2f}")
            if update.moving:
                lines.append("moving: waiting until still")
            if update.floor_down_s > 0:
                lines.append(f"on floor: {update.floor_down_s:.0f}s (fall >= 30)")
        lines.append(f"FPS: {fps:.0f}")

        banner = None
        if frame.timestamp < alert_until:
            banner = FALL_BANNER
        elif update.state is FallState.CONFIRMING:
            banner = CONFIRM_BANNER
        extra = {}
        if zones:
            extra.update(zones=zones, active=current_zone(zones, pose, frame))
        if len(update.people) > 1:
            extra["others"] = [person for person in update.people if person.pose is not pose]
        return show(frame, pose, lines, banner, **extra)

    return callback


def draw_banner(image, text: str, color: tuple[int, int, int], fallback: str) -> None:
    """在畫面下方畫提示條。OpenCV 無法顯示中文，所以用 Pillow 繪製。"""
    import cv2
    import numpy as np

    height, width = image.shape[:2]
    bar_height = max(60, height // 7)
    top = height - bar_height
    cv2.rectangle(image, (0, top), (width, height), color, -1)
    if not CHINESE_FONT.exists():
        cv2.putText(image, fallback, (20, top + bar_height // 2 + 12), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
        return

    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype(str(CHINESE_FONT), int(bar_height * 0.6))
    bar = Image.fromarray(image[top:height, 0:width][:, :, ::-1])
    draw = ImageDraw.Draw(bar)
    left, upper, right, lower = draw.textbbox((0, 0), text, font=font)
    position = ((width - (right - left)) // 2 - left, (bar_height - (lower - upper)) // 2 - upper)
    draw.text(position, text, font=font, fill=(255, 255, 255))
    image[top:height, 0:width] = np.array(bar)[:, :, ::-1]


def draw_skeleton(image, pose, color) -> None:
    import cv2

    for a, b in SKELETON:
        if pose.visible(a) and pose.visible(b):
            start = (int(pose.landmarks[a].x), int(pose.landmarks[a].y))
            end = (int(pose.landmarks[b].x), int(pose.landmarks[b].y))
            cv2.line(image, start, end, color, 2)


def show_frame(frame, pose, lines: list[str], banner=None, zones=(), active=None, others=()) -> bool:
    """pose 是文字顯示的主要人物（綠色）；others 是其他人的 PersonStatus（淺藍色，躺著時標示秒數）。"""
    import cv2

    image = frame.image.copy()
    if zones:
        draw_zones(image, zones, active)
    for person in others:
        draw_skeleton(image, person.pose, (230, 180, 80))
        if person.cues.lying:
            x, y = person.pose.hip_mid
            label = f"lying {person.lying_s:.0f}s" if person.lying_s > 0 else f"lying ({person.cues.reason})"
            cv2.putText(image, label, (int(x), int(y)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 200, 255), 2)
    if pose is not None:
        draw_skeleton(image, pose, (80, 220, 80))
    for row, line in enumerate(lines):
        cv2.putText(image, line, (12, 30 + row * 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 200, 255), 2)
    if banner is not None:
        draw_banner(image, *banner)
    cv2.imshow(WINDOW_TITLE, image)
    return cv2.waitKey(1) & 0xFF != ord("q")


def main() -> None:
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    robot = None
    floor_map = None
    known_locations = None
    try:
        zones = load_zones(args.zones)
        locations = {zone.location for zone in observation_zones(zones)}
        if args.near_person:
            floor_map = load_near_person_map(args)
        if args.robot == "app":
            if not args.temi_app_url:
                raise ValueError("使用 --robot app 時要加上 --temi-app-url，例如 --temi-app-url http://TemiIP:8080")
            # 先確認 App 連得上；固定地點模式下所有觀察點都要存在 Temi 上，座標模式只警告
            robot = TemiAppController(args.temi_app_url)
            if floor_map is not None:
                known_locations = check_fallback_locations(robot, locations)
                check_near_person_app(robot, floor_map)
            else:
                robot.prepare(sorted(locations))
    except (TemiAppError, ValueError) as error:
        logging.error("%s", error)
        raise SystemExit(1)
    if zones:
        logging.info("已載入 %d 個跌倒區域", len(zones))
    else:
        logging.info("尚未設定跌倒區域，跌倒時前往預設觀察點")

    # 舊版 FallDetector 只追蹤一個人，多辨識幾個人只會多花時間
    estimator = PoseEstimator(args.model, num_poses=args.max_people if args.detector == "lying" else 1)
    source = VideoSource(parse_source(args.source))
    try:
        detector, interval, idle_interval = build_detector(args)
        logging.info("關節點辨識間隔：%.1f 秒（沒看到人時 %.1f 秒）", interval, idle_interval or interval)
        callback = None if args.no_display else make_monitor_callback(zones=zones, detector=detector)
        incidents = build_incidents(args, zones, robot, floor_map, known_locations)
        gate = build_motion_gate(args, idle_interval)
        if gate is not None:
            logging.info("畫面沒人時只檢查有沒有動靜，有動靜才辨識關節點")
        fast_interval = build_fast_interval(args)
        if fast_interval is not None:
            logging.info("畫面有動靜時每 %.1f 秒辨識一次，量掉落速度", fast_interval)
        app = FallMonitorApp(
            estimator,
            detector,
            incidents,
            floor_zones=zones,
            sample_interval_s=interval,
            idle_interval_s=idle_interval,
            motion_gate=gate,
            fast_interval_s=fast_interval,
        )
        app.run(source.frames(), callback)
    except KeyboardInterrupt:
        logging.info("使用者中止")
    finally:
        source.close()
        estimator.close()
        if not args.no_display:
            import cv2

            cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
