# Temi 跌倒監測與應變系統

人因工程專題（B 班第三組）的程式。系統用固定鏡頭偵測跌倒，再依流程安排 Temi 到場確認，並把結果通知緊急聯絡人。

> **目前進度：** 影像輸入、人體關節點辨識、跌倒偵測、跌倒區域判斷和主程式架構已完成。偵測到跌倒後可以透過 RIM2 派遣 Temi（需加上 `--robot rim`，尚未在實機上測試）。語音、肢體確認、LLM、通知仍是**模擬版本**，由其他組員負責，不會發出通知或撥打電話。

## 系統流程

```text
跌倒偵測 → Temi 前往 → 語音確認 ─ 有回應 → 肢體確認 → 傳送摘要 ─ 已查看 → 聯絡人決定後續
                                │                              └ 未查看 → Temi 撥打聯絡人
                                └ 無回應 → 直接撥打聯絡人
```

- Temi 無法到場，或語音模組出錯、逾時，都視為無語音回應並直接撥打。
- 長者未完成動作時，標記「未能完成肢體指令」；鏡頭故障則標記「無法進行肢體確認」。
- 系統只記錄可觀察到的回應，不判斷傷勢嚴重程度，也不做診斷。
- 流程由程式規則決定，不交給 LLM。

## 環境需求

- Windows 10 或 11（中文提示使用 Windows 內建的微軟正黑體）
- Python 3（目前只在 Python 3.15 上測試過）
- 電腦鏡頭、手機串流或影片檔

## 第一次使用

以下指令都在 PowerShell 執行，一次貼上一行。

### 1. 開啟 PowerShell

1. 用檔案總管開啟這個專案資料夾，也就是看得到 `README.md` 和 `fall_response` 的那一層。
2. 點一下上方的網址列，輸入 `powershell`，按 Enter。

開啟後，游標前面應該會顯示這個資料夾的路徑。

### 2. 建立並啟用虛擬環境

```powershell
python -m venv $env:USERPROFILE\venvs\temi
```

```powershell
& $env:USERPROFILE\venvs\temi\Scripts\Activate.ps1
```

成功後，每行開頭會出現 `(temi)`。虛擬環境放在專案外面，避免大量檔案被 OneDrive 或 Git 納入。

如果出現「已停用指令碼執行」的錯誤，先執行下面這行，再重新啟用。它只影響目前這個視窗：

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

### 3. 安裝套件

可能需要幾分鐘：

```powershell
pip install -r requirements.txt
```

### 4. 下載姿勢模型

模型沒有放進 GitHub，只要下載一次：

```powershell
New-Item -ItemType Directory -Force -Path fall_response\models | Out-Null
```

```powershell
Invoke-WebRequest -UseBasicParsing -Uri "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/latest/pose_landmarker_full.task" -OutFile "fall_response\models\pose_landmarker_full.task"
```

### 5. 確認程式正常

```powershell
python -m unittest discover -s fall_response/tests -t .
```

最後出現 `OK` 就是正常。過程中的 `RuntimeError`、「無法連線影像來源」是測試故意製造的故障，不是程式壞掉。這一步不會開啟鏡頭。

## 之後每次使用

開啟 PowerShell（步驟 1）後，只要先啟用虛擬環境：

```powershell
& $env:USERPROFILE\venvs\temi\Scripts\Activate.ps1
```

## 執行程式

預覽視窗中按 `q` 結束（要先點一下視窗）。

### 測試跌倒偵測

```powershell
python -m fall_response.main --source 0
```

1. 站著讓全身入鏡。
2. 躺到防護墊上，並請人在旁邊注意安全。
3. 躺著約 5 秒；如果是快速倒下（例如從站著直接倒到墊子上），約 2 秒就會判定。

預設用「躺地判定」：畫面沒動靜時每 1.5 秒才辨識一次關節點，畫面有動靜時改成每 0.2 秒一次，才量得到掉落速度，運算量比逐格辨識少很多（判定方式見「跌倒判定邏輯」）。畫面上沒人時不跑 MediaPipe，只把縮小的畫面和上一張相減，看有沒有動靜；有人走進來、畫面有變化才立刻開始辨識，動靜後 15 秒內每 3 秒辨識一次，另外每 30 秒無論如何辨識一次以防萬一（門檻在 `fall_response/motion_gate.py` 的 `MotionConfig`）。畫面下方會先出現橘色「偵測中……」，判定後變成紅色「疑似跌倒，派遣 Temi 確認」，並停留 5 秒。用「疑似」是因為鏡頭只負責初步判斷，要等 Temi 到場二次確認。

