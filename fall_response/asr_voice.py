"""把 asr/test_asr.py 接成語音層使用的 VoiceClient。

test_asr.py 跑在自己的虛擬環境（~/asr-project/.venv），所以這裡用子程序以 --on-demand 模式
啟動它。模型載入很慢，所以程式啟動時就啟動 ASR，之後一直保持執行，但平常不收音；
問完話才送出「LISTEN <編號> <秒數>」請它錄音並辨識，結果用 ASR_RESULT:、ASR_DONE: 讀回。

問完話才開始錄，所以不會錄到 Temi 或電腦唸問題的聲音；也不會像持續收音那樣，
長者剛好在 ASR 辨識上一段的空檔回答而整句漏掉。
"""
import logging
import os
import queue
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, Optional, Sequence

from .response_layers import MANDARIN, TAIWANESE, Speaker

logger = logging.getLogger(__name__)

READY_PREFIX = "ASR_READY"
WINDOW_PREFIX = "ASR_WINDOW:"
RESULT_PREFIX = "ASR_RESULT:"
DONE_PREFIX = "ASR_DONE:"
DEFAULT_WINDOW_S = 6.0  # 每次收音的秒數；長者通常問完就回答，6 秒足夠說一句話
MIN_WINDOW_S = 2.0  # 剩下的時間比這個短就不再收音

# 台語文字請由會說台語的組員確認，並依實際使用的語音服務調整寫法
VOICE_QUESTIONS = {
    MANDARIN: "您還好嗎？哪裡會痛？可以自己站起來嗎？",
    TAIWANESE: "你敢有按怎？佗位咧疼？敢會當家己徛起來？",
}


def default_asr_python() -> Path:
    venv = Path.home() / "asr-project" / ".venv"
    return venv / "Scripts" / "python.exe" if os.name == "nt" else venv / "bin" / "python"


def default_asr_script() -> Path:
    return Path.home() / "asr-project" / "test_asr.py"


def asr_command(python, script) -> list[str]:
    return [str(python), "-u", str(script), "--on-demand"]


