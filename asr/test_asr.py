"""語音辨識。

python test_asr.py              持續收音辨識，按 Ctrl+C 停止（單獨測試、ASRRunner.java 使用）
python test_asr.py --on-demand  等指令才收音（跌倒應變流程使用，見 fall_response/asr_voice.py）

--on-demand 模式從標準輸入讀「LISTEN <編號> <秒數>」，收到後才開始錄音、辨識，依序印出
ASR_WINDOW:<編號>、ASR_RESULT:<文字>（有辨識到才印）、ASR_DONE:<編號>。
問完話才開始錄，所以不會錄到問話的聲音，也不會因為正在辨識上一段而漏掉長者的回答。
"""
import os
import platform
import sys
import time

import numpy as np
import sounddevice as sd

# Apple Silicon Mac 用 MLX；Windows、Linux、Intel Mac 用 faster-whisper
USE_MLX = sys.platform == "darwin" and platform.machine() == "arm64"

# 安靜或只有雜音時，Whisper 類模型常會「生出」影片字幕常見的句子。
# 在跌倒流程裡這會被當成長者有回應，所以下面用幾道檢查把它們擋掉。
MIN_VOLUME = 0.01  # 錄音中最大聲的 0.1 秒（RMS）低於這個值就當作沒人說話；麥克風太小聲時可調低
MAX_NO_SPEECH_PROB = 0.6  # 模型判斷「這段沒有語音」的機率高於這個值就丟掉
MIN_AVG_LOGPROB = -1.0  # 模型對這段文字的把握太低就丟掉
MAX_COMPRESSION_RATIO = 2.4  # 同一句不停重複時這個值會變大，超過就丟掉
HALLUCINATIONS = ("謝謝大家", "謝謝觀看", "謝謝收看", "訂閱", "點贊", "按讚", "字幕", "加油")


def is_hallucination(text: str) -> bool:
    return any(phrase in text for phrase in HALLUCINATIONS)


if USE_MLX:
    import mlx_whisper

    MODEL = "Breeze-ASR-26-MLX-4bit"

    def transcribe(audio: np.ndarray) -> str:
        result = mlx_whisper.transcribe(
            audio, path_or_hf_repo=MODEL, language="zh", condition_on_previous_text=False
        )
        return "".join(
            segment["text"]
            for segment in result["segments"]
            if segment["no_speech_prob"] <= MAX_NO_SPEECH_PROB and not is_hallucination(segment["text"])
        )
else:
    from faster_whisper import WhisperModel

    # 預設是 Breeze-ASR-26（台語為主）轉成 CTranslate2 格式的版本。
    # 可以用環境變數 ASR_MODEL 換模型，例如 turbo（較快）、small（最快、較不準），或本機資料夾路徑
    MODEL = os.environ.get("ASR_MODEL", "WizardForest/faster-whisper-Breeze-ASR-26-int8")
    # OpenAI 原版模型常輸出簡體字，給一句繁體提示讓它改用繁體
    PROMPT = None if "Breeze" in MODEL else "以下是繁體中文的句子。"

    print(f"載入模型中（{MODEL}）...", flush=True)
    model = WhisperModel(MODEL, device="cpu", compute_type="int8")

    def keep(segment) -> bool:
        return (
            segment.no_speech_prob <= MAX_NO_SPEECH_PROB
            and segment.avg_logprob >= MIN_AVG_LOGPROB
            and segment.compression_ratio <= MAX_COMPRESSION_RATIO
            and not is_hallucination(segment.text)
        )

    def transcribe(audio: np.ndarray) -> str:
        segments, _ = model.transcribe(
            audio,
            language="zh",
            beam_size=1,  # 預設是 5，改成 1 在 CPU 上快很多
            vad_filter=True,  # 先用語音偵測切掉沒有人聲的部分
            condition_on_previous_text=False,
            initial_prompt=PROMPT,
            repetition_penalty=1.2,  # 避免同一句話一直重複
            no_repeat_ngram_size=4,
        )
        return "".join(segment.text for segment in segments if keep(segment))

sample_rate = 16000
# 持續收音模式每段錄音的秒數；太短容易把一句話切斷，可用環境變數 ASR_CHUNK_SECONDS 調整
chunk_duration = float(os.environ.get("ASR_CHUNK_SECONDS", "4"))


def loudest_volume(audio: np.ndarray) -> float:
    """每 0.1 秒算一次音量，取最大聲的一段；只說了一下子的話，整段平均會被安靜的部分拉低。"""
    frame = sample_rate // 10
    usable = len(audio) // frame * frame
    if usable == 0:
        return 0.0
    frames = audio[:usable].reshape(-1, frame)
    return float(np.sqrt(np.mean(frames ** 2, axis=1)).max())


def record_and_transcribe(seconds: float) -> str:
    print("正在收音...", flush=True)
    print(f"ASR_RECORDING:{time.time():.3f}", flush=True)
    audio = sd.rec(int(seconds * sample_rate), samplerate=sample_rate, channels=1, dtype="float32")
    sd.wait()
    audio = audio.flatten()

    volume = loudest_volume(audio)
    if volume < MIN_VOLUME:
        print(f"音量 {volume:.4f}，太小聲，視為沒人說話", flush=True)
        return ""

    print(f"音量 {volume:.4f}，開始辨識...", flush=True)
    started = time.time()
    # 直接辨識記憶體中的錄音，不寫入檔案
    text = transcribe(audio).strip()
    print(f"辨識花了 {time.time() - started:.1f} 秒", flush=True)
    return text


def run_on_demand() -> None:
    print("ASR_READY 等待收音指令", flush=True)
    for line in sys.stdin:
        parts = line.split()
        if len(parts) != 3 or parts[0] != "LISTEN":
            continue
        window, seconds = parts[1], float(parts[2])
        print(f"ASR_WINDOW:{window}", flush=True)
        text = record_and_transcribe(seconds)
        if text:
            print(f"ASR_RESULT:{text}", flush=True)
        print(f"ASR_DONE:{window}", flush=True)


def run_continuous() -> None:
    print("ASR_READY", flush=True)
    print("開始持續收音，按 Ctrl+C 停止...", flush=True)
    while True:
        text = record_and_transcribe(chunk_duration)
        if text:
            print(f"ASR_RESULT:{text}", flush=True)


try:
    if "--on-demand" in sys.argv:
        run_on_demand()
    else:
        run_continuous()
except KeyboardInterrupt:
    print("\n停止收音。", flush=True)
