# CLAUDE.md

Temi 跌倒監測與應變系統，人因工程專題，8 人共同開發。安裝、執行與畫面說明見 [README.md](README.md)；本檔只記錄修改程式前需要知道的事。

## 專案目標與架構

固定鏡頭偵測長者跌倒後，安排 Temi 到場，依序做語音、肢體確認，再通知緊急聯絡人。偵測與流程控制都在電腦上以 Python 執行；Temi 端程式（Java／Android）在 `temi_app/`，Android 開發環境架在組員的電腦上；語音模組由其他組負責，透過介面串接。

```text
VideoSource → PoseEstimator → LyingDetector ─(FallEvent)→ IncidentManager（背景執行緒）
  影像輸入       MediaPipe 關節點    躺在地上 5 秒（快速掉落後 2 秒）   選點 → 前往 → 語音 → 肢體 → 通知
               最多 3 人            或 FallDetector（--detector motion）
               平時每 1.5 秒辨識，有動靜時每 0.2 秒
               沒人時先用 MotionGate 畫面相減，有動靜才辨識
```

`IncidentManager` 的流程規則（依簡報第 14 頁）：

- **有語音回應：** 做肢體確認 → 傳送摘要 → 聯絡人已查看就結束，未查看則撥打。
- **無語音回應、語音出錯或逾時、Temi 無法到場：** 直接撥打，不做肢體確認。
- 流程由程式規則決定。LLM 只整理長者描述，不判斷傷勢嚴重程度、不診斷，也不決定是否撥打。

## 模組與依賴

| 模組 | 功能 | 依賴 |
|---|---|---|
| `models.py` | 共用資料：`Frame`、`Landmark`、`Pose`、`FallEvent`，以及關節點編號 | 無 |
| `video_input.py` | 鏡頭、串流網址、影片檔；即時來源只留最新畫面並自動重連 | models、cv2 |
| `pose_estimator.py` | MediaPipe Pose Landmarker，回傳像素座標的 `Pose`；`estimate_all()` 回傳最多 `num_poses` 人 | models、mediapipe、cv2 |
| `lying_detector.py` | 預設的躺地判定 `LyingDetector`（`lying_cues()`：角度、外框寬高比＋髖部位置、軀幹/肩寬；在地上連續 `lying_seconds` 秒，快速掉落後 `fast_lying_seconds` 秒），門檻在 `LyingConfig`；`update_poses()` 同時追蹤多人；介面和 `FallDetector` 相同 | fall_detector、models |
| `fall_detector.py` | 舊版跌倒狀態機（`--detector motion`），門檻在 `FallConfig`；`FallState`、`FallUpdate` 兩種判定共用 | models |
| `incident.py` | 應變流程、逾時保護、`build_summary()`、JSONL 紀錄，以及各介面的 `Protocol` 與模擬版本 | models |
| `response_layers.py` | `VoiceLayer`（轉接語音組）與 `SimulatedVoiceClient` | incident |
| `temi_rim.py` | `RimRobotController`：透過 RIM2 執行 eRoute 派遣 Temi（可試跑）；`ConfiguredPlanner`；設定檔讀取 | 只用標準函式庫（urllib） |
| `temi_app.py` | `TemiAppController`：透過 Temi 上的 Java App（HTTP）派遣並等待抵達；App 端程式在 `temi_app/FallResponseServer.java` | 只用標準函式庫（urllib） |
| `zones.py` | 跌倒區域 `Zone`（`floor=False` 為沙發、床等不是地面的區域）、`ZonePlanner`（依跌倒位置選觀察點）、框選區域工具 | overlay、video_input |
| `floor_map.py` | 未來功能：`Homography`（畫面比例 → 地圖座標）、`standoff_target()`、`NearPersonDispatch`（派到傷患旁，失敗改去觀察點）、量測地板座標工具；Java 端在 `temi_app/FallResponseServer.java` | temi_app、zones（量測工具才用到） |
| `overlay.py` | 預覽畫面的中文文字與區域框 | cv2、Pillow |
| `motion_gate.py` | `MotionGate`：畫面沒人時用縮圖相減判斷有沒有動靜，決定要不要跑 MediaPipe，門檻在 `MotionConfig` | numpy（函式內匯入） |
| `app.py` | 主迴圈 `FallMonitorApp`，`sample_interval_s`／`idle_interval_s` 控制多久辨識一次關節點，`fast_interval_s` 是有動靜時的短間隔，`motion_gate` 控制沒人時要不要辨識 | fall_detector、incident、zones |
| `main.py` | 命令列入口、`build_incidents()` 組裝各模組、畫面顯示 | 以上全部、Pillow |