class AsrProcess:
    """在背景執行 test_asr.py --on-demand，需要時請它收音一次並取回辨識結果。"""

    def __init__(self, command: Sequence[str], cwd: Optional[Path] = None):
        self._command = list(command)
        self._cwd = cwd
        self._process: Optional[subprocess.Popen] = None
        self._events: "queue.Queue[tuple[str, Optional[str]]]" = queue.Queue()  # (收音編號, 文字；None 代表結束)
        self._ready = threading.Event()
        self._window: Optional[str] = None
        self._next_window = 0
        self._recent_output: deque = deque(maxlen=15)  # ASR 停止時印出，方便找原因

    def start(self) -> None:
        """找不到 Python 或腳本時會丟出 OSError。"""
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        self._process = subprocess.Popen(
            self._command,
            cwd=self._cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        threading.Thread(target=self._read_output, daemon=True, name="asr-reader").start()

    def _read_output(self) -> None:
        for line in self._process.stdout:
            line = line.strip()
            if line.startswith(READY_PREFIX):
                self._ready.set()
            elif line.startswith(WINDOW_PREFIX):
                self._window = line[len(WINDOW_PREFIX):].strip()
            elif line.startswith(RESULT_PREFIX):
                text = line[len(RESULT_PREFIX):].strip()
                if text and self._window is not None:
                    self._events.put((self._window, text))
            elif line.startswith(DONE_PREFIX):
                self._events.put((line[len(DONE_PREFIX):].strip(), None))
                self._window = None
            else:
                self._recent_output.append(line)
                logger.debug("[ASR] %s", line)
        code = self._process.wait()
        if code == 0 or not self._recent_output:
            logger.warning("ASR 程式已結束，結束代碼：%s", code)
        else:
            logger.warning("ASR 程式已結束，結束代碼：%s。最後的輸出：\n%s", code, "\n".join(self._recent_output))

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def wait_ready(self, timeout_s: float) -> bool:
        return self._ready.wait(timeout_s)

    def listen(self, seconds: float) -> str:
        """請 ASR 現在開始收音 seconds 秒，回傳這次收音的編號；ASR 已停止時丟出 RuntimeError。"""
        self._next_window += 1
        window = str(self._next_window)
        try:
            self._process.stdin.write(f"LISTEN {window} {seconds:.1f}\n")
            self._process.stdin.flush()
        except (AttributeError, OSError, ValueError) as error:
            raise RuntimeError("語音辨識程式沒有在執行") from error
        return window

    def wait_window(self, window: str, timeout_s: float) -> tuple[list[str], bool]:
        """等這次收音的辨識結果；回傳（文字, 是否已辨識完）。ASR 已停止時丟出 RuntimeError。"""
        texts = []
        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return texts, False
            try:
                got, text = self._events.get(timeout=min(0.2, remaining))
            except queue.Empty:
                if not self.running:
                    raise RuntimeError("語音辨識程式沒有在執行")
                continue
            if got != window:
                continue  # 之前逾時沒等到的收音，結果已經過時
            if text is None:
                return texts, True
            texts.append(text)

    def close(self) -> None:
        if self._process is None:
            return
        try:
            self._process.stdin.close()
        except OSError:
            pass
        if self.running:
            self._process.terminate()
            try:
                self._process.wait(5)
            except subprocess.TimeoutExpired:
                self._process.kill()


# 依序比對，較長的詞放前面，避免「膝蓋」被當成「膝」
BODY_PARTS = (
    "脖子", "肩膀", "手臂", "手肘", "手腕", "胸口", "屁股", "髖關節", "大腿", "膝蓋", "小腿", "腳踝",
    "頭", "手", "胸", "背", "腰", "臀", "膝", "腳",
)
NO_PAIN = ("不痛", "沒痛", "沒有痛", "不會痛")
CANNOT_STAND = ("站不起來", "站不起", "起不來", "爬不起來", "沒辦法站", "不能站", "動不了")
CAN_STAND = ("站得起來", "可以站", "能站", "起得來", "可以自己起來")
NO_HELP = ("不用幫", "不需要幫", "不用了", "沒事")
NEEDS_HELP = ("救命", "幫我", "幫忙", "叫人", "救護車", "快來")


def extract_details(transcript: str) -> dict:
    """用關鍵字整理長者描述；之後改由 LLM 整理。只記錄長者說了什麼，不判斷傷勢。"""
    return {
        "pain_location": _pain_location(transcript),
        "can_stand_up": _match(transcript, CANNOT_STAND, CAN_STAND),
        "needs_help": _match(transcript, NO_HELP, NEEDS_HELP),
    }


def _pain_location(text: str) -> Optional[str]:
    if not any(word in text for word in ("痛", "疼")) or any(word in text for word in NO_PAIN):
        return None
    found, remaining = [], text
    for part in BODY_PARTS:
        index = remaining.find(part)
        if index < 0:
            continue
        side = remaining[index - 1] if index > 0 and remaining[index - 1] in "左右" else ""
        found.append((index, side + part))
        remaining = remaining.replace(part, "＿" * len(part))
    return "、".join(name for _, name in sorted(found)) or None


def _match(text: str, false_words: Sequence[str], true_words: Sequence[str]) -> Optional[bool]:
    """先比對否定說法，因為「不用幫忙」也包含「幫忙」；都沒對到就是 None（未取得）。"""
    if any(word in text for word in false_words):
        return False
    if any(word in text for word in true_words):
        return True
    return None


def listen_for_answer(
    asr,
    timeout_s: float,
    window_s: float = DEFAULT_WINDOW_S,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[str, Optional[float]]:
    """問完話後呼叫：請 ASR 收音並辨識，沒聽到就再收一次，直到聽到回答或時間到。

    回傳（回答文字, 問完話到取得文字經過的秒數）；沒有回答時是（"", None）。
    timeout_s 包含收音和辨識的時間，CPU 辨識慢時要留夠時間。ASR 程式停止時丟出 RuntimeError。
    """
    started = clock()
    deadline = started + timeout_s
    while deadline - clock() >= MIN_WINDOW_S:
        window = asr.listen(min(window_s, deadline - clock()))
        texts, _ = asr.wait_window(window, max(0.0, deadline - clock()))
        if texts:
            return "".join(texts), clock() - started
    return "", None


class AsrVoiceClient:
    """實作 VoiceClient：Temi 先問話，再等長者回答。"""

    def __init__(
        self,
        asr,
        speaker: Speaker,
        window_s: float = DEFAULT_WINDOW_S,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._asr = asr
        self._speaker = speaker
        self._window_s = window_s
        self._clock = clock

    def confirm_voice(self, incident_time: str, location: str, language: str, timeout_s: float) -> dict:
        deadline = self._clock() + timeout_s
        self._speaker.speak(VOICE_QUESTIONS[language], language)
        transcript, latency = listen_for_answer(
            self._asr, max(0.0, deadline - self._clock()), self._window_s, self._clock
        )
        if not transcript:
            return {"responded": False, "language": language}
        return {
            "responded": True,
            "transcript": transcript,
            **extract_details(transcript),
            "language": language,
            "response_latency_s": round(latency, 2),
        }
