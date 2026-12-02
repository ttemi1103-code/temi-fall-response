import platform
import sys
import time

import numpy as np
import sounddevice as sd

# Apple Silicon Mac 用 MLX；Windows、Linux、Intel Mac 用 faster-whisper
USE_MLX = sys.platform == "darwin" and platform.machine() == "arm64"

if USE_MLX:
    import mlx_whisper

    MODEL = "Breeze-ASR-26-MLX-4bit"

    def transcribe(audio: np.ndarray) -> str:
        result = mlx_whisper.transcribe(audio, path_or_hf_repo=MODEL, language="zh")
        return result["text"]
else:
    from faster_whisper import WhisperModel

    # Breeze-ASR-26 轉成 CTranslate2 格式的版本；也可以改成本機資料夾路徑
    MODEL = "WizardForest/faster-whisper-Breeze-ASR-26-int8"

    print("載入模型中...", flush=True)
    model = WhisperModel(MODEL, device="cpu", compute_type="int8")

    def transcribe(audio: np.ndarray) -> str:
        segments, _ = model.transcribe(audio, language="zh")
        return "".join(segment.text for segment in segments)

sample_rate = 16000
chunk_duration = 3

print("開始持續收音，按 Ctrl+C 停止...", flush=True)

try:
    while True:
        print("正在收音...", flush=True)
        # 讓呼叫端知道這段錄音從什麼時候開始，才能丟掉錄到 Temi 自己說話的片段
        print(f"ASR_RECORDING:{time.time():.3f}", flush=True)

        audio = sd.rec(
            int(chunk_duration * sample_rate),
            samplerate=sample_rate,
            channels=1,
            dtype="float32"
        )

        sd.wait()

        print("開始辨識...", flush=True)

        # 直接辨識記憶體中的錄音，不寫入檔案
        text = transcribe(audio.flatten()).strip()

        if text:
            print(f"ASR_RESULT:{text}", flush=True)

except KeyboardInterrupt:
    print("\n停止收音。", flush=True)
