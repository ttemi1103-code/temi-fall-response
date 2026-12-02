"""跌倒區域與觀察點：依鏡頭看到的跌倒位置，選出 Temi 要前往的觀察點。

區域以畫面比例（0～1）儲存，換解析度也能使用；每個區域對應一個 Temi 上已儲存的地點。
設定區域：python -m fall_response.zones --source 0
"""
import argparse
import itertools
import json
import logging
import math
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional, Sequence, Union

logger = logging.getLogger(__name__)

DEFAULT_ZONES = Path(__file__).resolve().parent.parent / "zones.json"
SETUP_WINDOW = "Fall Zones (drag: add, z: undo, s: save, q: quit)"


NOT_FLOOR_MARK = "-"  # 框選時觀察點輸入這個，代表這裡不是地面（沙發、床）


@dataclass(frozen=True)
class Zone:
    name: str  # 跌倒區域，例如「沙發前」
    location: str  # Temi 上儲存的觀察點，需和 temi_config.json 的 routes 一致；不是地面時為空字串
    rect: tuple[float, float, float, float]  # 左、上、右、下，畫面比例 0～1
    floor: bool = True  # False 代表沙發、床等可以躺的地方，在這裡躺著不算倒在地上

    def distance(self, x: float, y: float) -> float:
        left, top, right, bottom = self.rect
        dx = max(left - x, 0.0, x - right)
        dy = max(top - y, 0.0, y - bottom)
        return math.hypot(dx, dy)

    @property
    def area(self) -> float:
        left, top, right, bottom = self.rect
        return (right - left) * (bottom - top)


def load_zones(path: Union[str, Path] = DEFAULT_ZONES) -> list[Zone]:
    """檔案不存在時回傳空清單，代表尚未設定區域。"""
    path = Path(path)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        zones = []
        for item in data.get("zones", []):
            rect = tuple(float(value) for value in item["rect"])
            left, top, right, bottom = rect
            if not (0.0 <= left < right <= 1.0 and 0.0 <= top < bottom <= 1.0):
                raise ValueError(f"區域「{item['name']}」的範圍不正確")
            if item.get("floor", True):
                zones.append(Zone(item["name"], item.get("location") or item["name"], rect))
            else:
                zones.append(Zone(item["name"], "", rect, floor=False))
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"區域設定檔格式錯誤：{path}（{error}）") from None
    return zones


def save_zones(path: Union[str, Path], zones: Sequence[Zone]) -> None:
    items = []
    for zone in zones:
        item = {"name": zone.name, "location": zone.location, "rect": [round(value, 4) for value in zone.rect]}
        if not zone.floor:
            item = {"name": zone.name, "floor": False, "rect": item["rect"]}
        items.append(item)
    data = {"zones": items}
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def locate(zones: Sequence[Zone], x: float, y: float) -> Optional[tuple[Zone, bool]]:
    """回傳位置所在的區域；不在任何區域內時回傳最近的區域。第二個值表示是否在區域內。"""
    if not zones:
        return None
    inside = [zone for zone in zones if zone.distance(x, y) == 0.0]
    if inside:
        return min(inside, key=lambda zone: zone.area), True  # 區域重疊時選範圍較小、較精確的
    return min(zones, key=lambda zone: zone.distance(x, y)), False


def observation_zones(zones: Sequence[Zone]) -> list[Zone]:
    """有對應 Temi 觀察點的跌倒區域（排除沙發、床等不是地面的區域）。"""
    return [zone for zone in zones if zone.floor]


