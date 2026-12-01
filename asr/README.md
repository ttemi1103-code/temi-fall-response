# ASRRunner（Java 呼叫 Python 語音辨識）

`ASRRunner.java` 從 Java 啟動 Python 語音辨識腳本，並讀取它的輸出。

- 會執行 `~/asr-project/.venv/bin/python` 來跑 `~/asr-project/test_asr.py`。這是 macOS／Linux 的虛擬環境路徑；Windows 的路徑是 `.venv\Scripts\python.exe`，目前的程式在 Windows 上會找不到 Python。
- Python 端要用 `print(f"ASR_RESULT:{text}", flush=True)` 輸出辨識結果，其他輸出會加上 `[Python]` 前綴顯示。
- 目前只在 `main()` 印出結果，結束代碼不是 0 時也不會丟出例外。

```bash
javac -encoding UTF-8 ASRRunner.java
java ASRRunner
```
