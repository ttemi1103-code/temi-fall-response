"""鏡頭對位輔助：讓每次實驗的鏡頭位置都和量地板座標時一樣。

floor_map.json 和 zones.json 都是用畫面位置記錄的，鏡頭只要被碰歪一點，換算出的 Temi 座標就會跑掉。
做法：鏡頭架好、量完地板座標時，存一張「標準畫面」（現場沒有人、沒有 Temi）；之後每次架好鏡頭，
把標準畫面的輪廓疊在即時畫面上，調整腳架直到兩者重合，畫面上會顯示偏移量和「已對齊」。

對位：python -m fall_response.alignment --source "http://手機IP:4747/video"
  s：把目前畫面存成標準畫面（現場不要有人）
  m：切換「輪廓線」／「半透明疊圖」
  q：結束

標準畫面存在專案資料夾的 floor_map_reference.jpg（已列在 .gitignore，不會上傳）；
第二支手機用 --floor-map floor_map_客廳.json 時，標準畫面是 floor_map_客廳_reference.jpg。
main.py 和 floor_map 啟動時若有標準畫面，會自動比對第一張畫面，鏡頭移動時在 PowerShell 顯示警告。
"""
import argparse
import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional, Union

logger = logging.getLogger(__name__)

def reference_for(floor_map_path: Union[str, Path]) -> Path:
    """每份地板座標檔配一張標準畫面：floor_map.json → floor_map_reference.jpg。"""
    path = Path(floor_map_path)
    return path.with_name(f"{path.stem}_reference.jpg")


# 和 floor_map.DEFAULT_FLOOR_MAP 同一個資料夾（專案根目錄）；這裡不匯入 floor_map，避免循環匯入
DEFAULT_REFERENCE = reference_for(Path(__file__).resolve().parent.parent / "floor_map.json")
ALIGN_WINDOW = "Camera Alignment (s: save reference, m: mode, q: quit)"
# 門檻：平移以畫面寬度的比例計算，所以和解析度無關
MAX_SHIFT_RATIO = 0.01  # 1% 畫面寬，640 寬時約 6 像素
MAX_ROTATION_DEG = 0.5
MAX_SCALE_CHANGE = 0.01  # 1%，腳架高度或鏡頭遠近改變時會出現
WORK_WIDTH = 640  # 比對時先把畫面縮到這個寬度，速度較快
MIN_MATCHES = 12


@dataclass(frozen=True)
class Alignment:
    """即時畫面相對於標準畫面的偏移。dx、dy 是畫面寬度的比例（正值代表景物在即時畫面中往右、往下移）。"""

    dx: float
    dy: float
    rotation_deg: float  # 正值代表景物在即時畫面中逆時針轉
    scale: float  # 大於 1 代表景物變大（鏡頭靠近或拉近）
    matches: int

    @property
    def aligned(self) -> bool:
        return (
            math.hypot(self.dx, self.dy) <= MAX_SHIFT_RATIO
            and abs(self.rotation_deg) <= MAX_ROTATION_DEG
            and abs(self.scale - 1.0) <= MAX_SCALE_CHANGE
        )

    def describe(self, width: int) -> str:
        """給人看的一行說明；width 是即時畫面寬度（像素），用來換算平移像素。"""
        return (
            f"平移 ({self.dx * width:+.0f}, {self.dy * width:+.0f}) 像素、"
            f"旋轉 {self.rotation_deg:+.1f}°、大小 {(self.scale - 1) * 100:+.1f}%"
        )

    def hints(self) -> list[str]:
        """沒對齊時，告訴使用者鏡頭要往哪裡調。景物往右偏代表鏡頭要往右轉，依此類推。"""
        tips = []
        if abs(self.dx) > MAX_SHIFT_RATIO / 2:
            tips.append("鏡頭往右轉" if self.dx > 0 else "鏡頭往左轉")
        if abs(self.dy) > MAX_SHIFT_RATIO / 2:
            tips.append("鏡頭往下壓" if self.dy > 0 else "鏡頭往上抬")
        if abs(self.rotation_deg) > MAX_ROTATION_DEG / 2:
            tips.append("鏡頭順時針轉正" if self.rotation_deg < 0 else "鏡頭逆時針轉正")
        if abs(self.scale - 1.0) > MAX_SCALE_CHANGE / 2:
            tips.append("腳架往後移或升高" if self.scale > 1 else "腳架往前移或降低")
        return tips


