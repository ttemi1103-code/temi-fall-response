# ASRRunner（Java 呼叫 Python 語音辨識）

`ASRRunner.java` 從 Java 啟動 Python 語音辨識腳本，並讀取它的輸出。

- 會執行 `~/asr-project/.venv` 裡的 Python 來跑 `~/asr-project/test_asr.py`。Windows 使用 `.venv\Scripts\python.exe`，macOS 和 Linux 使用 `.venv/bin/python`。
- Python 端要用 `print(f"ASR_RESULT:{text}", flush=True)` 輸出辨識結果，其他輸出會加上 `[Python]` 前綴顯示。
- 以 `python -u` 執行，並設定 `PYTHONIOENCODING=utf-8`，讓 Java 能即時收到輸出，中文也不會變亂碼。
- `runAsr()` 會回傳辨識結果字串；Python 結束代碼不是 0 時，會丟出 `IOException`。

```bash
javac -encoding UTF-8 ASRRunner.java
java ASRRunner
```
