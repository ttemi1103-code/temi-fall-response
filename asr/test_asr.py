import sounddevice as sd
import soundfile as sf
import mlx_whisper
import numpy as np

MODEL = "Breeze-ASR-26-MLX-4bit"

sample_rate = 16000
chunk_duration = 3

print("開始持續收音，按 Ctrl+C 停止...", flush=True)

try:
    while True:
        print("正在收音...", flush=True)

        audio = sd.rec(
            int(chunk_duration * sample_rate),
            samplerate=sample_rate,
            channels=1,
            dtype="float32"
        )

        sd.wait()

        sf.write("test.wav", audio, sample_rate)

        print("開始辨識...", flush=True)

        result = mlx_whisper.transcribe(
            "test.wav",
            path_or_hf_repo=MODEL,
            language="zh"
        )

        text = result["text"].strip()

        if text:
            print(f"ASR_RESULT:{text}", flush=True)

except KeyboardInterrupt:
    print("\n停止收音。", flush=True)

