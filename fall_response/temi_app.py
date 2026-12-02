"""透過 Temi 上的 Java App（Temi SDK）派遣 Temi，並等待 App 回報抵達。

App 端要加入 temi_app/FallResponseServer.java，安裝方式見 temi_app/README.md。
電腦和 Temi 要連同一個 Wi-Fi。

列出 Temi 上的地點：python -m fall_response.temi_app --url http://TemiIP:8080 --list（不會移動）
直接派遣測試：      python -m fall_response.temi_app --url http://TemiIP:8080 --go vr（Temi 會移動）
依座標派遣（需要 temi_app/near_person/ 版本的 App）：
  查 Temi 目前座標：--position（不會移動）；依座標派遣：--go-xy 1.5,2.0,0（Temi 會移動）
"""
import argparse
import json
import logging
import time
import urllib.error
import urllib.request
from typing import Callable, Iterable, Optional

logger = logging.getLogger(__name__)

ARRIVED = "complete"
ABORTED = "abort"
MIN_REQUEST_TIMEOUT_S = 0.5


class TemiAppError(RuntimeError):
    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status  # App 回傳的 HTTP 狀態碼；連不上時為 None


class TemiAppController:
    """實作 incident.RobotController。"""

    confirms_arrival = True

    def __init__(
        self,
        base_url: str,
        poll_s: float = 0.5,
        request_timeout_s: float = 5.0,
        opener: Callable = urllib.request.urlopen,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._base_url = base_url.rstrip("/")
        self._poll_s = poll_s
        self._request_timeout_s = request_timeout_s
        self._opener = opener
        self._clock = clock
        self._sleep = sleep

    def locations(self) -> list:
        return list(self._request("GET", "/locations").get("locations", []))

    def prepare(self, locations: Iterable[str]) -> None:
        """啟動時確認所有觀察點都存在 Temi 上，名稱有誤時立刻報錯。"""
        available = self.locations()
        known = {name.lower() for name in available}
        missing = [name for name in locations if name.lower() not in known]
        if missing:
            raise TemiAppError(
                f"Temi 上沒有地點：{'、'.join(missing)}，目前有：{'、'.join(available) or '（無）'}"
            )
        logger.info("已確認 Temi 上的觀察點：%s", "、".join(sorted(set(locations))))

    def dispatch(self, location: str, timeout_s: Optional[float] = None) -> str:
        """只送出派遣，回傳這次派遣的編號。"""
        result = self._request("POST", "/goto", {"location": location}, timeout_s)
        logger.warning("派遣 Temi 前往 %s（Java App）", location)
        return str(result.get("request_id", ""))

    def go_to(self, location: str, timeout_s: float) -> bool:
        """送出派遣後等待 Temi 回報；抵達回傳 True，時間到仍未抵達回傳 False，一定在 timeout_s 內返回。"""
        deadline = self._clock() + timeout_s
        request_id = self.dispatch(location, timeout_s)
        return self._wait_arrival(request_id, location, deadline)

    def position(self, timeout_s: float = 2.0) -> tuple[float, float]:
        """Temi 目前的地圖座標（公尺）。需要 temi_app/near_person/ 版本的 App。"""
        x, y, _ = self.pose(timeout_s)
        return x, y

    def pose(self, timeout_s: float = 2.0) -> tuple[float, float, float]:
        """Temi 目前的地圖座標（公尺）和面向（弧度）。"""
        result = self._request("GET", "/position", timeout_s=timeout_s)
        try:
            return float(result["x"]), float(result["y"]), float(result.get("yaw", 0.0))
        except (KeyError, TypeError, ValueError):
            raise TemiAppError("Temi App /position 回傳的格式不正確") from None

    def supports_position(self) -> bool:
        """App 是否為支援座標派遣的版本。Temi 剛開機還沒回報位置時（503）也算支援。"""
        try:
            self.pose()
        except TemiAppError as error:
            if error.status == 404:
                return False
            if error.status is None:
                raise
        return True

    def dispatch_position(self, x: float, y: float, yaw: float) -> str:
        """只送出依座標派遣，不等待抵達，回傳派遣編號。"""
        result = self._request("POST", "/goto_position", {"x": x, "y": y, "yaw": yaw})
        logger.warning("派遣 Temi 前往座標 (%.2f, %.2f)（Java App）", x, y)
        return str(result.get("request_id", ""))

    def go_to_position(self, x: float, y: float, yaw: float, timeout_s: float) -> bool:
        """依地圖座標派遣（yaw 為弧度），回傳規則和 go_to() 相同。需要 temi_app/near_person/ 版本的 App。"""
        deadline = self._clock() + timeout_s
        result = self._request("POST", "/goto_position", {"x": x, "y": y, "yaw": yaw}, timeout_s)
        label = f"({x:.2f}, {y:.2f})"
        logger.warning("派遣 Temi 前往座標 %s（Java App）", label)
        return self._wait_arrival(str(result.get("request_id", "")), label, deadline)

    def _wait_arrival(self, request_id: str, location: str, deadline: float) -> bool:
        last_status = None
        while True:
            remaining = deadline - self._clock()
            if remaining <= 0:
                logger.error("等待 Temi 抵達 %s 逾時（最後狀態：%s）", location, last_status)
                return False
            self._sleep(min(self._poll_s, remaining))
            remaining = deadline - self._clock()
            if remaining <= 0:
                continue
            state = self._request("GET", "/status", timeout_s=remaining)
            if str(state.get("request_id")) != request_id:
                raise TemiAppError("Temi 收到了另一個派遣指令，這次派遣已被取代")
            status = state.get("status")
            if status != last_status:
                logger.info("Temi 導航狀態：%s %s", status, state.get("description") or "")
                last_status = status
            if status == ARRIVED:
                logger.warning("Temi 已抵達 %s", location)
                return True
            if status == ABORTED:
                raise TemiAppError(f"Temi 導航中止：{state.get('description') or '原因不明'}")

    def stop(self) -> None:
        self._request("POST", "/stop")

    def _request(self, method: str, path: str, body=None, timeout_s: Optional[float] = None) -> dict:
        timeout = self._request_timeout_s if timeout_s is None else min(self._request_timeout_s, timeout_s)
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            self._base_url + path, data=data, method=method, headers={"Content-Type": "application/json"}
        )
        try:
            with self._opener(request, timeout=max(timeout, MIN_REQUEST_TIMEOUT_S)) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            try:
                message = json.loads(error.read().decode("utf-8")).get("error")
            except (ValueError, OSError):
                message = None
            raise TemiAppError(f"Temi App {path} 失敗：{message or f'HTTP {error.code}'}", error.code) from None
        except urllib.error.URLError as error:
            raise TemiAppError(f"無法連線 Temi App（{self._base_url}）：{error.reason}") from None
        except TimeoutError:
            raise TemiAppError(f"連線 Temi App 逾時（{self._base_url}）") from None
        except ValueError:
            raise TemiAppError(f"Temi App {path} 回傳的不是 JSON") from None


