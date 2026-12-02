"""把 asr/test_asr.py 接成語音層使用的 VoiceClient。

test_asr.py 跑在自己的虛擬環境（~/asr-project/.venv），所以這裡用子程序啟動它，
和 asr/ASRRunner.java 一樣讀取 `ASR_RESULT:` 開頭的輸出。

模型載入很慢，所以程式啟動時就開始執行 ASR，之後一直保持執行；只有在語音確認期間
才保留辨識結果，其他時間辨識到的文字直接丟掉，不寫入任何紀錄。

問完話才開始收集，而且只收「問完話之後才開始錄」的片段，避免把 Temi 或電腦唸問題的
聲音當成長者的回答。
"""
import logging
import os
import queue
from collections import deque
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Sequence

from .response_layers import MANDARIN, TAIWANESE, Speaker

logger = logging.getLogger(__name__)

RESULT_PREFIX = "ASR_RESULT:"
RECORDING_PREFIX = "ASR_RECORDING:"  # 後面是這段錄音開始的時間（time.time()）
DEFAULT_FOLLOWUP_S = 6.0
READY_TEXT = "開始持續收音"  # test_asr.py 載入模型後印出的訊息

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


class AsrProcess:
    """在背景持續執行 ASR 程式，並收集辨識結果。"""

    def __init__(self, command: Sequence[str], cwd: Optional[Path] = None):
        self._command = list(command)
        self._cwd = cwd
        self._process: Optional[subprocess.Popen] = None
        self._results: "queue.Queue[str]" = queue.Queue()
        self._listening = threading.Event()
        self._ready = threading.Event()
        self._listen_since = 0.0
        self._chunk_started: Optional[float] = None
        self._recent_output: deque = deque(maxlen=15)  # ASR 停止時印出，方便找原因

    def start(self) -> None:
        """找不到 Python 或腳本時會丟出 OSError。"""
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        self._process = subprocess.Popen(
            self._command,
            cwd=self._cwd,
            stdin=subprocess.DEVNULL,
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
            if line.startswith(RECORDING_PREFIX):
                try:
                    self._chunk_started = float(line[len(RECORDING_PREFIX):])
                except ValueError:
                    self._chunk_started = None
            elif line.startswith(RESULT_PREFIX):
                text = line[len(RESULT_PREFIX):].strip()
                # 舊版 test_asr.py 沒有印出錄音時間，這時無法判斷，只好照收
                fresh = self._chunk_started is None or self._chunk_started >= self._listen_since
                if text and fresh and self._listening.is_set():
                    self._results.put(text)
            else:
                if READY_TEXT in line:
                    self._ready.set()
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

    def begin(self) -> None:
        """開始保留辨識結果；先清掉之前留下的結果。"""
        self._drain()
        self._listen_since = time.time()
        self._listening.set()

    def end(self) -> None:
        self._listening.clear()
        self._drain()

    def next_result(self, timeout_s: float) -> Optional[str]:
        """等待下一段辨識文字；逾時回傳 None，ASR 程式已停止時丟出 RuntimeError。"""
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                return self._results.get(timeout=min(0.2, max(0.0, deadline - time.monotonic())))
            except queue.Empty:
                pass
            if not self.running:
                raise RuntimeError("語音辨識程式沒有在執行")
            if time.monotonic() >= deadline:
                return None

    def close(self) -> None:
        self._listening.clear()
        if self.running:
            self._process.terminate()
            try:
                self._process.wait(5)
            except subprocess.TimeoutExpired:
                self._process.kill()

    def _drain(self) -> None:
        while True:
            try:
                self._results.get_nowait()
            except queue.Empty:
                return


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
    followup_s: float = DEFAULT_FOLLOWUP_S,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[str, Optional[float]]:
    """問完話後呼叫：收集辨識文字，直到長者說完或時間到。

    回傳（回答文字, 第一段文字出現前經過的秒數）；沒有回答時是（"", None）。
    收到文字後 followup_s 秒內沒有新的文字就算說完。test_asr.py 收音 3 秒後才辨識，
    辨識期間不收音，所以兩段結果之間會隔好幾秒，followup_s 不能設太短。
    ASR 程式停止時丟出 RuntimeError。
    """
    asr.begin()
    started = clock()
    deadline = started + timeout_s
    texts, first_at = [], None
    try:
        while clock() < deadline:
            remaining = deadline - clock()
            text = asr.next_result(min(followup_s, remaining) if texts else remaining)
            if text is None:
                if texts:
                    break
                continue
            texts.append(text)
            if first_at is None:
                first_at = clock()
    finally:
        asr.end()
    return "".join(texts), (None if first_at is None else first_at - started)


class AsrVoiceClient:
    """實作 VoiceClient：Temi 先問話，再等長者回答。"""

    def __init__(
        self,
        asr,
        speaker: Speaker,
        followup_s: float = DEFAULT_FOLLOWUP_S,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._asr = asr
        self._speaker = speaker
        self._followup_s = followup_s
        self._clock = clock

    def confirm_voice(self, incident_time: str, location: str, language: str, timeout_s: float) -> dict:
        deadline = self._clock() + timeout_s
        self._speaker.speak(VOICE_QUESTIONS[language], language)
        transcript, latency = listen_for_answer(
            self._asr, max(0.0, deadline - self._clock()), self._followup_s, self._clock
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