def load_reference(path: Union[str, Path] = DEFAULT_REFERENCE):
    """讀取標準畫面；檔案不存在或讀不到時回傳 None。"""
    import cv2
    import numpy as np

    path = Path(path)
    if not path.exists():
        return None
    # cv2.imread 在 Windows 上讀不了中文路徑，改用 imdecode
    image = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        logger.warning("讀不到標準畫面：%s", path)
    return image


def save_reference(path: Union[str, Path], image) -> None:
    import cv2

    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        raise ValueError("無法把畫面存成圖片")
    Path(path).write_bytes(data.tobytes())


def _gray(image, width: int):
    import cv2

    if image.ndim == 3:
        image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    height = max(1, round(image.shape[0] * width / image.shape[1]))
    return cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA)


def measure(reference, image) -> Optional[Alignment]:
    """用特徵點比對兩張畫面，算出平移、旋轉、縮放。特徵點太少（太暗、被擋住、差太多）時回傳 None。"""
    import cv2
    import numpy as np

    width = min(WORK_WIDTH, reference.shape[1])
    ref, live = _gray(reference, width), _gray(image, width)
    orb = cv2.ORB_create(nfeatures=1500)
    ref_points, ref_desc = orb.detectAndCompute(ref, None)
    live_points, live_desc = orb.detectAndCompute(live, None)
    if ref_desc is None or live_desc is None or len(ref_points) < MIN_MATCHES or len(live_points) < MIN_MATCHES:
        return None
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    matches = sorted(matcher.match(ref_desc, live_desc), key=lambda m: m.distance)[:500]
    if len(matches) < MIN_MATCHES:
        return None
    src = np.float32([ref_points[m.queryIdx].pt for m in matches])
    dst = np.float32([live_points[m.trainIdx].pt for m in matches])
    matrix, inliers = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=3.0)
    if matrix is None or inliers is None or int(inliers.sum()) < MIN_MATCHES:
        return None
    a, b = float(matrix[0, 0]), float(matrix[1, 0])
    scale = math.hypot(a, b)
    rotation = -math.degrees(math.atan2(b, a))  # 影像 y 軸朝下，取負號讓正值代表逆時針
    # 以畫面中心的位移表示平移，旋轉、縮放就不會影響平移數值
    cx, cy = ref.shape[1] / 2, ref.shape[0] / 2
    moved_x = matrix[0, 0] * cx + matrix[0, 1] * cy + matrix[0, 2]
    moved_y = matrix[1, 0] * cx + matrix[1, 1] * cy + matrix[1, 2]
    return Alignment(
        dx=float(moved_x - cx) / width,
        dy=float(moved_y - cy) / width,
        rotation_deg=rotation,
        scale=scale,
        matches=int(inliers.sum()),
    )


def check_frames(frames: Iterable, path: Union[str, Path] = DEFAULT_REFERENCE) -> Iterator:
    """原樣傳回每一張畫面；只在第一張畫面和標準畫面比對，鏡頭移動時記錄警告。沒有標準畫面時不檢查。"""
    if not Path(path).exists():
        yield from frames
        return
    checked = False
    for frame in frames:
        if not checked:
            checked = True
            check_once(frame.image, path)
        yield frame


def check_once(image, path: Union[str, Path] = DEFAULT_REFERENCE) -> Optional[Alignment]:
    path = Path(path)
    if not path.exists():
        return None
    try:
        reference = load_reference(path)
        if reference is None:
            return None
        width = image.shape[1]
        result = measure(reference, image)
    except Exception as error:  # 對位只是提醒，出錯不能影響偵測
        logger.warning("無法和標準畫面比對：%s", error)
        return None
    if result is None:
        logger.warning("鏡頭畫面和標準畫面差太多，對不起來；請執行 python -m fall_response.alignment 對位")
    elif result.aligned:
        logger.info("鏡頭位置和標準畫面一致（%s）", result.describe(width))
    else:
        logger.warning(
            "鏡頭位置和標準畫面不同（%s），地板座標可能不準；請執行 python -m fall_response.alignment 對位",
            result.describe(width),
        )
    return result