### 其他常用指令

| 用途 | 指令 |
|---|---|
| 改用手機串流（網址依 App 而定） | `python -m fall_response.main --source "http://手機IP:8080/video"` |
| 用影片檔測試 | `python -m fall_response.main --source 實驗影片.mp4` |
| 模擬長者有語音回應 | `python -m fall_response.main --source 0 --simulate-voice-response` |
| 設定互動語言為台語 | `python -m fall_response.main --source 0 --language nan-TW` |
| 試跑派遣，Temi 不會移動 | `python -m fall_response.main --source 0 --robot dry-run` |
| 偵測到跌倒時真的派遣 Temi | `python -m fall_response.main --source 0 --robot rim`（設定方式見「派遣 Temi」） |
| 不開預覽視窗 | 在指令最後加上 `--no-display` |
| 改變取樣間隔（秒） | 加上 `--interval 2 --idle-interval 4` |
| 改變躺地幾秒判定（秒） | 加上 `--lying-seconds 8`；快速掉落後的判定秒數用 `--fast-lying-seconds 3` |
| 調整「躺著」的門檻 | 加上 `--lying-angle 55`、`--flat-aspect 1.2`、`--hip-position 0.7`、`--short-torso 0.8`（意思見「畫面上的數值」） |
| 調整快速掉落門檻 | 加上 `--drop-speed 2` |
| 有動靜時不加快辨識 | 加上 `--fast-interval 0`（電腦太慢時使用，快速掉落就不會縮短判定時間） |
| 最多同時辨識幾個人 | 加上 `--max-people 5`（預設 3；改成 1 就只看一個人） |
| 沒人時也照常跑 MediaPipe | 加上 `--no-motion-gate` |
| 改回逐格偵測跌倒動作（舊版） | 加上 `--detector motion` |

### 畫面上的數值

| 文字 | 意思 |
|---|---|
| `state` | 目前狀態：`monitoring`、`candidate`（只有舊版）、`confirming`（躺地判定時為躺地計時中）、`fallen` |
| `descent` | 頭、肩、髖的平均下降速度（軀幹長度／秒） |
| `angle` | 軀幹與垂直線的夾角，0 度是站直，90 度是平躺 |
| `ratio` | 身體外框的寬高比，只拍到上半身時不會用來判斷 |
| `peak descent` | 最近 5 秒的最高下降速度 |
| `FPS` | 每秒處理的畫面張數，太低時較難抓到快速摔倒 |
| `on floor` | 已躺在地上幾秒；躺地判定達 5 秒就判定（有快速掉落時 2 秒，會顯示 `fast drop`），舊版要在框選區域內達 30 秒 |
| `lying` | 躺地判定：這個人現在算不算躺著，括號內是符合哪一項（`angle`、`flat`、`short`） |
| `aspect` | 躺地判定：身體外框的寬/高 |
| `hip pos` | 躺地判定：髖部在身體外框由上往下的位置，0 是最上面、1 是最下面；站著、躺著約 0.5，坐在地上約 0.9。腿沒入鏡時顯示 `no legs` |
| `torso/shoulder` | 躺地判定：軀幹長度除以肩寬；站著約 1.3～1.5，朝鏡頭方向躺時軀幹被壓短，會低於 0.9 |
| `drop` | 躺地判定：肩或髖往下掉的速度（身體尺寸/秒），快速跌倒通常超過 1.5 |
| `people` | 畫面上有 2 個人以上時出現；文字顯示最接近判定的那個人（綠色骨架），其他人是淺藍色骨架 |

`descent`、`ratio`、`peak descent` 只在 `--detector motion` 時出現；`lying`、`aspect`、`hip pos`、`torso/shoulder`、`drop` 只在躺地判定時出現。現場調門檻時，可以讓人用各種姿勢躺、坐，看這些數值落在哪裡，再用上面的指令調整。

每次判定跌倒的結果會寫入 `fall_response/logs/incidents.jsonl`，不會儲存影像。

## 跌倒判定邏輯

### 躺地判定（預設，依期中老師建議）

主要看「人是不是躺在地上一段時間」，快速掉落只用來縮短判定時間：

