# Temi Java App 串接說明

讓電腦上的 Python 跌倒偵測程式透過 Wi-Fi 派遣 Temi，並在 Temi 抵達時收到通知。

```text
電腦 Python ──POST /goto {"location": "vr"}──▶ Temi App ──▶ robot.goTo("vr")
電腦 Python ◀──GET /status → "complete"──────── App 監聽 SDK 的導航狀態
```

> 這份 Java 程式碼尚未編譯測試，第一次加入時若出現錯誤，請把 Android Studio 的錯誤訊息貼出來。

## 檔案

| 檔案 | 功能 |
|---|---|
| `FallResponseServer.java` | 和電腦溝通的 HTTP 服務（port 8080），收到派遣就呼叫 `robot.goTo()` 或 `robot.goToPosition()`，並記錄 SDK 回報的導航狀態與 Temi 目前位置 |

## 1. 建立專案並加入檔案

用架好 Temi 開發環境的那台電腦操作。

步驟和課程的「temi 程式教學投影片」第 2～3 章相同，詳細畫面可以對照投影片。

1. Android Studio 建立新專案（Empty Activity、語言選 Java、Minimum SDK 選 **API 23：Android 6.0**，因為 Temi 是 Android 6.0），或使用現有的 Temi 專案。專案名稱和路徑只能用英文和數字。
2. 在 `app/build.gradle` 的 `dependencies` 加入 Temi SDK，再按 Sync Now（投影片用的是 0.10.75，現有專案若用別的版本就照現有的）：
   ```gradle
   implementation 'com.robotemi:sdk:0.10.75'
   ```
3. 把 `FallResponseServer.java` 複製到 `app/src/main/java/你的套件路徑/`，和專案原本的 `MainActivity`（`.kt` 或 `.java` 都可以）放在同一個資料夾。
4. 把 `FallResponseServer.java` 第一行的 `package com.example.fallresponse;` 改成專案實際的套件名稱（和 `MainActivity` 第一行一樣）。
5. 在 `MainActivity` 裡，Temi 準備好（`onRobotReady(true)`）時啟動服務。Kotlin 的寫法如下，已經加過就不用再加：

   ```kotlin
   class MainActivity : AppCompatActivity(), OnRobotReadyListener {
       private val robot by lazy { Robot.getInstance() }
       private var server: FallResponseServer? = null

       override fun onStart() { super.onStart(); robot.addOnRobotReadyListener(this) }
       override fun onStop() { super.onStop(); robot.removeOnRobotReadyListener(this) }

       override fun onRobotReady(isReady: Boolean) {
           if (isReady && server == null) {
               server = FallResponseServer(robot).also { it.start() }  // port 8080
           }
       }

       override fun onDestroy() { super.onDestroy(); server?.stop() }
   }
   ```

## 2. 修改 AndroidManifest.xml

在 `<manifest>` 裡、`<application>` 外面加入網路權限：

```xml
<uses-permission android:name="android.permission.INTERNET" />
```

在 `<application>` 裡加入下面這段，Temi 才會把這個 App 當成 Temi App：

```xml
<meta-data
    android:name="com.robotemi.sdk.metadata.SKILL"
    android:value="@string/app_name" />
```

## 3. 安裝到 Temi

1. Temi 沒有 USB，要用 Wi-Fi 安裝（投影片第 3 章）：
   - 在 Temi 的「設定 → 開發人員工具」按「打開 ADB Port」，記下右上角的 IP。
   - 電腦執行 `adb connect TemiIP`，顯示 `connected to TemiIP:5555` 就成功；一次只能有一台電腦連。
   - Android Studio 的裝置選單會變成 `rockchip rk3288`，按綠色三角形執行，就會安裝到 Temi 上。
2. Temi 準備好後服務就會啟動。電腦連線網址是 `http://TemiIP:8080`，TemiIP 就是上面開 ADB Port 時看到的 IP。
3. 電腦和 Temi 要連同一個 Wi-Fi。

**App 要一直開在前景。** App 放到背景或被其他 App 取代時，電腦就連不到。

## 4. 實驗室測試步驟

以下指令在 `temi-fall-response` 資料夾執行，先啟用虛擬環境。`TemiIP` 換成 App 畫面上的 IP。由簡單到完整，前一步成功再做下一步。