def parse_position(text: str) -> tuple[float, float, float]:
    """把命令列的 "x,y,yaw" 轉成數字。"""
    try:
        x, y, yaw = (float(value) for value in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("格式是 x,y,yaw，例如 1.5,2.0,0") from None
    return x, y, yaw


def main() -> None:
    parser = argparse.ArgumentParser(description="測試 Temi Java App 連線與派遣")
    parser.add_argument("--url", required=True, help="Temi App 的網址，例如 http://192.168.50.20:8080")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="列出 Temi 上的地點，不會移動 Temi")
    group.add_argument("--go", metavar="地點", help="派遣 Temi 並等待抵達（Temi 會移動）")
    group.add_argument("--stop", action="store_true", help="讓 Temi 停止移動")
    group.add_argument("--position", action="store_true", help="顯示 Temi 目前的地圖座標，不會移動 Temi")
    group.add_argument("--go-xy", metavar="x,y,yaw", type=parse_position, help="依地圖座標派遣（Temi 會移動）")
    parser.add_argument("--timeout", type=float, default=120.0, help="--go 最多等待幾秒")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    controller = TemiAppController(args.url)
    try:
        if args.list:
            for name in controller.locations():
                print(name)
        elif args.stop:
            controller.stop()
            print("已要求 Temi 停止")
        elif args.position:
            x, y = controller.position()
            print(f"Temi 目前在 x={x:.2f}, y={y:.2f}")
        else:
            started = time.monotonic()
            if args.go_xy:
                arrived = controller.go_to_position(*args.go_xy, args.timeout)
            else:
                arrived = controller.go_to(args.go, args.timeout)
            elapsed = time.monotonic() - started
            print(f"已抵達，花了 {elapsed:.1f} 秒" if arrived else f"{elapsed:.0f} 秒內沒有抵達")
    except TemiAppError as error:
        logger.error("%s", error)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