- **躺著：** 符合下面任一項就算。
  - `angle`：軀幹與垂直線夾角至少 60 度（`--lying-angle`）。
  - `flat`：身體外框寬/高至少 1.0（`--flat-aspect`），而且髖部不在身體最下面（`hip pos` 不超過 0.75，`--hip-position`）。腿伸直坐在地上時外框也很寬，但髖部在最下面，所以不算。
  - `short`：朝鏡頭方向躺（頭在遠處、腳在近處）時，從鏡頭看身體幾乎是直的，角度很小，但軀幹被壓短、肩寬不變。軀幹長度/肩寬低於 0.9（`--short-torso`），而且髖部不在最下面，就算躺著。
- **在地上：** 有框選區域時，依「跌倒區域與觀察點」的規則判斷，沙發、床不算地面；沒有框選時整個畫面都算地面。
- **判定：** 兩個條件連續成立 5 秒就判定（`--lying-seconds` 可調）。起身或坐起來會重新計時；被家具擋住時繼續計時，但超過 15 秒都看不到人就重新計時。判定後要先看到人不是躺著，才會再次計時。
- **快速掉落：** 躺下前 3 秒內，肩或髖往下掉的速度超過每秒 1.5 個身體尺寸（`--drop-speed`），只要躺地 2 秒就判定（`--fast-lying-seconds`）。沒有快速掉落（慢慢滑倒、被發現時已經躺著）照原本 5 秒判定。
- **取樣：** 畫面沒動靜時每 1.5 秒辨識一次；畫面有動靜（有人走動、倒下）時改成每 0.2 秒一次，靜止 2 秒後恢復，所以只有在有動作時才比較耗電腦資源（`--fast-interval` 可調，0 代表不加快）。
- **多人：** 預設最多同時辨識 3 個人（`--max-people`），任何一個人符合條件就判定，所以沙發上坐著別人時也能抓到躺在地上的人。前後兩次辨識用髖部位置配對成同一個人。

門檻在 `fall_response/lying_detector.py` 的 `LyingConfig`，都是起始值，要用實拍（例如坐地測試）校正。慢慢癱倒也偵測得到；但在地上躺著休息超過 5 秒會誤報，所以有沙發、床的房間要框選「不是地面」的區域。

判定後的跌倒位置（髖部）可以直接用在「派 Temi 到傷患旁」的座標換算。

### 跌倒動作判定（舊版，`--detector motion`）

```text
監測中 ──快速下降──▶ 候選 ──倒地姿勢或人被遮擋──▶ 確認中 ──維持 3 秒且幾乎不動──▶ 判定跌倒
```

- **快速下降：** 平均下降速度達每秒 1.5 個軀幹長；或離開站姿 2 秒內就倒地，且髖部至少低 0.6 個軀幹長。
- **倒地姿勢：** 軀幹傾斜至少 55 度，或寬高比至少 1.3。
- **確認：** 維持倒地 3 秒且幾乎不動就判定。如果一直在動會延後，但最多 8 秒就會判定。中途站起來則取消。
- **在地上停留過久：** 長者常是慢慢癱倒，沒有快速下降。只要髖部在框選的跌倒區域內、維持倒地姿勢 30 秒，就判定為疑似跌倒。站起來或離開區域會重新計時；短暫被遮擋不會。判定後要先看到人站起來，才會再次計時，避免同一次倒地重複警報。只看框選區域，是為了不把躺沙發、躺床當成跌倒，所以框選時不要框到沙發和床。如果另外框選了「不是地面」的區域（見「跌倒區域與觀察點」），就改成整個畫面都算地面、只排除沙發和床。

下降速度門檻沒有為長者調低：調低後坐下、彎腰也容易誤報，慢慢倒下的情況改由「在地上停留過久」處理。

舊版要靠連續畫面算下降速度，必須逐格辨識，所以 `--detector motion` 預設不取樣。所有門檻都在 `fall_response/fall_detector.py` 的 `FallConfig`，目前都是起始值，尚未用正式實驗校正。

### 已知限制

- 跌坐（軀幹仍直立）兩種判定都會漏報，躺地判定是刻意把坐著排除，交給之後的 Temi 確認或其他觸發方式。
- 舊版：很慢的癱倒只有在地面上才偵測得到，且要等 30 秒。
- 在地上伸展等持續動作，超過 8 秒可能誤報；在框選區域內躺著休息超過 30 秒也會誤報。
- 躺地判定最多同時辨識 3 個人；兩個人靠得很近（約一個身高以內）時可能被配錯，計時會重新開始。舊版（`--detector motion`）一次只追蹤一個人。
- `short` 是用肩寬判斷，側躺且朝鏡頭方向（兩肩重疊）時抓不到；彎腰面向鏡頭撿東西超過 5 秒、而且髖部在地面區域內，可能誤報。
- 快速坐下也可能超過掉落速度門檻，但坐著不算躺著，所以不會觸發。
- 跌倒區域依畫面上的髖部位置判斷，鏡頭移動後要重新框選；遮擋時使用最後看到的位置。
- 尚未統計實際的誤報率和漏報率。