| 步驟 | 指令 | 成功時 | Temi 會動嗎 |
|---|---|---|---|
| 1. 確認連得上 | 瀏覽器開 `http://TemiIP:8080/locations` | 顯示 Temi 上的地點 | 不會 |
| 2. 列出地點 | `python -m fall_response.temi_app --url http://TemiIP:8080 --list` | 列出地點，名稱要和 `zones.json` 的觀察點一致 | 不會 |
| 3. 派遣一個點 | `python -m fall_response.temi_app --url http://TemiIP:8080 --go vr` | Temi 走到 vr，電腦顯示「已抵達，花了 X 秒」 | **會** |
| 4. 中途停止 | 步驟 3 走到一半時，另開視窗執行 `python -m fall_response.temi_app --url http://TemiIP:8080 --stop` | Temi 停下，步驟 3 顯示「導航中止」 | **會** |
| 5. 完整流程 | `python -m fall_response.main --source 手機串流網址 --robot app --temi-app-url http://TemiIP:8080` | 在區域內跌倒後，Temi 走到該區域的觀察點，log 出現「Temi 已抵達」 | **會** |

步驟 3 之後請把電腦畫面上的 log 拍下來，特別是「Temi 導航狀態」那幾行，可以確認 Temi 實際回報的狀態順序。步驟 4 如果沒有顯示「導航中止」也記下來，代表 Temi 停止時回報的狀態和預期不同。

## 5. 讓 Temi 走到任何位置

Temi 可以走到地板上任何一點，不限於事先存好的地點。做法是把鏡頭畫面換算成 Temi 地圖座標：

```text
手機鏡頭畫面上的位置 ──(floor_map.json 換算)──▶ Temi 地圖座標 (x, y) ──POST /goto_position──▶ robot.goToPosition()
```

所以只要做一次「地板量測」，之後畫面上點到哪裡、長者躺在哪裡，Temi 都能走過去；跌倒時停在傷患旁約 1 公尺、面向傷患。Temi 原本建好的房間地圖要繼續使用，座標就是那張地圖的座標；重新建地圖後要重新量測。

### 依座標移動的通訊格式

| 請求 | 內容 | 回傳 |
|---|---|---|
| `GET /position` | 無 | `{"x": 1.2, "y": 3.4, "yaw": 0.5, "tilt": 0}`：Temi 目前的地圖座標（公尺），`yaw` 為弧度 |
| `POST /goto_position` | `{"x": 1.2, "y": 3.4, "yaw": 0.5}` | `{"request_id": "4", "location": "(1.20, 3.40)"}`，之後一樣用 `GET /status` 等待 `complete` |

依座標派遣時，Temi 停在目標 0.25 公尺內也算抵達，避免某些 SDK 版本沒有回報 `complete`。

### 測試步驟

以下指令在 `temi-fall-response` 資料夾執行，先啟用虛擬環境。前一步成功再做下一步。

| 步驟 | 指令 | 成功時 | Temi 會動嗎 |
|---|---|---|---|
| 1. 讀 Temi 座標 | `python -m fall_response.temi_app --url http://TemiIP:8080 --position` | 顯示 Temi 目前的 x、y；推 Temi 換個位置再查一次，數字要跟著變 | 不會 |
| 2. 依座標移動 | 先查一次座標，再執行 `python -m fall_response.temi_app --url http://TemiIP:8080 --go-xy 查到的x+1,查到的y,0` | Temi 往前約 1 公尺，電腦顯示「已抵達」 | **會** |
| 3. 量地板座標 | `python -m fall_response.floor_map --source 手機串流網址 --temi-app-url http://TemiIP:8080` | 量好 4～6 個點，畫面顯示換算誤差 | 用 w／a／d 遙控或手推 |
| 4. 點哪裡去哪裡 | 同一個視窗按 `g`，再用左鍵點地板 | Temi 走到點的位置，和實際位置差 0.3 公尺以內 | **會** |
| 5. 完整流程 | `python -m fall_response.main --source 手機串流網址 --robot app --temi-app-url http://TemiIP:8080 --near-person` | 跌倒後 Temi 停在傷患旁、面向傷患 | **會** |

#### 步驟 3：量地板座標