`cv2`、`mediapipe`、Pillow 都在函式內才匯入，所以單元測試不需要鏡頭或模型。

## 功能狀態

**已實作（實際運作）：** 影像輸入、MediaPipe 關節點、間隔取樣、躺地判定、跌倒狀態機、跌倒區域判斷、應變流程與逾時保護、事件摘要、JSONL 紀錄、預覽畫面與中文提示。全部只用合成資料與少量實拍測過；門檻尚未用正式實驗校正，也還沒統計誤報率和漏報率。

**模擬（介面已定，內容是假的）：** 預設都在 `main.py` 的 `build_incidents()` 組裝。

| 介面（`Protocol`） | 目前使用 | 實際行為 |
|---|---|---|
| `ObservationPlanner.choose()` | 有 `zones.json` 時為 `ZonePlanner`（實際運作）；否則為 `SimulatedPlanner`，或 `--robot dry-run`／`rim` 時的 `ConfiguredPlanner` | 依跌倒區域選觀察點；沒有區域時用 `"home base"` 或設定檔的 `default_location` |
| `RobotController.go_to()` | `SimulatedRobot`；`--robot dry-run`／`rim` 時為 `RimRobotController`；`--robot app` 時為 `TemiAppController` | 模擬版只寫紀錄；`dry-run` 只查詢 RIM2 任務、不送出；`rim` 透過 RIM2 派遣（實測：RIM2 接受指令但 Temi 未執行，原因待查）；`app` 透過 Java App 派遣並等待 `complete`，Java 端尚未在實機編譯測試 |
| `VoiceClient.confirm_voice()` | `SimulatedVoiceClient` | 依 `--simulate-voice-response` 回傳固定內容 |
| `Notifier` | `SimulatedNotifier` | 只寫紀錄，不會通知或撥打；`wait_for_ack()` 固定回傳已查看 |
| 肢體層（`ResponseLayer`） | `SimulatedLayer("肢體")` | 視為未完成動作；肢體確認由其他組員負責，程式已移除，介面保留 |

**已寫好、尚未實測：** `--near-person`（`floor_map.py`＋`temi_app/FallResponseServer.java`）派 Temi 停到傷患旁；只用合成資料測過，Java 未編譯。

**尚未實作：** 依現場遮擋自動評估最佳觀察點（目前是人工框選區域對應觀察點，或 `--near-person` 停在傷患旁固定距離）、Temi 抵達確認（RIM2 只回報任務已送出）、肢體確認、語音辨識（含台語）、LLM、實際通知與撥號、舊版（`--detector motion`）的多人追蹤（躺地判定已支援多人，但只用合成資料測過）。預設的躺地判定刻意不把坐在地上當成跌倒（`tests/test_lying_detector.py` 的 `NotLyingOnFloor`、`LyingShapes`；靠「髖部在身體外框最下面」排除），在地上躺著休息超過 `LyingConfig.lying_seconds`（預設 5 秒，`--lying-seconds` 可調）會誤報。舊版（`--detector motion`）已知會漏報跌坐，以及框選區域外很慢的癱倒，見 `tests/test_fall_detector.py` 的 `KnownLimits`；區域內的慢慢癱倒由「在地上停留過久」（`FallConfig.long_down_seconds`，預設 30 秒）判定，見 `LongTimeOnFloor`。

## 介面與串接注意事項