## 程式架構

| 檔案 | 功能 |
|---|---|
| `fall_response/video_input.py` | 影像輸入：鏡頭、手機串流、影片檔，即時來源會自動重連 |
| `fall_response/pose_estimator.py` | 用 MediaPipe 取得 33 個人體關節點 |
| `fall_response/fall_detector.py` | 跌倒偵測 |
| `fall_response/response_layers.py` | 語音確認層（轉接語音組） |
| `fall_response/incident.py` | 應變流程、逾時處理、事件摘要與紀錄 |
| `fall_response/temi_rim.py` | 透過 RIM2 API 派遣 Temi |
| `fall_response/temi_app.py` | 透過 Temi 上的 Java App 派遣 Temi，並等待抵達 |
| `temi_app/` | Temi 上的 Java App：`FallResponseServer` 接收派遣指令並回報導航狀態，`MainActivity` 在 Temi 準備好後啟動服務 |
| `fall_response/zones.py` | 跌倒區域判斷、選擇觀察點、框選區域的工具 |
| `fall_response/floor_map.py` | 未來功能：畫面座標轉 Temi 地圖座標、計算傷患旁的停靠點、量測地板座標的工具 |
| `fall_response/overlay.py` | 預覽畫面上的中文文字與區域框 |
| `fall_response/app.py`、`main.py` | 主迴圈與命令列入口 |
| `fall_response/tests/` | 單元測試 |

## 語音模組串接方式

在 `main.py` 的 `build_incidents()` 把 `SimulatedVoiceClient` 換成語音組的物件，它要提供：

```python
def confirm_voice(self, incident_time: str, location: str, language: str, timeout_s: float) -> dict:
    ...
```

`language` 是 `zh-TW`（國語）或 `nan-TW`（台語）。回傳格式：

```json
{
  "responded": true,
  "transcript": "我右膝很痛，站不起來",
  "pain_location": "右膝",
  "can_stand_up": false,
  "needs_help": true,
  "language": "zh-TW",
  "response_latency_s": 2.4
}
```

- 只有確實聽到長者回應才回傳 `"responded": true`；資訊不完整的欄位填 `null`。
- 請在 `timeout_s` 內回傳。逾時或丟出例外時，系統會視為無回應並直接撥打。
- 回傳內容只整理長者描述，不判斷傷勢。

## 跌倒區域與觀察點

在鏡頭畫面上框出幾個區域，每個區域對應一個 Temi 上已儲存的觀察點。偵測到跌倒時，程式依髖部位置判斷在哪個區域，再派 Temi 前往對應的觀察點。不在任何區域內時，選最近的區域；沒有設定區域時，前往預設觀察點。

### 1. 框出區域

鏡頭要固定在偵測時的位置，並使用相同的 `--source`：

```powershell
python -m fall_response.zones --source 0
```

1. 在影像視窗中拖曳滑鼠，框出一個區域，例如沙發前的地板。
2. 放開滑鼠後，點一下 PowerShell 視窗，輸入區域名稱，例如 `沙發前`；直接按 Enter 會自動命名為「區域1」「區域2」……。輸入名稱時影像視窗會繼續更新並顯示提示，不會卡住。
3. 再輸入 Temi 觀察點名稱，例如 `客廳`；這個名稱要和 Temi 上儲存的地點、`temi_config.json` 的 `routes` 一致。直接按 Enter 會沿用上一個區域的觀察點（第一個區域則與區域同名）。
4. 重複以上步驟，框出所有區域。
5. **（選用）框出不是地面的地方：** 框住沙發、床，觀察點輸入 `-`。框了以後，「在地上停留過久」會改成整個畫面都算地面、只排除這些地方，在任何地方慢慢癱倒都能偵測；Temi 不會被派到這些區域。
6. 每新增一個區域就會自動儲存。框錯時點一下影像視窗並按 `z` 移除上一個；全部框完後按 `×` 關閉影像視窗，或在 PowerShell 按 `Ctrl+C` 結束。

區域會存在 `zones.json`，以畫面比例記錄，換解析度也能使用；但鏡頭移動或角度改變後要重新框選。