1. 在地板上貼 4～6 個標記，分散在鏡頭看得到的地板四個角落，不要排成一直線。
2. 把 Temi 停在第一個標記上。可以用手推，或在影像視窗按 `w`（往前 0.5 公尺）、`a`（左轉 45 度）、`d`（右轉 45 度）、`x`（停止）。
3. 在影像視窗用滑鼠**左鍵**點 Temi 底部的中心，程式會自動向 Temi 讀取目前座標，記成一組點並存到 `floor_map.json`。
4. 換下一個標記，重複步驟 2、3。
5. 量到第 5 個點以後，終端機會顯示換算誤差。平均誤差最好在 0.3 公尺以內，太大就按 `z` 移除量錯的點重量。
6. 用滑鼠**右鍵**點地板任一處，會顯示換算後的地圖座標，可以把 Temi 推過去用步驟 1 對照。

量測前先清空畫面按 `r` 存標準畫面，之後每次實驗用 `python -m fall_response.alignment` 把鏡頭對回原位（見主 README「鏡頭對位」）。對不回去時要重新量。每支手機鏡頭要各量一份，用 `--floor-map floor_map_客廳.json` 分開存。

#### 步驟 4：點哪裡就去哪裡

量好 4 個以上的點後，在同一個視窗按 `g`，左上角會顯示「點哪裡就去哪裡」。用左鍵點地板上任一處，Temi 就會走過去，畫面上會標出目的地。再按 `g` 回到量測模式。這一步可以確認換算準不準，再進行完整流程。

#### 跌倒時 Temi 停在哪裡

- 停在傷患旁 1 公尺、面向傷患（距離可改 `floor_map.json` 的 `standoff_m`）。
- 從 Temi 目前所在的方向靠近；路被擋住時，會換從左右 60 度的方向再試，都不行才改去觀察點。
- 查不到 Temi 目前位置時（App 剛開啟、Temi 還沒動過），從地板中央的方向靠近。

### 需要在實機確認的事

- `/position` 回傳的 `yaw` 是不是弧度；如果 Temi 停下後面向的方向不對，就是單位或方向不同。
- 依座標移動時，`OnGoToLocationStatusChangedListener` 是否一樣會回報 `going`、`complete`；如果一直沒有 `complete`，請看 Logcat 搜尋 `FallResponseServer`。
- Temi 走不到傷患旁時（例如被家具擋住）會回報 `abort`，電腦會換方向再試，最後在剩下的時間內改去該區域的觀察點。
- 按 `a` 時 Temi 應該左轉；如果變成右轉，代表 yaw 的正負方向相反，請告訴我。

如果 `Position` 或 `OnCurrentPositionChangedListener` 出現紅字，代表這版 SDK 的套件路徑不同：把游標放在紅字上按 `Alt + Enter`，選 Import class。

## 通訊格式

| 請求 | 內容 | 回傳 |
|---|---|---|
| `GET /locations` | 無 | `{"locations": ["vr", "zone2"]}` |
| `POST /goto` | `{"location": "vr"}` | `{"request_id": "3", "location": "vr"}`；地點不存在時回 404 |
| `GET /status` | 無 | `{"request_id": "3", "location": "vr", "status": "going", "description": "", "updated_ms": 0}` |
| `POST /stop` | 無 | `{"ok": true}` |

`status` 是 Temi SDK 的導航狀態：`requested`（已收到、尚未開始）、`start`、`calculating`、`going`、`complete`（已抵達）、`abort`（中止）、`reposing`。

修改通訊格式時，Java（`FallResponseServer.java`）和 Python（`fall_response/temi_app.py`）要一起改。

## 常見問題

| 狀況 | 處理方式 |
|---|---|
| App 一直顯示「等待 Temi 準備好」 | 確認 App 是裝在 Temi 上，且 `AndroidManifest.xml` 有加 `com.robotemi.sdk.metadata.SKILL` |
| 電腦顯示「無法連線 Temi App」 | 確認 App 在前景、電腦和 Temi 在同一個 Wi-Fi、IP 正確 |
| `Temi 上沒有地點` | 地點名稱要和 Temi 上存的一樣；Temi 會把英文轉成小寫 |
| 已送出但 Temi 不動 | 確認 Temi 目前的地圖有這個地點，且 Temi 沒有在執行其他任務 |
| 一直沒有 `complete` | 看 Android Studio 的 Logcat，搜尋 `FallResponseServer` 的導航狀態紀錄 |