- **`FallEvent`：** `wall_time` 是開始跌倒的時間；`onset_delay_s` 是從開始跌倒到判定經過的秒數，`timeline["total_s"]` 會把它加進總應變時間；`position_px` 是畫面像素座標，不是 Temi 地圖座標，重置後從未看到髖部時為 `None`（此時前往預設觀察點）；`frame_size` 由 `FallMonitorApp` 補上，`ZonePlanner` 用它換算成畫面比例。
- **跌倒區域：** `zones.json` 的區域以畫面比例（0～1）記錄，`location` 要和 Temi 上的地點及 `temi_config.json` 的 `routes` 一致；鏡頭移動後要用 `python -m fall_response.zones` 重新框選。
- **`ResponseLayer.confirm(record, timeout_s) -> LayerResult`：** 必須在 `timeout_s` 內返回。`IncidentManager` 會在逾時加 `grace_s` 後放棄等待，但無法終止該執行緒。丟出例外會被記錄，流程繼續。
- **`VoiceClient.confirm_voice()`：** 只有 `"responded": true`（布林值）才算有回應；欄位格式見 README「語音模組串接方式」。`language` 為 `zh-TW` 或 `nan-TW`。
- **肢體結果：** 肢體層回傳 `responded=False` 時記錄為 `BodyStatus.NOT_COMPLETED`（未能完成肢體指令）；丟出例外或逾時記錄為 `UNAVAILABLE`，兩者不可混用。
- **`RobotController.go_to()`：** 回傳 `True` 代表 Temi 已到場或已派遣；無法回報實際抵達的實作要設 `confirms_arrival = False`，摘要會顯示「已派遣（未確認抵達）」。`ObservationPlanner.choose()` 回傳的名稱要和設定檔 `routes` 的鍵、Temi 地圖上的地點一致。
- **RIM2：** `eroute/execute` 只代表任務送到機器人，失敗時會回 `Timeout`（code 10012）。`RimRobotController` 送出後等待 `arrival_wait_s` 秒，但 `go_to()` 一定在 `timeout_s` 內返回，否則流程會判定 Temi 無法到場，背景卻仍在派遣。`--robot rim` 必須設定 `robot_name`；`main()` 啟動時會呼叫 `prepare()` 先查好所有觀察點的任務 ID。收到 HTTP 401 時會重新登入一次再試。帳密放在根目錄的 `temi_config.json`（已列入 `.gitignore`），範本是 `temi_config.example.json`。
- **Java App 通訊：** `POST /goto`、`GET /status`、`GET /locations`、`POST /stop`，格式見 `temi_app/README.md`。`MainActivity` 在 `onRobotReady(true)` 後啟動 `FallResponseServer`。`TemiAppController.go_to()` 收到 `complete` 回傳 `True`、`abort` 丟出例外、逾時回傳 `False`，一定在 `timeout_s` 內返回。修改通訊格式時，Java 與 Python 兩邊要一起改。
- **`Notifier.wait_for_ack()`：** 只有確定聯絡人已查看才回傳 `True`，否則流程會改為撥打。
- **`PoseEstimator`：** 使用 VIDEO 模式，時間戳必須遞增，所以每個影像來源要用各自的實例。
- **事件摘要：** `build_summary()` 的中文鍵名有測試依賴，修改時要一起更新測試和通知端。
- **畫面門檻文字：** 舊版的 `monitor_lines()` 和 `make_monitor_callback()` 把 `FallConfig` 門檻寫死在字串裡（例如 `fall >= 1.50`、`fall >= 30`），修改時要一起更新；躺地判定的文字直接讀 `LyingConfig`，命令列門檻參數由 `main.LYING_FLAGS` 對應到 `LyingConfig` 欄位。
- **取樣：** `FallMonitorApp` 依 `Frame.timestamp` 略過間隔內的畫面，不送進 `PoseEstimator`，但仍交給 `on_frame` 顯示（沿用上一次的關節點）；上一次沒看到人時改用 `idle_interval_s`。`MotionGate.observe()` 每一格都跑，`fast_hold_s` 秒內畫面有動靜、或 `LyingDetector.wants_fast_sampling()`（有人在動、快速掉落後計時中）時改用 `fast_interval_s`，掉落速度才量得到。`FallDetector` 要靠連續畫面算速度，取樣會讓它失效，所以 `--detector motion` 預設間隔為 0。
- **多人：** `estimator` 有 `estimate_all()` 且偵測器有 `update_poses()` 時，`FallMonitorApp` 傳入所有人並各自計算 `on_floor`；`FallUpdate.people` 是每個人的 `PersonStatus`，`on_frame` 收到的 `pose` 是躺地最久的人。判定後記住該位置，附近的人要先不是躺著才會再次計時（`reset()` 不清掉）。舊版 `FallDetector` 只用第一個人，`main.py` 這時設 `num_poses=1`。
- **沒人時的動靜檢查：** lying 模式預設啟用 `MotionGate`（`--no-motion-gate` 關閉）。只在上一次沒看到人且偵測器為 `MONITORING` 時使用，躺地計時中照常辨識；剛有動靜立刻辨識，動靜後 `hold_s` 秒內每 `idle_interval_s` 秒辨識一次，否則每 `max_idle_s` 秒強制辨識一次。`Frame.image` 不是 numpy 影像時一律辨識。
- **地面區域：** `update(pose, timestamp, on_floor)` 的 `on_floor` 由 `FallMonitorApp` 依 `floor_zones`（即 `zones.json` 的區域）和 `zones.hips_on_floor()` 計算：有 `floor=False` 的區域時整個畫面都算地面、只排除這些區域，否則只有跌倒區域算地面；沒有傳入區域時傳 `None`，`LyingDetector` 視整個畫面為地面，`FallDetector` 視為不在地面（「在地上停留過久」不會觸發）。`ZonePlanner` 和啟動檢查只用 `observation_zones()`，不會派 Temi 到 `floor=False` 的區域。
- **派到傷患旁：** `NearPersonDispatch` 同時當 `planner` 和 `robot` 傳給 `IncidentManager`，所以不用改流程：`choose()` 回傳「傷患旁 (x=…, y=…, yaw=…)」並記住對應座標，`go_to()` 收到這個名稱就呼叫 `TemiAppController.go_to_position()`，失敗時在剩餘時間內改去觀察點。`floor_map.json` 的影像座標是畫面比例，地圖座標是公尺；`yaw` 單位（弧度）尚待實機確認。任何事件送出後，要先看到人站直才會重新計時，這個狀態不會被 `reset()` 清掉。
- **隱私：** 系統不儲存影像。`fall_response/logs/`、模型檔（`*.task`）和影片都已列在 `.gitignore`，不要上傳。