**不在現場時：** 請現場的組員用固定好的鏡頭拍一張照片或一段影片，傳給你後執行下面的指令，畫面會停在第一張讓你框選：

```powershell
python -m fall_response.zones --source 現場照片.jpg
```

照片必須是**同一個鏡頭、同一個位置、同樣橫直方向**拍的，框選結果才能套用到實際偵測。

**只想練習流程時：** 另存成練習用檔案，避免覆蓋正式的 `zones.json`：

```powershell
python -m fall_response.zones --source 0 --zones practice_zones.json
```

```powershell
python -m fall_response.main --source 0 --zones practice_zones.json
```

### 2. 確認判斷是否正確

```powershell
python -m fall_response.main --source 0
```

畫面上會顯示所有區域；人所在的區域會變成紅色框。偵測到跌倒時，終端機會顯示「跌倒位置在「沙發前」，派往觀察點「客廳」」。這時使用的是模擬版 Temi，不會連線，也不會移動。

## 派遣 Temi（RIM2，備案）

主要派遣方式改為「派遣 Temi（Java App）」，因為 RIM2 無法回報 Temi 是否抵達，只能固定等待 `arrival_wait_s` 秒後就開始語音確認。RIM2 保留作為不需在 Temi 上安裝程式的遠端派遣備案，兩種方式用 `--robot` 切換，互不影響。

偵測到跌倒後，程式會呼叫博鈞 RIM2 API，執行事先建立好的 eRoute 任務，讓 Temi 前往指定地點。預設使用模擬版本，加上 `--robot rim` 才會真的派遣。

### 1. 在 RIM2 網站建立任務