def edges(image):
    import cv2

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    return cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)


def overlay(live, reference, mode: str = "edges"):
    """把標準畫面疊在即時畫面上。edges：標準畫面的輪廓畫成洋紅色線；blend：兩張各半透明。"""
    import cv2

    height, width = live.shape[:2]
    if reference.shape[:2] != (height, width):
        reference = cv2.resize(reference, (width, height))
    if mode == "blend":
        return cv2.addWeighted(live, 0.5, reference, 0.5, 0)
    image = live.copy()
    mask = edges(reference) > 0
    image[mask] = (255, 0, 255)
    return image


def run(source: str, path: Path) -> None:
    import cv2

    from .overlay import draw_texts
    from .video_input import VideoSource, parse_source
    from .zones import setup_frames

    reference = load_reference(path)
    mode = "edges"
    last: Optional[Alignment] = None
    frame_count = 0
    if reference is None:
        print("還沒有標準畫面。鏡頭架好、現場沒有人時，在影像視窗按 s 存下來。")
    else:
        print(f"已載入標準畫面：{path}")
        print("調整腳架和手機，讓洋紅色輪廓線和即時畫面的門框、桌腳、地上標記重合，看到「已對齊」就完成。")
    print("按 s 存新的標準畫面，m 切換輪廓線／半透明，q 或關閉視窗結束。")
    print("等待影像中……若一直沒有畫面，請在 PowerShell 按 Ctrl+C 結束。")
    video = VideoSource(parse_source(source))
    window_ready = False
    try:
        for frame in setup_frames(video):
            if not window_ready:
                cv2.namedWindow(ALIGN_WINDOW)
                window_ready = True
            width = frame.image.shape[1]
            labels = []
            if reference is None:
                image = frame.image.copy()
                labels.append(("沒有標準畫面：現場淨空後按 s 儲存", (12, 12), (0, 140, 255)))
            else:
                if frame_count % 5 == 0:  # 比對約需幾十毫秒，不用每一張都算
                    last = measure(reference, frame.image)
                frame_count += 1
                image = overlay(frame.image, reference, mode)
                if last is None:
                    labels.append(("對不起來：畫面差太多或太暗，先大致轉回原本方向", (12, 12), (0, 0, 255)))
                elif last.aligned:
                    labels.append(("已對齊，可以開始實驗", (12, 12), (0, 200, 0)))
                    labels.append((last.describe(width), (12, 42), (0, 200, 0)))
                else:
                    labels.append(("未對齊：" + "、".join(last.hints() or ["微調鏡頭"]), (12, 12), (0, 0, 255)))
                    labels.append((last.describe(width), (12, 42), (0, 0, 255)))
            mode_text = "輪廓線" if mode == "edges" else "半透明疊圖"
            labels.append((f"顯示：{mode_text}（m 切換）  s：存標準畫面  q：結束", (12, image.shape[0] - 34), (255, 255, 255)))
            draw_texts(image, labels)
            cv2.imshow(ALIGN_WINDOW, image)
            key = cv2.waitKey(1 if video.is_live else 30) & 0xFF
            if key == ord("s"):
                save_reference(path, frame.image)
                reference = frame.image.copy()
                last = None
                frame_count = 0
                print(f"已存成標準畫面：{path}（鏡頭重新架設、重新量地板座標後要再存一次）")
            elif key == ord("m"):
                mode = "blend" if mode == "edges" else "edges"
            elif key == ord("q"):
                break
            elif cv2.getWindowProperty(ALIGN_WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                break
    except KeyboardInterrupt:
        pass
    finally:
        video.close()
        cv2.destroyAllWindows()


def main() -> None:
    parser = argparse.ArgumentParser(description="鏡頭對位：把標準畫面疊在即時畫面上，讓每次實驗鏡頭位置都一樣")
    parser.add_argument("--source", default="0", help="鏡頭編號或手機串流網址")
    parser.add_argument(
        "--floor-map", help="對應的地板座標檔；第二支手機用 floor_map_客廳.json 時加上，標準畫面會用 floor_map_客廳_reference.jpg"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run(args.source, reference_for(args.floor_map) if args.floor_map else DEFAULT_REFERENCE)


if __name__ == "__main__":
    main()
