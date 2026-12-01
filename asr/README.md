# ASR 語音辨識

| 檔案 | 功能 |
|---|---|
| `ASRRunner.java` | 從 Java 啟動 `test_asr.py`，讀取 `ASR_RESULT:` 開頭的辨識結果 |
| `test_asr.py` | 每次收音 3 秒，用 Breeze ASR 模型辨識國語，有文字就印出 `ASR_RESULT:<文字>` |
| `requirements.txt` | `test_asr.py` 需要的套件 |

## 執行環境限制

- **只能在 Apple Silicon（M1 之後）的 Mac 上執行。** `mlx-whisper` 使用 Apple 的 MLX，Windows 和 Intel Mac 都不能用。
- `ASRRunner.java` 寫死 `~/asr-project/.venv/bin/python`，這也是 macOS／Linux 的路徑。

## 安裝（在要執行 ASR 的 Mac 上，只需做一次）

1. 建立資料夾，把 `test_asr.py` 放進去：

   ```bash
   mkdir -p ~/asr-project
   cp asr/test_asr.py ~/asr-project/
   ```

2. 建立虛擬環境並安裝套件：

   ```bash
   cd ~/asr-project
   python3 -m venv .venv
   .venv/bin/pip install -r <專案路徑>/asr/requirements.txt
   ```

3. 把模型資料夾 `Breeze-ASR-26-MLX-4bit` 放在 `~/asr-project/` 裡。程式用相對路徑讀模型，所以資料夾名稱要完全一樣。模型檔不放在 GitHub 上，請向語音組取得。
4. 第一次執行時，macOS 會詢問是否允許終端機（或 Java）使用麥克風，要選允許。

## 執行

```bash
cd asr
javac -encoding UTF-8 ASRRunner.java
java ASRRunner
```

`test_asr.py` 會一直收音，直到按 Ctrl+C。它也可以單獨執行：`~/asr-project/.venv/bin/python ~/asr-project/test_asr.py`。

## 注意事項

- 每次收音都會覆寫 `~/asr-project/test.wav`，裡面是最後 3 秒的錄音。實驗結束後請刪除，不要上傳（`.gitignore` 已排除 `*.wav`）。
- 每 3 秒切一段，一句話可能被切成兩段辨識。
- `language="zh"` 只辨識國語，還不支援台語（`nan-TW`）。
- 目前只把文字印出來，還沒接到 `fall_response` 的 `VoiceClient.confirm_voice()`。