def hips_on_floor(zones: Sequence[Zone], pose, frame_size: Optional[tuple[int, int]]) -> bool:
    """人是不是在地面上，用來判斷「在地上停留過久」。

    有框選「不是地面」的區域時：整個畫面都算地面，只排除沙發、床等區域。
    沒有時：只有框選的跌倒區域算地面。
    """
    from .models import LEFT_HIP, RIGHT_HIP

    if not zones or pose is None or not frame_size:
        return False
    if not (pose.visible(LEFT_HIP) and pose.visible(RIGHT_HIP)):
        return False
    x, y = pose.hip_mid
    width, height = frame_size
    u, v = x / width, y / height
    not_floor = [zone for zone in zones if not zone.floor]
    if not_floor:
        return not any(zone.distance(u, v) == 0.0 for zone in not_floor)
    return any(zone.distance(u, v) == 0.0 for zone in zones)


class ZonePlanner:
    """實作 incident.ObservationPlanner。"""

    def __init__(self, zones: Sequence[Zone], fallback: str):
        self._zones = observation_zones(zones)
        self._fallback = fallback

    def choose(self, event) -> str:
        if not self._zones or event.frame_size is None or event.position_px is None:
            logger.warning("沒有可用的跌倒區域或跌倒位置，前往預設觀察點「%s」", self._fallback)
            return self._fallback
        width, height = event.frame_size
        x, y = event.position_px
        zone, inside = locate(self._zones, x / width, y / height)
        if inside:
            logger.warning("跌倒位置在「%s」，派往觀察點「%s」", zone.name, zone.location)
        else:
            logger.warning("跌倒位置不在任何區域內，改用最近的「%s」，派往觀察點「%s」", zone.name, zone.location)
        return zone.location


def setup_frames(video) -> Iterator:
    """即時來源持續更新畫面；照片或影片只取第一張，讓使用者有時間框選。"""
    frames = video.frames()
    if video.is_live:
        return frames
    first = next(frames, None)
    if first is None:
        raise ValueError(f"無法從 {video.source} 讀到畫面")
    return itertools.repeat(first)


def ask_zone(ask, index: int, last_location: str) -> tuple[str, str]:
    """問區域名稱和觀察點，直接按 Enter 就用預設值。回傳（名稱, 觀察點），觀察點為 "-" 代表不是地面。"""
    name = ask(f"[1/2] 區域名稱，只是給你看的標籤，例如 沙發前（直接按 Enter = 區域{index}）：").strip() or f"區域{index}"
    default = last_location or name
    location = ask(
        f"[2/2] Temi 要去的地點，要和 Temi 上儲存的地點同名，例如 livingroom"
        f"（直接按 Enter = {default}；輸入 {NOT_FLOOR_MARK} 表示這裡不是地面，例如沙發、床）："
    ).strip() or default
    return name, location


def make_zone(name: str, location: str, corners, size: tuple[int, int]) -> Zone:
    (x1, y1), (x2, y2) = corners
    width, height = size
    rect = (min(x1, x2) / width, min(y1, y2) / height, max(x1, x2) / width, max(y1, y2) / height)
    rect = tuple(min(max(value, 0.0), 1.0) for value in rect)
    if location == NOT_FLOOR_MARK:
        return Zone(name, "", rect, floor=False)
    return Zone(name, location, rect)


class BackgroundQuestion:
    """在背景執行緒用 input() 問問題，主迴圈照常更新影像視窗，視窗才不會「沒有回應」轉圈圈。"""

    def __init__(self, func, *args):
        self.result = None
        self.error: Optional[BaseException] = None
        self._thread = threading.Thread(target=self._run, args=(func, args), daemon=True)
        self._thread.start()

    def _run(self, func, args) -> None:
        try:
            self.result = func(*args)
        except BaseException as error:  # EOFError、KeyboardInterrupt 等
            self.error = error

    @property
    def done(self) -> bool:
        return not self._thread.is_alive()


