"""檢查麥克風與模型：錄音 5 秒存成 mic_check.wav，再用模型辨識同一段錄音。

python mic_check.py            用 test_asr.py 預設的 Breeze-ASR-26 辨識
python mic_check.py turbo      改用其他模型（turbo、small，或 Hugging Face 名稱）
$env:MIC_DEVICE='9'            改用 sounddevice 清單裡的其他麥克風編號

聽 mic_check.wav 就知道麥克風錄到什麼。錄音是自己的聲音，測完請刪掉，不要上傳。
"""
import os
import sys
import time
import wave

import numpy as np
import sounddevice as sd

SECONDS = 5
RATE = 16000
DEFAULT_MODEL = "WizardForest/faster-whisper-Breeze-ASR-26-int8"

device = int(os.environ["MIC_DEVICE"]) if os.environ.get("MIC_DEVICE") else None
model_name = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_MODEL

print("麥克風：", sd.query_devices(device, "input")["name"], flush=True)
input("按 Enter 後開始錄音 5 秒，請說「我腳好痛，站不起來」...")
audio = sd.rec(SECONDS * RATE, samplerate=RATE, channels=1, dtype="float32", device=device)
sd.wait()
audio = audio.flatten()
print(f"錄音結束。音量 {float(np.sqrt(np.mean(audio ** 2))):.4f}，最大值 {float(np.abs(audio).max()):.4f}")

with wave.open("mic_check.wav", "wb") as file:
    file.setnchannels(1)
    file.setsampwidth(2)
    file.setframerate(RATE)
    file.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
print("已存成 mic_check.wav，可以打開來聽")

from faster_whisper import WhisperModel  # noqa: E402

print(f"載入模型 {model_name}...", flush=True)
model = WhisperModel(model_name, device="cpu", compute_type="int8")
prompt = None if "Breeze" in model_name else "以下是繁體中文的句子。"
started = time.time()
# 不加任何過濾，看模型原本聽到什麼
segments, _ = model.transcribe(audio, language="zh", beam_size=1, initial_prompt=prompt)
for segment in segments:
    print(
        f"  「{segment.text.strip()}」 no_speech={segment.no_speech_prob:.2f} "
        f"logprob={segment.avg_logprob:.2f} 重複度={segment.compression_ratio:.2f}"
    )
print(f"辨識花了 {time.time() - started:.1f} 秒")
