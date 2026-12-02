# ASR 語音辨識

| 檔案 | 功能 |
|---|---|
| `ASRRunner.java` | 從 Java 啟動 `test_asr.py`，讀取 `ASR_RESULT:` 開頭的辨識結果 |
| `test_asr.py` | 每次收音 3 秒，用 Breeze-ASR-26 模型辨識，有文字就印出 `ASR_RESULT:<文字>` |
| `requirements.txt` | `test_asr.py` 需要的套件，會依作業系統自動選擇 |

## 支援的電腦

| 電腦 | 辨識套件 | 模型 |
|---|---|---|
| Windows、Linux、Intel Mac | `faster-whisper`（CPU） | `WizardForest/faster-whisper-Breeze-ASR-26-int8`，第一次執行時自動下載 |
| Apple Silicon Mac | `mlx-whisper` | `~/asr-project/Breeze-ASR-26-MLX-4bit` 資料夾 |

Windows 用的模型是社群轉換的版本，不是聯發科官方發布的。要換模型，改 `test_asr.py` 裡的 `MODEL`，可以填 Hugging Face 名稱或本機資料夾路徑。

## 安裝（在要執行 ASR 的電腦上，只需做一次）

ASR 的虛擬環境和跌倒偵測的虛擬環境分開，放在 `~/asr-project/.venv`。

### Windows（PowerShell）

`faster-whisper` 需要的套件不一定有 Python 3.15 的安裝檔，建議 ASR 改用 Python 3.12。

```powershell
mkdir $env:USERPROFILE\asr-project
copy asr\test_asr.py $env:USERPROFILE\asr-project\
cd $env:USERPROFILE\asr-project
py -3.12 -m venv .venv
.venv\Scripts\pip install -r <專案路徑>\asr\requirements.txt
```

第一次執行會從 Hugging Face 下載模型，檔案較大，需要網路。之後就可以離線使用。

### macOS

```bash
mkdir -p ~/asr-project
cp asr/test_asr.py ~/asr-project/
cd ~/asr-project
python3 -m venv .venv
.venv/bin/pip install -r <專案路徑>/asr/requirements.txt
```

Apple Silicon Mac 還要把模型資料夾 `Breeze-ASR-26-MLX-4bit` 放進 `~/asr-project/`，資料夾名稱要完全一樣。

## 執行

```bash
cd asr
javac -encoding UTF-8 ASRRunner.java
java ASRRunner
```

`ASRRunner` 會自動判斷作業系統，找到 `.venv` 裡的 Python。`test_asr.py` 會一直收音，直到按 Ctrl+C。

第一次執行時，Windows 或 macOS 可能會詢問是否允許使用麥克風，要選允許。Windows 也可以在「設定 → 隱私權與安全性 → 麥克風」打開「允許桌面應用程式存取麥克風」。

## 注意事項

- 錄音只留在記憶體裡辨識，不會寫成檔案。
- **安靜時模型會「生出」文字**（例如「謝謝大家」、「加油」），會被誤當成長者有回應。`test_asr.py` 用三道檢查擋掉：音量低於 `MIN_VOLUME` 不辨識、模型判斷沒有語音的片段丟掉（`MAX_NO_SPEECH_PROB`，faster-whisper 另外開啟 `vad_filter`）、常見的幻覺句子丟掉（`HALLUCINATIONS`）。畫面會印出每段的音量；麥克風比較小聲、說話卻顯示「太小聲」時，把 `MIN_VOLUME` 調低。
- 還會丟掉模型把握太低（`MIN_AVG_LOGPROB`）和同一句不停重複（`MAX_COMPRESSION_RATIO`）的片段，辨識時也加了防重複的設定。旁邊有人講話或開電視時，ASR 會連他們的聲音一起辨識，這擋不掉，測試時請在安靜的地方。
- 換模型：設定環境變數 `ASR_MODEL` 再執行，例如 PowerShell 的 `$env:ASR_MODEL='turbo'`（OpenAI large-v3-turbo，比較快）或 `'small'`（最快、較不準），第一次會下載模型。Breeze-ASR-26 以台語為主，國語不一定比較準。每段錄音秒數用 `ASR_CHUNK_SECONDS` 調整（預設 4）。
- 畫面會印出每段辨識花的時間。在 CPU 上可能要十幾秒以上，事件回報的 `--answer-seconds` 要設得比這個長。
- 每 3 秒切一段，一句話可能被切成兩段辨識。
- Windows 版用 CPU 辨識，3 秒的錄音可能要好幾秒才辨識完，比收音還慢。
- Breeze-ASR-26 是台語模型，輸出大多是國語文字。
- 跌倒應變流程用 `python -m fall_response.main --voice asr` 接上這個腳本（見 `fall_response/asr_voice.py`）。事件回報用 `python c2_event_report/run_flow.py --voice-input asr`。兩者都用 `--on-demand` 模式：問完話才送 `LISTEN <編號> <秒數>` 請它收音一次，再讀回 `ASR_WINDOW:`、`ASR_RESULT:`、`ASR_DONE:`，修改時要一起更新。不加 `--on-demand` 就是原本的持續收音，給單獨測試和 `ASRRunner.java` 用。