## 協作規範

- **修改前：** 先讀要改的模組、它的測試，以及會呼叫它的模組（見上方依賴表）。
- **不破壞其他模組：** 不要更改別人負責的介面簽名、回傳格式或流程規則；需要更改時先和負責人討論，並同步更新測試、README 與本檔。
- **新功能優先用介面接入：** 例如新增實作 `RobotController` 或 `VoiceClient` 的類別，在 `build_incidents()` 替換模擬版本，不要改 `IncidentManager` 的流程。
- **修改後：** 執行全部單元測試並確認 `OK`；新增或修改行為時要補測試。
- **分支與合併：** 每項工作開功能分支（例如 `fall-threshold`、`voice-taiwanese`），透過 Pull Request 請組員看過再合併。不要直接推送到 `main`。
- **不要上傳：** 帳號密碼、受測者影片或照片、實驗紀錄。

## 環境與常用指令

Windows、PowerShell，目前只在 Python 3.15 測過。虛擬環境放在專案外的 `$env:USERPROFILE\venvs\temi`；第一次安裝與下載模型的步驟見 README。

```powershell
& $env:USERPROFILE\venvs\temi\Scripts\Activate.ps1          # 啟用虛擬環境
python -m unittest discover -s fall_response/tests -t .        # 全部單元測試
python -m fall_response.main --source 0                        # 跌倒偵測（躺地 5 秒判定，每 1.5 秒辨識一次，沒人時只檢查動靜）
python -m fall_response.main --source 0 --detector motion      # 舊版逐格偵測跌倒動作
python -m fall_response.main --source 0 --simulate-voice-response  # 走有語音回應的流程
python -m fall_response.zones --source 0                       # 框選跌倒區域與觀察點
python -m fall_response.temi_rim --list                        # 列出 RIM2 機器人與 eRoute，不會移動 Temi
python -m fall_response.temi_rim --check 客廳                  # 確認地點對應的 eRoute，不會移動 Temi
python -m fall_response.main --source 0 --robot dry-run        # 試跑派遣，不會移動 Temi
python -m fall_response.main --source 0 --robot rim            # 偵測到跌倒時真的派遣 Temi
python -m fall_response.temi_app --url http://TemiIP:8080 --list   # 列出 Temi App 上的地點，不會移動 Temi
python -m fall_response.main --source 0 --robot app --temi-app-url http://TemiIP:8080  # 透過 Java App 派遣
python -m fall_response.temi_app --url http://TemiIP:8080 --position    # 讀 Temi 地圖座標，不會移動
python -m fall_response.floor_map --source 0 --temi-app-url http://TemiIP:8080  # 量測地板座標
python -m fall_response.main --source 0 --robot app --temi-app-url http://TemiIP:8080 --near-person  # 派到傷患旁
```

`temi_rim --go`、`temi_app --go`／`--go-xy`、`--robot rim` 和 `--robot app` 會讓 Temi 真的移動，執行前要先問過使用者。RIM2 是全班共用帳號，有多台 Temi 和其他組的 eRoute，不要修改或刪除別組的任務。

測試輸出中的 `RuntimeError`、「無法連線影像來源」是測試刻意製造的故障，只要最後是 `OK` 就代表通過。