def setup(source: str, path: Path) -> None:
    import cv2

    from .overlay import draw_texts, draw_zones
    from .video_input import VideoSource, parse_source

    zones = load_zones(path)
    drag = {"start": None, "end": None, "done": None}

    def on_mouse(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN:
            drag["start"] = drag["end"] = (x, y)
        elif event == cv2.EVENT_MOUSEMOVE and drag["start"]:
            drag["end"] = (x, y)
        elif event == cv2.EVENT_LBUTTONUP and drag["start"]:
            drag["done"], drag["start"] = (drag["start"], (x, y)), None

    print("在畫面上拖曳滑鼠框出區域，放開後到這個 PowerShell 視窗輸入名稱（直接按 Enter 用預設值），每新增一個就會自動儲存。")
    print("按 z 移除上一個；全部框完後關閉影像視窗，或在這裡按 Ctrl+C 結束。")
    print("等待影像中……若一直沒有畫面，請在 PowerShell 按 Ctrl+C 結束。")
    video = VideoSource(parse_source(source))
    window_ready = False
    question = None  # 正在問名稱時為 (BackgroundQuestion, 框的兩角, 畫面大小)
    last_location = ""
    try:
        for frame in setup_frames(video):
            if not window_ready:
                # 收到第一張畫面才開視窗，否則等待連線時視窗會顯示「沒有回應」
                cv2.namedWindow(SETUP_WINDOW)
                cv2.setMouseCallback(SETUP_WINDOW, on_mouse)
                window_ready = True
            height, width = frame.image.shape[:2]
            image = frame.image.copy()
            draw_zones(image, zones)
            if question:
                (x1, y1), (x2, y2) = question[1]
                cv2.rectangle(image, (x1, y1), (x2, y2), (0, 200, 255), 2)
                draw_texts(image, [("請到 PowerShell 視窗輸入名稱，按 Enter 用預設值", (10, 10), (0, 255, 255))])
            elif drag["start"]:
                cv2.rectangle(image, drag["start"], drag["end"], (0, 200, 255), 2)
            cv2.imshow(SETUP_WINDOW, image)
            key = cv2.waitKey(1 if video.is_live else 30) & 0xFF

            if question and question[0].done:
                asked, corners, size = question
                question = None
                if isinstance(asked.error, KeyboardInterrupt):
                    raise KeyboardInterrupt
                if asked.result:
                    name, location = asked.result
                    zone = make_zone(name, location, corners, size)
                    zones.append(zone)
                    if zone.floor:
                        last_location = location
                    # 立刻存檔：輸入法或視窗焦點常讓按鍵收不到，不能只靠按 s 儲存
                    save_zones(path, zones)
                    target = zone.location if zone.floor else "不是地面"
                    print(f"已新增並儲存：{name} → {target}（共 {len(zones)} 個區域）")
                    print("可以繼續在影像視窗框下一個區域。")
            if drag["done"]:
                corners = drag["done"]
                drag["done"] = None
                (x1, y1), (x2, y2) = corners
                if question is None and abs(x2 - x1) > 10 and abs(y2 - y1) > 10:
                    print()
                    question = (BackgroundQuestion(ask_zone, input, len(zones) + 1, last_location), corners, (width, height))
            if question:
                pass  # 輸入名稱時不處理按鍵，避免誤刪
            elif key == ord("z") and zones:
                removed = zones.pop()
                save_zones(path, zones)
                print(f"已移除並儲存：{removed.name}（共 {len(zones)} 個區域）")
            elif key in (ord("s"), ord("q")):
                break
            if cv2.getWindowProperty(SETUP_WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                break  # 使用者按 × 關閉視窗
    except KeyboardInterrupt:
        pass
    finally:
        print(f"目前共有 {len(zones)} 個區域，存在 {path}")
        video.close()
        cv2.destroyAllWindows()


def main() -> None:
    parser = argparse.ArgumentParser(description="在鏡頭畫面上框出跌倒區域，並設定對應的 Temi 觀察點")
    parser.add_argument("--source", default="0", help="鏡頭編號、手機串流網址，或現場固定鏡頭拍的照片／影片")
    parser.add_argument("--zones", default=str(DEFAULT_ZONES), help="區域設定檔路徑")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    setup(args.source, Path(args.zones))


if __name__ == "__main__":
    main()