1. 先在 Temi 上儲存地點，例如 `客廳`。
2. 登入 [rim2.mobisnet.com](https://rim2.mobisnet.com)，建立一個 eRoute，例如命名為 `跌倒應變-客廳`。
3. 任務內容加入「前往地點」，選擇 `客廳`。

### 2. 建立設定檔

把 `temi_config.example.json` 複製一份，改名為 `temi_config.json`，填入 RIM2 的授權代碼、帳號和密碼：

```powershell
Copy-Item temi_config.example.json temi_config.json
```

| 欄位 | 說明 |
|---|---|
| `authsid`、`username`、`password` | RIM2 登入資料 |
| `robot_name` | 機器人名稱，正式派遣時必填；`null` 只能用於 `--list`、`--check` 和試跑 |
| `default_location` | 偵測到跌倒時前往的地點 |
| `routes` | 地點對應的 eRoute 名稱，也可以直接填 eRoute 的數字 ID |
| `arrival_wait_s` | 派遣後等幾秒才開始語音確認，請依實際移動時間調整 |

`temi_config.json` 已列在 `.gitignore`，不會被 Git 上傳；用網頁上傳時也不要拖這個檔案。

### 3. 確認連線與派遣

先列出機器人和 eRoute，這一步不會移動 Temi：

```powershell
python -m fall_response.temi_rim --list
```

確認地點對應的任務存在，這一步也不會移動 Temi：

```powershell
python -m fall_response.temi_rim --check 客廳
```

### 4. 試跑：不移動 Temi

```powershell
python -m fall_response.main --source 0 --robot dry-run
```

偵測到跌倒時，程式會登入 RIM2 並找出要執行的任務，但**不會送出指令**。終端機顯示「【試跑】將派遣 Temi 前往 客廳（eRoute …），未送出指令」就代表區域、觀察點和任務都串接成功。

### 5. 真的派遣

**以下會讓 Temi 移動。** 先確認沒有其他組正在使用同一台 Temi，清空路線並注意周圍的人。

```powershell
python -m fall_response.temi_rim --go 客廳
```

```powershell
python -m fall_response.main --source 0 --robot rim
```

偵測到跌倒後，終端機會顯示「派遣 Temi 前往 客廳」。

### 限制

- **無法確認是否抵達：** RIM2 只回覆任務已送到機器人，不回報 Temi 何時抵達。程式會等待 `arrival_wait_s` 秒後繼續，事件摘要標示為「已派遣（未確認抵達）」。若要真正確認抵達，需要在 Temi 上用 Java App 監聽導航狀態。
- **共用帳號：** 這個 RIM2 帳號下有多台 Temi 和其他組的任務，不要修改或刪除別組的 eRoute。**`--robot rim` 和 `--go` 一定要填 `robot_name`**，沒填會拒絕派遣，避免派到別台 Temi；`--list`、`--check` 和試跑沒填時會暫時使用第一台。
- **啟動時先檢查：** 使用 `dry-run` 或 `rim` 時，程式一啟動就會登入 RIM2，並確認每個觀察點都有對應任務。名稱寫錯會立刻顯示錯誤並停止，不用等到跌倒才發現。
- **派遣失敗會直接撥打：** 例如 RIM2 連不上或 Temi 沒有回應時，會視為 Temi 無法到場，直接撥打聯絡人。

## 派遣 Temi（Java App，主要方式）

主要派遣方式。偵測到跌倒後，電腦透過 Wi-Fi 直接通知 Temi 上的 Java App，App 用 Temi SDK 前往觀察點，**抵達後回報**，不用固定等待。

1. **App 端：** 把 `temi_app/` 的 2 個 `.java` 檔加進 Android Studio 專案並安裝到 Temi，步驟和實驗室測試順序見 [temi_app/README.md](temi_app/README.md)。
2. **確認連線：** 在 Temi 的「設定 → 開發者工具」找到 IP，執行（不會移動 Temi）：

```powershell
python -m fall_response.temi_app --url http://TemiIP:8080 --list
```

3. **框選定點：** 觀察點名稱要和 `--list` 列出的地點相同。
4. **搭配跌倒偵測（Temi 會移動）：**

```powershell
python -m fall_response.main --source 手機串流網址 --robot app --temi-app-url http://TemiIP:8080
```

啟動時會先確認所有觀察點都在 Temi 上；名稱錯誤會立刻停止。電腦和 Temi 要連同一個 Wi-Fi。

## 派 Temi 到傷患旁（未來功能，尚未實測）

原本只能派到事先存好的觀察點。這個功能依跌倒位置算出傷患的地圖座標，讓 Temi 停在傷患旁約 1 公尺、面向傷患的地方，方便語音和肢體確認。只能搭配 Java App，RIM2 無法依座標移動。

```text
跌倒位置（畫面像素）──透視轉換──▶ 傷患的地圖座標 ──▶ 往 Temi 目前位置的方向退 1 公尺 ──▶ goToPosition
```

1. **地板座標：** 在地板上標 4～6 個點，記下每個點「在畫面上的位置」和「Temi 停在那裡時的地圖座標」，程式用這些點算出畫面到地圖的透視轉換。地板是平面，所以 4 個不在同一直線上的點就能換算整片地板。
2. **停靠點：** 從 Temi 目前位置往傷患的方向走，停在離傷患 `standoff_m`（預設 1 公尺）的地方，並轉向傷患。
3. **備援：** 不知道跌倒位置、查不到 Temi 位置，或 Temi 走不到（回報 `abort`）時，改去原本該區域的觀察點。

安裝、量測和測試步驟見 [temi_app/README.md](temi_app/README.md) 第 5 段。量好後執行：

```powershell
python -m fall_response.main --source 手機串流網址 --robot app --temi-app-url http://TemiIP:8080 --near-person
```

量測結果存在 `floor_map.json`，`standoff_m` 可以直接在檔案裡改。鏡頭移動後要重新量。

## 肢體確認模組串接方式

肢體確認由其他組員負責，目前使用模擬版本（一律視為未完成動作）。完成後在 `main.py` 的 `build_incidents()` 把 `SimulatedLayer("肢體")` 換成實作的物件，它要提供：

```python
name = "肢體"

def confirm(self, record, timeout_s: float) -> LayerResult:
    ...
```

- 長者完成動作時回傳 `LayerResult(True, {...})`，沒完成時回傳 `LayerResult(False, {...})`，系統會記錄為「未能完成肢體指令」。
- 鏡頭或程式出錯時請丟出例外，系統會記錄為「無法進行肢體確認」，不會算成長者沒做到。
- 請在 `timeout_s` 內返回。

## 常見問題

| 狀況 | 處理方式 |
|---|---|
| 找不到姿勢模型 | 回到「下載姿勢模型」執行一次 |
| 一直出現「無法連線影像來源」 | 按 `Ctrl+C` 結束，把 `--source 0` 改成 `--source 1`，或關閉正在使用鏡頭的程式 |
| 畫面顯示 `shoulders/hips NOT VISIBLE` | 肩膀或髖部沒有入鏡，把鏡頭拉遠 |
| 有摔倒但沒有觸發 | 確認全身入鏡，並看摔倒當下的 `peak descent`、`angle` 和 `FPS` |
